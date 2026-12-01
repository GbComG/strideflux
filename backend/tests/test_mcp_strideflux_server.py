"""内部 MCP Server 协议测试：真实子进程 + stdio JSON-RPC（无网络、无模型）。

覆盖：
1. initialize 协商支持版本，并声明 tools 能力；
2. tools/list 只返回白名单内的业务工具（不反射 FastAPI 路由）；
3. tools/call 正常返回结构化 JSON，未登记工具被拒绝（isError）；
4. 通过环境变量收窄白名单后，被排除的工具既不在列表里也调不动。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def _spawn(extra_env: dict[str, str] | None = None) -> subprocess.Popen:
    env = dict(os.environ)
    env.update({"PYTHONPATH": str(BACKEND), "PYTHONUTF8": "1"})
    env.pop("STRIDEFLUX_MCP_LOG", None)
    if extra_env:
        env.update(extra_env)
    return subprocess.Popen(
        [sys.executable, "-m", "app.mcp.strideflux_server"],
        cwd=str(BACKEND), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1,
    )


def _call(proc: subprocess.Popen, payload: dict) -> dict:
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    assert line, "MCP server 没有响应"
    return json.loads(line)


def test_initialize_and_tool_catalog():
    proc = _spawn()
    try:
        init = _call(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"},
        }})
        assert init["result"]["protocolVersion"] == "2025-11-25"
        assert init["result"]["serverInfo"]["name"] == "strideflux"
        assert "tools" in init["result"]["capabilities"]

        listed = _call(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = {tool["name"] for tool in listed["result"]["tools"]}
        assert "activities_query" in tools
        assert "training_load" in tools
        # 路由名不会被反射成工具
        assert not any(name.startswith("/") or "/" in name for name in tools)

        denied = _call(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "delete_everything", "arguments": {},
        }})
        assert denied["result"]["isError"] is True
        assert json.loads(denied["result"]["content"][0]["text"])["error_code"] == "TOOL_NOT_ALLOWED"
    finally:
        proc.kill()
        proc.wait(timeout=10)


def test_whitelist_can_only_narrow():
    proc = _spawn({"STRIDEFLUX_MCP_ALLOWED_TOOLS": "activities_query,http_proxy_tool"})
    try:
        _call(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
        listed = _call(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [tool["name"] for tool in listed["result"]["tools"]]
        assert names == ["activities_query"], names  # 越权请求的工具被丢弃

        result = _call(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "training_load", "arguments": {},
        }})
        assert result["result"]["isError"] is True
    finally:
        proc.kill()
        proc.wait(timeout=10)


def test_tool_call_returns_structured_json(db, seeded_user):
    proc = _spawn()
    try:
        _call(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}})
        reply = _call(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "activities_query", "arguments": {"page": 1, "page_size": 5},
        }})
        payload = json.loads(reply["result"]["content"][0]["text"])
        assert reply["result"]["isError"] is False
        assert payload["ok"] is True
        assert "items" in payload["data"]
        assert payload["data"]["items"] == []  # 空库：返回空列表而不是错误
    finally:
        proc.kill()
        proc.wait(timeout=10)


def test_unknown_method_is_reported_not_crashed():
    proc = _spawn()
    try:
        reply = _call(proc, {"jsonrpc": "2.0", "id": 9, "method": "resources/read", "params": {}})
        assert reply["error"]["code"] == -32601
        # 进程仍然存活，能继续服务
        pong = _call(proc, {"jsonrpc": "2.0", "id": 10, "method": "ping"})
        assert pong["result"] == {}
    finally:
        proc.kill()
        proc.wait(timeout=10)


def test_frozen_bundle_launches_mcp_via_self_executable(monkeypatch, tmp_path):
    """冻结包内没有 python.exe：内部 MCP 必须用自身 exe + --mcp-server 启动。"""
    import sys

    from app.services.dsh_profile import internal_server

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    spec = internal_server(backend_dir=tmp_path, data_root=tmp_path / "root", python=None)
    assert spec.args == ["--mcp-server"]
    assert spec.env["RUNNERDATA_HOME"] == str(tmp_path / "root")

    monkeypatch.delattr(sys, "frozen", raising=False)
    dev = internal_server(backend_dir=tmp_path, data_root=tmp_path / "root", python=None)
    assert dev.args == ["-m", "app.mcp.strideflux_server"]
