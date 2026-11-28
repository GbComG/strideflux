"""Install synthetic COROS dependencies at the private wire boundary."""

import json

from app.adapters import coros_contract as contract, coros_gate as gate, coros_mcp_client as client


def install_http(monkeypatch, fake):
    def wire(payload, token, session_id, *, url, timeout=60):
        assert url == client.DEFAULT_MCP_URL
        status, body, meta = fake(payload, token, session_id)
        headers = {"Content-Type": meta.content_type or "application/json"}
        if meta.session_id:
            headers["Mcp-Session-Id"] = meta.session_id
        return status, json.dumps(body).encode("utf-8"), headers

    monkeypatch.setattr(client, "_wire_post", wire)


def pin_sport_records(monkeypatch, tool, shape):
    name = "querySportRecords"
    monkeypatch.setattr(contract, "SPORT_RECORDS_FULL_TOOL_SHA256", gate.full_tool_sha256(tool))
    monkeypatch.setitem(contract.PINNED_SCHEMA_HASHES, name, gate.schema_hash(gate.sanitize_tool(tool)))
    monkeypatch.setitem(contract.SHAPES, name, shape)
