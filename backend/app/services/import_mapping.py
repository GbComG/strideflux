"""导入字段映射层（P2-T1）：表头 → canonical 字段、单位确认、映射参数解析。

边界（docs/design/P2-T1_import_parse_preview_design.md §1.3）：
- 复用 `NormalizationService.field_aliases("manual")` 的别名表，**不维护第二份**；
- 只决定"哪一列对应哪个统一字段"，不做数值换算、不查库、不落库；
- 单位只接受用户显式确认（`units.distance`），未确认不猜（由上层转成 error 级问题）。
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field

from app.core.errors import ErrorCode, ValidationAppError
from app.schemas.imports import ImportIssue

# 与 NormalizationService.manual 映射表支持的范围一致；扩展时必须两处同步（T2/T3）。
SUPPORTED_CANONICAL: tuple[str, ...] = (
    "started_at",
    "activity_type",
    "duration_s",
    "distance_m",
    "avg_hr",
    "max_hr",
    "avg_pace_s_per_km",
    "title",
    "note",
)
REQUIRED_CANONICAL: tuple[str, ...] = ("started_at", "distance_m", "duration_s")

_DISTANCE_UNIT_ALIASES = {
    "m": "m",
    "米": "m",
    "meter": "m",
    "meters": "m",
    "km": "km",
    "公里": "km",
    "千米": "km",
    "kilometer": "km",
    "kilometers": "km",
    "mi": "mi",
    "英里": "mi",
    "mile": "mi",
    "miles": "mi",
}
_ALLOWED_TOP_KEYS = {"fields", "units", "tz_offset_min"}
_FIELD_LABELS = {
    "started_at": "开始时间",
    "activity_type": "运动类型",
    "duration_s": "时长",
    "distance_m": "距离",
    "avg_hr": "平均心率",
    "max_hr": "最大心率",
    "avg_pace_s_per_km": "平均配速",
    "title": "标题",
    "note": "备注",
}


@dataclass(slots=True)
class MappingSpec:
    """用户显式给出的映射参数（来自 multipart 的 `mapping` 字符串）。

    `unset` 记录"用户要求取消映射"的 canonical（`fields` 里给空字符串），
    用于前端"撤销自动映射"的操作；必需字段被取消时由 resolve_mapping 拒绝。
    """

    fields: dict[str, str] = field(default_factory=dict)
    units: dict[str, str] = field(default_factory=dict)
    tz_offset_min: int | None = None
    unset: set[str] = field(default_factory=set)


@dataclass(slots=True)
class ResolvedMapping:
    """解析后的映射结果：canonical → 来源列。"""

    mapping: dict[str, str]
    unmapped_columns: list[str]
    units: dict[str, str]
    tz_offset_min: int | None
    issues: list[ImportIssue]
    delimiter_notes: list[str] = field(default_factory=list)


def normalize_header(text: str) -> str:
    """表头归一化：NFKC、去 BOM/空白、小写、去下划线/连字符/间隔点。"""
    value = unicodedata.normalize("NFKC", text or "").replace("\ufeff", "").strip().lower()
    for ch in (" ", "\u3000", "_", "-", "·", "."):
        value = value.replace(ch, "")
    return value


_UNIT_SUFFIX_RE = re.compile(r"^(?P<core>.*?)\s*[（(]\s*(?P<unit>[^）)]*?)\s*[）)]\s*$")


def split_header_unit(header: str) -> tuple[str, str | None]:
    """把「距离(km)」这类带单位后缀的表头拆成 (核心名, 单位提示)。

    运动手表/平台导出的 CSV 常用「距离(km)」「距离(m)」「Distance (mi)」写法，
    别名表只登记核心名。返回的单位已归一化（km/m/mi），无法识别时为 None。
    """
    match = _UNIT_SUFFIX_RE.match((header or "").strip())
    if not match:
        return header, None
    core = match.group("core").strip()
    raw_unit = match.group("unit").strip().lower()
    if not core:
        return header, None
    return core, _DISTANCE_UNIT_ALIASES.get(raw_unit, raw_unit or None)


def _invalid(message: str, detail: dict | None = None) -> None:
    raise ValidationAppError(message, code=ErrorCode.IMPORT_MAPPING_INVALID, detail=detail)


def parse_mapping_param(raw: str | None) -> MappingSpec:
    """解析 `mapping` 表单字段；空值表示全自动。"""
    if raw is None or not raw.strip():
        return MappingSpec()

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        _invalid(f"mapping 不是合法 JSON：{exc.msg}", {"position": exc.pos})

    if not isinstance(payload, dict):
        _invalid("mapping 必须是 JSON 对象", {"type": type(payload).__name__})
        raise AssertionError("unreachable")  # pragma: no cover

    unknown = set(payload) - _ALLOWED_TOP_KEYS
    if unknown:
        _invalid(f"mapping 含未知键：{', '.join(sorted(unknown))}", {"allowed": sorted(_ALLOWED_TOP_KEYS)})

    raw_fields = payload.get("fields") or {}
    if not isinstance(raw_fields, dict):
        _invalid("mapping.fields 必须是对象（canonical → 来源列名）")
    fields: dict[str, str] = {}
    unset: set[str] = set()
    for canonical, column in raw_fields.items():
        if canonical not in SUPPORTED_CANONICAL:
            _invalid(
                f"mapping.fields 含不支持的字段：{canonical}",
                {"supported": list(SUPPORTED_CANONICAL)},
            )
        if not isinstance(column, str):
            _invalid(f"mapping.fields.{canonical} 必须是字符串（来源列名，空字符串表示取消映射）")
        if not column.strip():
            unset.add(canonical)
            continue
        fields[canonical] = column.strip()

    raw_units = payload.get("units") or {}
    if not isinstance(raw_units, dict):
        _invalid("mapping.units 必须是对象")
    unknown_units = set(raw_units) - {"distance"}
    if unknown_units:
        _invalid(
            f"mapping.units 目前只支持 distance，未知项：{', '.join(sorted(unknown_units))}",
            {"supported": ["distance"]},
        )
    units: dict[str, str] = {}
    if "distance" in raw_units:
        unit_text = str(raw_units["distance"]).strip().lower()
        unit = _DISTANCE_UNIT_ALIASES.get(unit_text)
        if unit is None:
            _invalid(
                f"不支持的距离单位：{raw_units['distance']}（可用：米/公里/英里）",
                {"given": raw_units["distance"]},
            )
        units["distance"] = unit

    tz_offset_min = payload.get("tz_offset_min")
    if tz_offset_min is not None:
        if isinstance(tz_offset_min, bool) or not isinstance(tz_offset_min, int):
            _invalid("mapping.tz_offset_min 必须是整数分钟（东为正）")
        if not -720 <= tz_offset_min <= 840:
            _invalid("mapping.tz_offset_min 超出合理范围（-720 ~ 840）", {"given": tz_offset_min})

    return MappingSpec(fields=fields, units=units, tz_offset_min=tz_offset_min, unset=unset)


def suggest_mapping(
    headers: list[str],
    aliases: dict[str, tuple[str, ...]],
    inferred_units: dict[str, str] | None = None,
) -> tuple[dict[str, str], list[ImportIssue]]:
    """按别名表自动匹配表头（canonical 优先级顺序），返回映射与提示。

    `inferred_units` 为可选出参：当距离列的表头自带单位后缀（「距离(km)」）时，
    写入 `{"distance": "km"}`，由调用方并入单位提示，避免用户再手工确认单位。
    """
    normalized_headers = {normalize_header(header): header for header in headers}
    # 核心名 → [(表头, 单位提示)]，仅收录带单位后缀的表头
    core_headers: dict[str, list[tuple[str, str | None]]] = {}
    for header in headers:
        core, unit_hint = split_header_unit(header)
        if unit_hint is None:
            continue
        core_headers.setdefault(normalize_header(core), []).append((header, unit_hint))

    mapping: dict[str, str] = {}
    issues: list[ImportIssue] = []
    claimed: set[str] = set()

    for canonical in SUPPORTED_CANONICAL:
        candidates: list[str] = []
        units_by_header: dict[str, str | None] = {}
        for alias in aliases.get(canonical, ()):
            key = normalize_header(alias)
            header = normalized_headers.get(key)
            if header is not None and header not in claimed and header not in candidates:
                candidates.append(header)
            for candidate, unit_hint in core_headers.get(key, ()):  # 带单位后缀的表头
                if candidate not in claimed and candidate not in candidates:
                    candidates.append(candidate)
                    units_by_header[candidate] = unit_hint
        if not candidates:
            continue
        chosen = candidates[0]
        mapping[canonical] = chosen
        claimed.add(chosen)
        unit_hint = units_by_header.get(chosen)
        if canonical == "distance_m" and unit_hint in {"m", "km", "mi"} and inferred_units is not None:
            inferred_units["distance"] = unit_hint
            issues.append(
                ImportIssue(
                    row=0,
                    field=canonical,
                    level="info",
                    message=f"表头「{chosen}」自带单位，已按 {unit_hint} 解析距离，无需再次确认",
                )
            )
        if len(candidates) > 1:
            issues.append(
                ImportIssue(
                    row=0,
                    field=canonical,
                    level="info",
                    message=(
                        f"多个列可映射到「{_FIELD_LABELS[canonical]}」："
                        f"{'、'.join(candidates)}；已选择「{chosen}」，其余列保持未映射"
                    ),
                )
            )
    return mapping, issues


def _resolve_column(headers: list[str], requested: str) -> str | None:
    if requested in headers:
        return requested
    target = normalize_header(requested)
    matches = [header for header in headers if normalize_header(header) == target]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        _invalid(
            f"列名「{requested}」在表头中有多个近似匹配：{'、'.join(matches)}，请使用完整列名",
            {"matches": matches},
        )
    return None


def resolve_mapping(
    headers: list[str],
    spec: MappingSpec,
    aliases: dict[str, tuple[str, ...]],
) -> ResolvedMapping:
    """自动映射 ⊕ 用户指定 → 最终映射；冲突按 canonical 优先级裁决并提示。"""
    inferred_units: dict[str, str] = {}
    mapping, issues = suggest_mapping(headers, aliases, inferred_units)

    # 用户"取消映射"：先移除自动结果，再按需覆盖（必需字段若被取消，下方 missing 检查会拒绝）
    for canonical in spec.unset:
        mapping.pop(canonical, None)

    # 用户指定优先；列名必须真实存在于表头
    for canonical, requested in spec.fields.items():
        column = _resolve_column(headers, requested)
        if column is None:
            _invalid(
                f"mapping.fields.{canonical} 指向的列「{requested}」不在表头中",
                {"headers": headers},
            )
        mapping[canonical] = column

    # 同一列被多个 canonical 占用：按 SUPPORTED_CANONICAL 优先级保留，其余回退到自动结果或丢弃
    claimed: dict[str, str] = {}
    for canonical in SUPPORTED_CANONICAL:
        column = mapping.get(canonical)
        if not column:
            continue
        if column in claimed:
            winner = claimed[column]
            issues.append(
                ImportIssue(
                    row=0,
                    field=canonical,
                    level="warning",
                    message=(
                        f"列「{column}」同时被「{_FIELD_LABELS[winner]}」与「{_FIELD_LABELS[canonical]}」使用；"
                        f"已按优先级保留「{_FIELD_LABELS[winner]}」，该列不再映射"
                    ),
                )
            )
            mapping.pop(canonical, None)
        else:
            claimed[column] = canonical

    mapping = {key: value for key, value in mapping.items() if value}

    missing = [canonical for canonical in REQUIRED_CANONICAL if canonical not in mapping]
    if missing:
        raise ValidationAppError(
            "缺少必需字段的映射："
            + "、".join(f"{canonical}（{_FIELD_LABELS[canonical]}）" for canonical in missing),
            code=ErrorCode.IMPORT_REQUIRED_COLUMNS_MISSING,
            detail={"missing": missing, "headers": headers, "mapping": mapping},
        )

    mapped_columns = set(mapping.values())
    unmapped = [header for header in headers if header not in mapped_columns]

    # 显式 units 优先；否则采用表头后缀推断出的单位（「距离(km)」）
    units = dict(spec.units)
    if "distance" not in units and "distance_m" in mapping and inferred_units.get("distance"):
        units["distance"] = inferred_units["distance"]

    return ResolvedMapping(
        mapping=mapping,
        unmapped_columns=unmapped,
        units=units,
        tz_offset_min=spec.tz_offset_min,
        issues=issues,
    )


__all__ = [
    "MappingSpec",
    "REQUIRED_CANONICAL",
    "ResolvedMapping",
    "SUPPORTED_CANONICAL",
    "normalize_header",
    "parse_mapping_param",
    "resolve_mapping",
    "split_header_unit",
    "suggest_mapping",
]
