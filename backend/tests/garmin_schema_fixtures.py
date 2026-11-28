"""Original Garmin MCP schemas for testing with local mock transports."""

from __future__ import annotations

from app.adapters import garmin, garmin_health
from app.adapters.garmin_contract import CONTRACT, FIT_TOOL, fingerprint_tool


def synthetic_garmin_inventory(monkeypatch) -> list[dict]:
    """Install test-only pins before a call mutates any descriptor."""
    core = {*CONTRACT.tools, *CONTRACT.t10_tools}
    tools = []
    for name in sorted(core | set(garmin_health.TOOL_PINS) | {FIT_TOOL}):
        properties = {}
        required = []
        if name in {"get_activity", "get_activity_splits"}:
            properties["activity_id"] = {"anyOf": [{"type": "integer"}, {"type": "string"}]}
            required.append("activity_id")
        if name == "get_activities_by_date":
            properties["page_size"] = {"type": "integer", "minimum": 1, "maximum": 100}
        descriptor = {
            "name": name,
            "description": f"Synthetic {name} test descriptor.",
            "inputSchema": {"type": "object", "properties": properties, "required": required},
            "annotations": {"readOnlyHint": True, "destructiveHint": False},
        }
        digest = fingerprint_tool(descriptor)
        if name in core:
            monkeypatch.setitem(garmin.PINNED_FINGERPRINTS, name, digest)
        if name in garmin_health.TOOL_PINS:
            monkeypatch.setitem(garmin_health.TOOL_PINS, name, digest)
        if name == FIT_TOOL:
            monkeypatch.setattr(garmin, "FIT_TOOL_FINGERPRINT", digest)
        tools.append(descriptor)
    return tools
