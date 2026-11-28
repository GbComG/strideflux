"""T10 真实样本契约回归：不联网，用真实样本的**结构**驱动适配器。"""

from __future__ import annotations

import json

import pytest

from app.adapters.base import AdapterError
from app.adapters.garmin import GarminMCPAdapter
from app.adapters.garmin_mcp_client import _read_response, make_http

ENDPOINT = "http://127.0.0.1:8771/mcp"
SESSION_ID = "real-shape"


def _tool(name: str) -> dict:
    return {
        "name": name,
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    }


class FakeResponse:
    def __init__(self, *, content_type: str, lines: list[bytes] | None = None,
                 body: bytes = b"") -> None:
        self.headers = {"Content-Type": content_type}
        self._lines = list(lines or [])
        self._body = body

    def readline(self, size: int = -1) -> bytes:
        line = self._lines.pop(0) if self._lines else b""
        return line if size < 0 else line[:size]

    def read(self) -> bytes:
        return self._body


def test_sse_reader_stops_after_first_data_event():
    response = FakeResponse(
        content_type="text/event-stream",
        lines=[b"event: message\n", b'data: {"jsonrpc":"2.0","id":2,"result":{}}\n',
               b"event: ping\n", b"data: {}\n"],
    )
    raw = _read_response(response, "text/event-stream")
    assert raw.endswith(b'data: {"jsonrpc":"2.0","id":2,"result":{}}\n')
    assert b"event: ping" not in raw


def test_json_response_uses_full_body():
    response = FakeResponse(content_type="application/json", body=b'{"ok":true}')
    assert _read_response(response, "application/json") == b'{"ok":true}'


class FakeRealShapeHttp:
    def __init__(self, *, status=None, trend=None):
        self.tools = [_tool("get_training_status"), _tool("get_training_load_trend")]
        self.status = status
        self.trend = trend
        self.calls = []

    def __call__(self, payload, token, session_id):
        self.calls.append((payload.get("method"), payload.get("params"), session_id))
        method = payload.get("method")
        headers = {"Content-Type": "application/json", "Mcp-Session-Id": SESSION_ID}
        if method == "initialize":
            return 200, json.dumps({"jsonrpc": "2.0", "id": 1, "result": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "serverInfo": {"name": "Garmin Connect v1.0"}}}).encode(), headers
        if method == "notifications/initialized":
            return 202, b"", {}
        if method == "tools/list":
            return 200, json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"tools": self.tools}}).encode(), headers
        if method == "tools/call":
            name = (payload.get("params") or {}).get("name")
            payload_body = self.status if name == "get_training_status" else self.trend
            result = {"content": [{"type": "text", "text": json.dumps(payload_body, indent=2)}],
                      "isError": False}
            return 200, json.dumps({"jsonrpc": "2.0", "id": 2, "result": result}).encode(), headers
        return 200, b'{"jsonrpc":"2.0","id":1,"result":{}}', headers


def _adapter(http) -> GarminMCPAdapter:
    return GarminMCPAdapter(endpoint=ENDPOINT, http=make_http(ENDPOINT, raw=http),
                            allow_unverified=True)


def test_real_trend_shape_with_tsb_fitness_and_vo2_is_accepted():
    trend = {
        "start_date": "2026-11-21",
        "end_date": "2026-11-22",
        "days_with_data": 2,
        "trend": [
            {"date": "2026-11-21", "reporting_device_id": 3488365555,
             "atl": 433, "ctl": 584, "tsb": 151, "acwr": 0.7,
             "acwr_status": "LOW", "acwr_percent": 29,
             "optimal_chronic_load_min": 467.2, "optimal_chronic_load_max": 876.0,
             "training_status": "RECOVERY_2", "training_status_code": 5,
             "fitness_trend": 2, "vo2_max": 64.0},
            {"date": "2026-11-22", "reporting_device_id": 3488365555,
             "atl": 458, "ctl": 575, "tsb": 117, "acwr": 0.7,
             "acwr_status": "LOW", "acwr_percent": 29,
             "optimal_chronic_load_min": 460.0, "optimal_chronic_load_max": 862.5,
             "training_status": "RECOVERY_2", "training_status_code": 5,
             "fitness_trend": 2, "vo2_max": 64.0},
        ],
    }
    result = _adapter(FakeRealShapeHttp(trend=trend)).fetch_training_load_trend(
        "2026-11-21", "2026-11-22"
    )
    assert result.days_with_data == 2
    assert result.points[0].raw_status_code == 5
    assert result.points[0].raw_status_name == "RECOVERY_2"
    assert result.points[0].acute_load == 433.0
    assert result.points[0].data["tsb"] == 151


def test_real_status_no_data_shape_is_insufficient_not_error():
    status = {"date": "2026-11-23"}
    result = _adapter(FakeRealShapeHttp(status=status)).fetch_training_status("2026-11-23")
    assert result.raw_status_code is None
    assert result.raw_status_name is None
    assert "raw_status_code" in result.missing_fields
    assert "raw_status_name" in result.missing_fields


def test_real_status_shape_with_extra_field_still_fails_closed():
    status = {"date": "2026-11-23", "unexpected": "x"}
    with pytest.raises(AdapterError) as exc:
        _adapter(FakeRealShapeHttp(status=status)).fetch_training_status("2026-11-23")
    assert exc.value.code == "T10_UNKNOWN_FIELD"
