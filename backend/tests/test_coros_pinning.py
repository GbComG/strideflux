"""COROS schema 指纹钉住：真实抓取的基线 + 漂移检测（无网络、无 Token）。"""

from __future__ import annotations

import re

from app.adapters import coros_gate as gate
from app.adapters.coros import CorosMCPAdapter
from app.adapters.coros_contract import EVIDENCE_PINNED, PINNED_SCHEMA_HASHES
from app.models.source import DataSource
from app.services.source_adapter import build_adapter


def _tool(name: str, description: str = "desc") -> dict:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer"}},
            "required": [],
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    }


def _pin(tools: list[dict]) -> dict[str, str]:
    return {tool["name"]: gate.schema_hash(gate.sanitize_tool(tool)) for tool in tools}


def test_pinned_hash_matches_same_schema():
    tools = [_tool("queryDevices"), _tool("querySportRecords")]

    result = gate.verify_tools(tools, pinned=_pin(tools))

    assert result.ok is True
    assert result.hashes == _pin(tools)


def test_schema_drift_is_detected():
    tools = [_tool("queryDevices"), _tool("querySportRecords")]
    stale = _pin(tools)
    drifted = [_tool("queryDevices", description="changed on server"), tools[1]]

    result = gate.verify_tools(drifted, pinned=stale)

    assert result.ok is False
    assert gate.SCHEMA_HASH_MISMATCH in result.violations
    detail = [item for item in result.violations_detail
              if item["reason"] == gate.SCHEMA_HASH_MISMATCH]
    assert detail and detail[0]["tool"] == "queryDevices"


def test_production_baseline_covers_both_core_tools():
    assert set(PINNED_SCHEMA_HASHES) == {"queryDevices", "querySportRecords"}
    assert all(re.fullmatch(r"[0-9a-f]{64}", value) for value in PINNED_SCHEMA_HASHES.values())
    assert "spikeC_tools.json" in EVIDENCE_PINNED
    # 与 2026-11-16 真实调用批准记录一致：指纹前缀 69b402da53f7
    assert PINNED_SCHEMA_HASHES["queryDevices"].startswith("69b402da53f7")


def test_factory_uses_coros_adapter_with_default_pins(db, seeded_user):
    source = DataSource(user_id=seeded_user.id, source_type="coros_mcp", name="COROS",
                        status="configured", is_enabled=0)
    db.add(source)
    db.flush()

    adapter = build_adapter(source)

    assert isinstance(adapter, CorosMCPAdapter)
    assert getattr(adapter, "_pinned") == PINNED_SCHEMA_HASHES
    caps = adapter.list_capabilities(None)  # type: ignore[arg-type]
    assert caps.tools == []
    assert any("未验证" in note for note in caps.notes)


def test_capabilities_marks_drifted_tool_unverified(monkeypatch):
    tools = [_tool("queryDevices"), _tool("querySportRecords")]
    drifted = [_tool("queryDevices", description="changed"), tools[1]]

    class _DriftedAdapter(CorosMCPAdapter):
        def list_tools(self):
            return [gate.sanitize_tool(item) for item in drifted], []

    for name, pin in _pin(tools).items():
        monkeypatch.setitem(PINNED_SCHEMA_HASHES, name, pin)
    adapter = _DriftedAdapter()
    caps = adapter.list_capabilities(None)  # type: ignore[arg-type]

    by_name = {tool.name: tool for tool in caps.tools}
    assert by_name["queryDevices"].verified is False
    assert by_name["querySportRecords"].verified is True
