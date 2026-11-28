"""Schema 指纹输入域一致性 + COROS 能力声明（Phase 3 前置缺陷回归）。

背景（P1）：`list_tools()` 已收敛一次，`verify_tools()` 又收敛第二次；
若 `sanitize_tool` 不幂等，第二次会把参数清空，指纹与 Spike 审批（只收敛一次）
不一致，钉住的哈希永远匹配不上。

本文件只测这两条契约，不涉及同步业务。
"""

from __future__ import annotations

import json

import pytest

from app.adapters import coros_gate as gate
from app.adapters import coros_mcp_client as client
from app.adapters.base import SourceConfig
from app.adapters.coros import CorosMCPAdapter
from tests.coros_fakes import install_http

from tests.coros_schema_fixtures import load_private_descriptor
TOKEN = "SECRET-ACCESS-TOKEN"


def _normalized_records_descriptor() -> dict:
    archived = load_private_descriptor("querySportRecords")
    if archived is None:
        archived = _raw_tool("querySportRecords", RICH_PARAMS)
    return gate.sanitize_tool(archived)


def _raw_tool(name: str, properties: dict | None = None, *, read_only: bool = True) -> dict:
    """模拟 `tools/list` 的**原始**返回（含 inputSchema）。"""
    return {
        "name": name,
        "description": "d",
        "inputSchema": {"type": "object", "properties": properties or {}, "required": []},
        "annotations": {"readOnlyHint": read_only, "destructiveHint": False},
    }


RICH_PARAMS = {
    "startDate": {"type": "string", "description": "yyyyMMdd"},
    "endDate": {"type": "string", "description": "yyyyMMdd"},
    "sportTypeCodes": {"type": "array", "description": "COROS numeric codes"},
    "limit": {"type": "integer", "description": "max records"},
}


# ---------------------------------------------------------------------------
# sanitize_tool 幂等性 / 哈希输入域
# ---------------------------------------------------------------------------

def test_sanitize_tool_is_idempotent_for_raw_and_sanitized_input() -> None:
    raw = _raw_tool("querySportRecords", RICH_PARAMS)
    once = gate.sanitize_tool(raw)
    twice = gate.sanitize_tool(once)
    assert once == twice
    assert set(once["parameters"]) == set(RICH_PARAMS)

    spike_entry = _normalized_records_descriptor()
    assert gate.sanitize_tool(gate.sanitize_tool(spike_entry)) == gate.sanitize_tool(spike_entry)
    assert len(gate.sanitize_tool(spike_entry)["parameters"]) == len(spike_entry["parameters"])


def test_gate_hash_matches_spike_approval_domain() -> None:
    """Spike 审批对「已收敛一次」的对象算 SHA-256；产品门禁必须落在同一输入域。"""
    spike_entry = _normalized_records_descriptor()
    expected = gate.schema_hash(spike_entry)  # Spike 审批口径（快照本身已收敛）
    assert gate.schema_hash(gate.sanitize_tool(spike_entry)) == expected
    assert gate.schema_hash(gate.sanitize_tool(gate.sanitize_tool(spike_entry))) == expected


def test_parameter_change_changes_fingerprint() -> None:
    changed = json.loads(json.dumps(_raw_tool("querySportRecords", RICH_PARAMS)))
    changed["inputSchema"]["properties"]["limit"]["description"] = "max records (changed)"
    assert gate.schema_hash(gate.sanitize_tool(changed)) != gate.schema_hash(
        gate.sanitize_tool(_raw_tool("querySportRecords", RICH_PARAMS)))

    spike_entry = _normalized_records_descriptor()
    mutated = json.loads(json.dumps(spike_entry))
    mutated["parameters"]["limit"]["description"] += " (changed)"
    assert gate.schema_hash(mutated) != gate.schema_hash(spike_entry)


# ---------------------------------------------------------------------------
# 生产调用链：list_tools → verify_tools
# ---------------------------------------------------------------------------

def test_production_chain_keeps_parameters_and_matches_single_pass_hash(monkeypatch) -> None:
    raw_devices = _raw_tool("queryDevices")
    raw_records = _raw_tool("querySportRecords", RICH_PARAMS)

    def fake_http(payload, token, session_id):  # noqa: ANN001
        assert payload.get("method") == "tools/list"
        return 200, {"result": {"tools": [raw_devices, raw_records]}}, client.HttpMeta(status=200)

    install_http(monkeypatch, fake_http)
    adapter = CorosMCPAdapter(token_provider=lambda: TOKEN)
    tools, warnings = adapter.list_tools()
    assert warnings == []
    assert set(tools[1]["parameters"]) == set(RICH_PARAMS)  # 参数未被清空

    result = gate.verify_tools(tools)  # 第二次收敛（必须幂等）
    assert result.ok is True
    assert result.hashes["querySportRecords"] == gate.schema_hash(gate.sanitize_tool(raw_records))
    assert set(result.tools["querySportRecords"]["parameters"]) == set(RICH_PARAMS)


def test_pinned_spike_hash_matches_through_production_chain(monkeypatch) -> None:
    """用 Spike 快照里 querySportRecords 的审批口径指纹去钉住产品链路。"""
    spike_entry = _normalized_records_descriptor()
    pinned = gate.schema_hash(spike_entry)

    def fake_http(payload, token, session_id):  # noqa: ANN001
        return 200, {"result": {"tools": [dict(spike_entry), _raw_tool("queryDevices")]}}, client.HttpMeta(status=200)

    install_http(monkeypatch, fake_http)
    adapter = CorosMCPAdapter(token_provider=lambda: TOKEN)
    tools, _ = adapter.list_tools()
    result = gate.verify_tools(tools, pinned={"querySportRecords": pinned})
    assert result.ok is True, result.violations_detail


# ---------------------------------------------------------------------------
# supports_incremental 声明
# ---------------------------------------------------------------------------

def test_capabilities_declare_no_incremental_sync(monkeypatch) -> None:
    def fake_http(payload, token, session_id):  # noqa: ANN001
        return 200, {"result": {"tools": [
            _raw_tool("queryDevices"), _raw_tool("querySportRecords", RICH_PARAMS)]}}, client.HttpMeta(status=200)

    install_http(monkeypatch, fake_http)
    adapter = CorosMCPAdapter(token_provider=lambda: TOKEN)
    caps = adapter.list_capabilities(SourceConfig(source_type="coros_mcp"))

    assert caps.supports_incremental is False
    assert caps.supports_pagination is False
    notes = " ".join(caps.notes)
    assert "绝对日期区间" in notes
    assert "水位" in notes and "游标" in notes
