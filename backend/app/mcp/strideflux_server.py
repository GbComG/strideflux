"""StrideFlux 内部 MCP Server（stdio，newline-delimited JSON-RPC 2.0）。

用途：让 DSH 的 `dsh-mcp-client` 以 MCP 协议调用 StrideFlux 的**只读业务工具**。

边界（任务书 §5.3 / §6.3）：
- 只暴露 ``AGENT_READ_TOOLS`` 白名单里的工具，**不反射 FastAPI 路由**；
- 模型永远拿不到 SQLite 文件或任意 HTTP 能力；
- 每次 ``tools/call`` 自己开一个短 Session，用完即关，不持有长事务；
- 用户身份来自启动参数/环境（桌面单用户），不接受工具参数指定他人；
- 任何未登记工具、未授权工具一律 ``isError`` 拒绝，不做"尽力而为"。

启动方式（由 DSH profile patch 声明）::

    python -m app.mcp.strideflux_server

环境变量：
- ``STRIDEFLUX_MCP_USER_ID``   默认 1（桌面单用户）
- ``STRIDEFLUX_MCP_ALLOWED_TOOLS`` 可选，逗号分隔，必须落在 ``AGENT_READ_TOOLS`` 内
- ``STRIDEFLUX_MCP_LOG``       可选，收到的帧以 JSONL 落盘（排障用，不含训练数据明细时请自行评估）
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any

from app.core.context import UserContext

from app.tools.registry import AGENT_READ_TOOLS, get_tool_registry

SERVER_NAME = "strideflux"
SERVER_VERSION = "1.0.0"
#: 支持协商的协议版本（与 DSH mcp-client 的回落链一致）。
SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2024-11-05")
LOG_PATH = os.environ.get("STRIDEFLUX_MCP_LOG", "")


def _log(direction: str, payload: Any) -> None:
    if not LOG_PATH:
        return
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(
                {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "dir": direction, "payload": payload},
                ensure_ascii=False) + "\n")
    except OSError:
        pass


def _allowed_tools() -> frozenset[str]:
    raw = os.environ.get("STRIDEFLUX_MCP_ALLOWED_TOOLS", "").strip()
    requested = {item.strip() for item in raw.split(",") if item.strip()} if raw else set(AGENT_READ_TOOLS)
    # 只能收窄，不能扩权：请求里出现白名单外的工具直接忽略。
    return frozenset(name for name in requested if name in AGENT_READ_TOOLS)


def _tool_catalog(registry) -> list[dict[str, Any]]:
    allowed = _allowed_tools()
    catalog = []
    for schema in registry.openai_tool_schemas():
        function = schema.get("function") or {}
        name = function.get("name")
        if name not in allowed:
            continue
        catalog.append({
            "name": name,
            "description": function.get("description") or "",
            "inputSchema": function.get("parameters") or {"type": "object", "properties": {}},
        })
    return catalog


def _call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name not in _allowed_tools():
        return {
            "content": [{"type": "text", "text": json.dumps({
                "ok": False, "error_code": "TOOL_NOT_ALLOWED", "message": f"工具 {name} 未在允许清单内",
            }, ensure_ascii=False)}],
            "isError": True,
        }
    user_id = int(os.environ.get("STRIDEFLUX_MCP_USER_ID", "1"))
    context = UserContext(user_id=user_id, is_authenticated=True)
    registry = get_tool_registry()
    # handler 自己创建/关闭 Session（既有约定），这里只负责协议与身份注入。
    result = registry.execute(name, context, **arguments)
    payload = {"ok": result.ok, "data": result.data} if result.ok else {
        "ok": False, "error_code": result.error_code, "message": result.error_message,
    }
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, default=str)}],
        "isError": not result.ok,
    }


def handle(request: dict[str, Any]) -> dict[str, Any] | None:
    method = request.get("method")
    request_id = request.get("id")
    params = request.get("params") or {}
    if request_id is None:
        return None  # notification：不需要回复
    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        return {"jsonrpc": "2.0", "id": request_id, "result": {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": "StrideFlux 只读训练数据工具。所有数据来自本地库；不要编造未返回的数值。",
        }}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": _tool_catalog(get_tool_registry())}}
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(name, str):
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": -32602, "message": "tools/call 缺少 name"}}
        if not isinstance(arguments, dict):
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": -32602, "message": "arguments 必须是对象"}}
        return {"jsonrpc": "2.0", "id": request_id, "result": _call_tool(name, arguments)}
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"resources": []}}
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"prompts": []}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": -32601, "message": f"method not found: {method}"}}


def main() -> int:
    _log("meta", {"pid": os.getpid(), "allowed": sorted(_allowed_tools())})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            _log("bad-frame", line[:400])
            continue
        _log("in", message)
        reply = handle(message)
        if reply is not None:
            _log("out", reply)
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    _log("meta", {"eof": True})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
