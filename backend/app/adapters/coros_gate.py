"""COROS 工具与响应的门禁（Phase 1 + Phase 2 严格形状）。

两条独立门禁，都必须通过才允许进入解析：

1. **工具门禁** ``verify_tools``：白名单 + ``readOnlyHint is True`` + 非 destructive +
   schema 指纹与钉住值一致（算法与 Spike 一致，保证证据可对照）。
2. **响应门禁**：fail-closed。只有「单一、完整、可解析为对象/数组」的载荷才继续；
   容器形状分两档：
   - ``parse_with_shape``：**生产用**，只认契约里显式声明且 ``VERIFIED`` 的容器路径；
     未验证形状直接 ``SHAPE_UNVERIFIED``。
   - ``parse_records``：Phase 1 遗留的候选键扫描，仅供诊断/测试，**不得用于生产解析**。

本模块**不解释业务字段、不换算单位、不映射运动类型**——那些在 Phase 2 的
``coros.py`` + ``coros_contract.py``，且默认策略是"未验证即拒绝"。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

#: Phase 1 允许调用的工具：设备清单与训练列表。新增工具必须同时更新白名单与测试。
ALLOWED_TOOLS: tuple[str, ...] = ("queryDevices", "querySportRecords")

#: 诊断用候选容器键（仅 ``parse_records`` 使用，生产路径不得依赖）。
RECORD_CONTAINER_KEYS: tuple[str, ...] = (
    "data", "items", "records", "list", "sportRecords", "deviceList", "devices",
)

#: 允许「JSON 字符串里再包一层 JSON」，与 Spike 的 MAX_JSON_LAYERS 一致。
MAX_JSON_LAYERS = 2

# ---- 工具门禁的违规码 ----
MISSING_TOOL = "MISSING_TOOL"
MALFORMED_TOOL = "MALFORMED_TOOL"
NOT_READ_ONLY = "NOT_READ_ONLY"
DESTRUCTIVE_TOOL = "DESTRUCTIVE_TOOL"
SCHEMA_HASH_MISMATCH = "SCHEMA_HASH_MISMATCH"

# ---- 响应门禁的拒绝码 ----
NOT_OBJECT_BODY = "NOT_OBJECT_BODY"
BODY_ERROR = "BODY_ERROR"
NO_RESULT = "NO_RESULT"
TOOL_ERROR = "TOOL_ERROR"
NO_CONTENT = "NO_CONTENT"
EXTRA_CONTENT = "EXTRA_CONTENT"
NON_TEXT_CONTENT = "NON_TEXT_CONTENT"
EMPTY_TEXT = "EMPTY_TEXT"
NOT_JSON = "NOT_JSON"
JSON_SCALAR = "JSON_SCALAR"
JSON_LAYERS_EXCEEDED = "JSON_LAYERS_EXCEEDED"
STRUCTURED_NON_CONTAINER = "STRUCTURED_NON_CONTAINER"
STRUCTURED_CONFLICT = "STRUCTURED_CONFLICT"
RECORD_NOT_OBJECT = "RECORD_NOT_OBJECT"
RESPONSE_SHAPE_UNKNOWN = "RESPONSE_SHAPE_UNKNOWN"
SHAPE_UNVERIFIED = "SHAPE_UNVERIFIED"


@dataclass(slots=True)
class ToolsGateResult:
    ok: bool
    violations: list[str] = field(default_factory=list)
    violations_detail: list[dict] = field(default_factory=list)
    tools: dict[str, dict] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class ParseOutcome:
    ok: bool
    records: list[dict] = field(default_factory=list)
    reason: str | None = None
    content_count: int = 0
    json_layers: int = 0

    @property
    def rejected(self) -> bool:
        return not self.ok


def sanitize_tool(tool: Mapping[str, Any]) -> dict:
    """收敛工具描述；**幂等**（生产链路只允许一次有效收敛）。

    两种输入都要支持，且输出完全一致：
    - 原始 ``tools/list`` 条目（含 ``inputSchema``）；
    - 已收敛条目（只有 ``parameters``，即 ``spikeC_tools.json`` 的形态）。

    幂等性是硬要求：``CorosMCPAdapter.list_tools()`` 已收敛一次，
    ``verify_tools()`` 会再调一次；如果第二次把参数清空，schema 指纹就会
    与 Spike 审批（只收敛一次）不一致，导致钉住的指纹永远匹配不上。
    """
    schema = tool.get("inputSchema")
    if isinstance(schema, Mapping):
        required = schema.get("required") or []
        raw_parameters = schema.get("properties") or {}
    else:
        # 已收敛形态：参数已在 parameters 里，直接复用（不再回查 inputSchema）
        required = tool.get("required") or []
        raw_parameters = tool.get("parameters") or {}

    parameters: dict[str, dict] = {}
    for name, spec in raw_parameters.items():
        spec = spec if isinstance(spec, dict) else {}
        parameters[name] = {
            "type": spec.get("type"),
            "description": spec.get("description"),
            "enum": spec.get("enum"),
            "default": spec.get("default"),
        }
    return {
        "name": tool.get("name"),
        "description": tool.get("description") or "",
        "required": list(required),
        "parameters": parameters,
        "annotations": tool.get("annotations") or {},
    }


def schema_hash(tool: Mapping[str, Any]) -> str:
    """工具指纹：与 Spike 的 ``schema_hash`` 完全同一算法。"""
    canonical = json.dumps(tool, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def full_tool_sha256(tool: Mapping[str, Any]) -> str:
    """Hash the entire original tools/list entry in the COROS audit v1 domain."""
    canonical = json.dumps(tool, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(b"runnerdata-coros-full-tool-v1\0" + canonical.encode("utf-8")).hexdigest()


def accepts_device_empty_arguments(tool: Mapping[str, Any]) -> bool:
    """Accept only the supported input-schema profile for queryDevices with {}."""
    if tool.keys() - {"name", "title", "description", "inputSchema", "annotations"}:
        return False
    if not all(isinstance(tool.get(key, ""), str) for key in ("title", "description")):
        return False
    schema = tool.get("inputSchema")
    hints = tool.get("annotations")
    if not isinstance(schema, dict) or not isinstance(hints, dict):
        return False
    hint_flags = {"readOnlyHint", "destructiveHint", "openWorldHint", "idempotentHint"}
    if hints.keys() - (hint_flags | {"title"}) or not isinstance(hints.get("title", ""), str):
        return False
    if any(type(hints[key]) is not bool for key in hint_flags & hints.keys()):
        return False
    if (hints.get("readOnlyHint"), hints.get("destructiveHint"), hints.get("openWorldHint")) != (True, False, False):
        return False
    if schema.keys() - {"type", "properties", "required", "additionalProperties", "minProperties", "maxProperties"}:
        return False
    maximum = schema.get("maxProperties", 0)
    minimum = schema.get("minProperties", 0)
    return (
        schema.get("type") == "object"
        and schema.get("properties", {}) == {}
        and schema.get("required", []) == []
        and type(schema.get("additionalProperties", True)) is bool
        and type(minimum) is int and minimum == 0
        and type(maximum) is int and maximum >= 0
    )


def find_tool(tools: Iterable[Mapping[str, Any]], name: str) -> dict | None:
    for tool in tools:
        if tool.get("name") == name:
            return dict(tool)
    return None


def verify_tools(
    tools: Iterable[Mapping[str, Any]],
    *,
    required: Iterable[str] = ALLOWED_TOOLS,
    pinned: Mapping[str, str] | None = None,
) -> ToolsGateResult:
    """校验工具清单：白名单、只读、非破坏、schema 指纹。"""
    result = ToolsGateResult(ok=True)
    tools = list(tools)
    for name in required:
        tool = find_tool(tools, name)
        if tool is None:
            result.ok = False
            result.violations.append(MISSING_TOOL)
            result.violations_detail.append({"tool": name, "reason": MISSING_TOOL})
            continue
        sanitized = sanitize_tool(tool)
        if not sanitized.get("name"):
            result.ok = False
            result.violations.append(MALFORMED_TOOL)
            result.violations_detail.append({"tool": name, "reason": MALFORMED_TOOL})
            continue
        annotations = sanitized.get("annotations") or {}
        if annotations.get("readOnlyHint") is not True:
            result.ok = False
            result.violations.append(NOT_READ_ONLY)
            result.violations_detail.append({"tool": name, "reason": NOT_READ_ONLY})
        if annotations.get("destructiveHint") is True:
            result.ok = False
            result.violations.append(DESTRUCTIVE_TOOL)
            result.violations_detail.append({"tool": name, "reason": DESTRUCTIVE_TOOL})
        digest = schema_hash(sanitized)
        result.tools[name] = sanitized
        result.hashes[name] = digest
        if pinned is not None and name in pinned and pinned[name] != digest:
            result.ok = False
            result.violations.append(SCHEMA_HASH_MISMATCH)
            result.violations_detail.append({
                "tool": name, "reason": SCHEMA_HASH_MISMATCH,
                "pinned": pinned[name], "observed": digest,
            })
    return result


def _parse_text(text: str) -> tuple[int, Any, str | None]:
    """最多解两层 JSON 字符串；返回 (层数, 最终值, 错误码)。"""
    value: Any = text
    layers = 0
    for _ in range(MAX_JSON_LAYERS):
        if not isinstance(value, str):
            break
        try:
            value = json.loads(value)
        except Exception:  # noqa: BLE001 - 解析边界
            return layers, None, NOT_JSON
        layers += 1
    if isinstance(value, str):
        # 解满 MAX_JSON_LAYERS 层后仍是字符串：按"层数超限"拒绝。
        return layers, value, JSON_LAYERS_EXCEEDED
    return layers, value, None


def _canonical(value: Any) -> str | None:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except Exception:  # noqa: BLE001
        return None


def _validate_payload(body: Any) -> tuple[Any, ParseOutcome | None, int, int]:
    """与容器形状无关的结构校验；失败时返回 (None, failure, count, layers)。"""
    if not isinstance(body, dict):
        return None, ParseOutcome(ok=False, reason=NOT_OBJECT_BODY), 0, 0
    if body.get("error"):
        return None, ParseOutcome(ok=False, reason=BODY_ERROR), 0, 0
    result = body.get("result")
    if not isinstance(result, dict):
        return None, ParseOutcome(ok=False, reason=NO_RESULT), 0, 0
    if result.get("isError"):
        return None, ParseOutcome(ok=False, reason=TOOL_ERROR), 0, 0

    content = result.get("content")
    content_count = len(content) if isinstance(content, list) else 0
    if not isinstance(content, list) or not content:
        return None, ParseOutcome(ok=False, reason=NO_CONTENT, content_count=content_count), content_count, 0
    if content_count > 1:
        return None, ParseOutcome(ok=False, reason=EXTRA_CONTENT,
                                  content_count=content_count), content_count, 0

    entry = content[0]
    if not isinstance(entry, dict):
        return None, ParseOutcome(ok=False, reason=NON_TEXT_CONTENT,
                                  content_count=content_count), content_count, 0
    text = entry.get("text")
    if not isinstance(text, str):
        return None, ParseOutcome(ok=False, reason=NON_TEXT_CONTENT,
                                  content_count=content_count), content_count, 0
    if not text.strip():
        return None, ParseOutcome(ok=False, reason=EMPTY_TEXT,
                                  content_count=content_count), content_count, 0

    layers, parsed, error = _parse_text(text)
    if error is not None:
        return None, ParseOutcome(ok=False, reason=error, content_count=content_count,
                                  json_layers=layers), content_count, layers
    if not isinstance(parsed, (dict, list)):
        return None, ParseOutcome(ok=False, reason=JSON_SCALAR, content_count=content_count,
                                  json_layers=layers), content_count, layers

    structured = result.get("structuredContent")
    if structured is not None:
        if not isinstance(structured, (dict, list)):
            return None, ParseOutcome(ok=False, reason=STRUCTURED_NON_CONTAINER,
                                      content_count=content_count,
                                      json_layers=layers), content_count, layers
        if _canonical(structured) != _canonical(parsed):
            return None, ParseOutcome(ok=False, reason=STRUCTURED_CONFLICT,
                                      content_count=content_count,
                                      json_layers=layers), content_count, layers
    return parsed, None, content_count, layers


def _locate_records(parsed: Any, container_keys: Iterable[str]) -> list | None:
    if isinstance(parsed, list):
        return parsed
    if not isinstance(parsed, dict):
        return None
    for key in container_keys:
        value = parsed.get(key)
        if isinstance(value, list):
            return value
    return None


def parse_records(body: Any, *, container_keys: Iterable[str] = RECORD_CONTAINER_KEYS) -> ParseOutcome:
    """诊断用：按候选键扫描记录数组（Phase 1 遗留，**不得用于生产解析**）。"""
    parsed, failure, content_count, layers = _validate_payload(body)
    if failure is not None:
        return failure
    records = _locate_records(parsed, container_keys)
    if records is None:
        return ParseOutcome(ok=False, reason=RESPONSE_SHAPE_UNKNOWN,
                            content_count=content_count, json_layers=layers)
    if not all(isinstance(item, dict) for item in records):
        return ParseOutcome(ok=False, reason=RECORD_NOT_OBJECT,
                            content_count=content_count, json_layers=layers)
    return ParseOutcome(ok=True, records=list(records), content_count=content_count, json_layers=layers)


def parse_with_shape(body: Any, spec: Any, *, allow_unverified: bool = False) -> ParseOutcome:
    """生产解析：只接受契约里显式声明容器的 ``VERIFIED`` 形状。

    ``allow_unverified=True`` 仅供 fake fixture 测试使用，生产路径不得传入。
    """
    parsed, failure, content_count, layers = _validate_payload(body)
    if failure is not None:
        return failure
    if not getattr(spec, "verified", False) and not allow_unverified:
        return ParseOutcome(ok=False, reason=SHAPE_UNVERIFIED,
                            content_count=content_count, json_layers=layers)

    node: Any = parsed
    container = getattr(spec, "container", None)
    if container is not None:
        for key in container:
            if not isinstance(node, dict) or key not in node:
                return ParseOutcome(ok=False, reason=RESPONSE_SHAPE_UNKNOWN,
                                    content_count=content_count, json_layers=layers)
            node = node[key]
    if not isinstance(node, list):
        return ParseOutcome(ok=False, reason=RESPONSE_SHAPE_UNKNOWN,
                            content_count=content_count, json_layers=layers)
    if not all(isinstance(item, dict) for item in node):
        return ParseOutcome(ok=False, reason=RECORD_NOT_OBJECT,
                            content_count=content_count, json_layers=layers)
    return ParseOutcome(ok=True, records=list(node), content_count=content_count, json_layers=layers)


def parse_payload(body: Any) -> tuple[Any, ParseOutcome | None, int, int]:
    """公开的"MCP 载荷信封"校验，供其它来源（Garmin）复用同一套判定。

    返回 ``(parsed, failure, content_count, json_layers)``：
    ``parsed`` 为 ``None`` 时 ``failure`` 必不为 ``None``（取 ``failure.reason`` 作为错误码），
    调用方 fail-closed。

    本函数只校验信封（单一 content、文本可解析、structuredContent 一致等），
    不关心容器形状；容器路径由各来源自己的契约声明。
    """
    return _validate_payload(body)


__all__ = [
    "ALLOWED_TOOLS",
    "MAX_JSON_LAYERS",
    "RECORD_CONTAINER_KEYS",
    "SHAPE_UNVERIFIED",
    "ParseOutcome",
    "ToolsGateResult",
    "find_tool",
    "parse_payload",
    "parse_records",
    "parse_with_shape",
    "sanitize_tool",
    "schema_hash",
    "verify_tools",
]
