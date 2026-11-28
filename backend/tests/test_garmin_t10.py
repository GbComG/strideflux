"""T10-A1 Garmin 训练负荷/训练状态只读契约与 Fake 测试。

本文件所有数据均为**合成数据**，不是真实 Garmin 样本；不发起真实 MCP 请求，
不读写 Token，不落库。Fake 响应按本机 Garmin MCP 服务端源码的收敛输出构造，
只验证适配器协议与字段搬运。
"""

from __future__ import annotations

import copy
import json

import pytest

from app.adapters.base import AdapterError
from app.adapters.garmin import (
    T10_DATE_RANGE_TOO_LARGE,
    T10_DATE_REQUIRED,
    T10_DEVICE_MISMATCH,
    T10_INVALID_DATE_RANGE,
    T10_MIXED_DEVICES,
    T10_NOT_READ_ONLY,
    T10_STATUS_MISSING,
    T10_TOOL_MISSING,
    T10_UNVERIFIED,
    GarminMCPAdapter,
)
from app.adapters.garmin_contract import (
    CONTRACT,
    READ_TOOLS,
    T10_READ_TOOLS,
    T10_SHAPES,
    T10_STATUS_FIELD_MAP,
    T10_TREND_FIELD_MAP,
)
from app.adapters.garmin_mcp_client import make_http

ENDPOINT = "http://127.0.0.1:8765/mcp"
SESSION_ID = "sess-t10"
TZ = 480


def _tool(name: str, *, read_only: bool = True, destructive: bool = False,
          properties: dict | None = None, required: list | None = None) -> dict:
    return {
        "name": name,
        "description": f"{name}（T10 fake tools/list，合成数据）",
        "inputSchema": {
            "type": "object",
            "properties": properties or {},
            "required": required or [],
        },
        "annotations": {"readOnlyHint": read_only, "destructiveHint": destructive},
    }


ACTIVITY_TOOLS = [
    _tool("get_activities_by_date"),
    _tool("get_activity"),
    _tool("get_activity_splits"),
]
T10_TOOLS = [
    _tool(
        "get_training_status",
        properties={"date": {"type": "string"}},
        required=["date"],
    ),
    _tool(
        "get_training_load_trend",
        properties={
            "start_date": {"type": "string"},
            "end_date": {"type": "string"},
        },
        required=["start_date", "end_date"],
    ),
]
DEFAULT_TOOLS = [*ACTIVITY_TOOLS, *T10_TOOLS]


def _status_payload(**overrides) -> dict:
    data = {
        "date": "2026-11-20",
        "reporting_device_id": 123,
        "reporting_device_name": "Forerunner 965",
        "load_device_id": 123,
        "training_status": "PRODUCTIVE",
        "training_status_feedback": "Productive",
        "sport": "RUNNING",
        "fitness_trend": "IMPROVING",
        "acute_load": 123.4,
        "chronic_load": 456.7,
        "load_ratio": 0.93,
        "acwr_status": "OPTIMAL",
        "acwr_percent": 93.0,
        "optimal_chronic_load_min": 400.0,
        "optimal_chronic_load_max": 600.0,
    }
    data.update(overrides)
    return data


def _trend_payload(**overrides) -> dict:
    data = {
        "start_date": "2026-11-18",
        "end_date": "2026-11-20",
        "days_with_data": 3,
        "trend": [
            {
                "date": "2026-11-18",
                "reporting_device_id": 123,
                "atl": 100.0,
                "ctl": 400.0,
                "tsb": 300.0,
                "acwr": 0.9,
                "acwr_status": "OPTIMAL",
                "acwr_percent": 90.0,
                "optimal_chronic_load_min": 400.0,
                "optimal_chronic_load_max": 600.0,
                "training_status": "Productive",
                "training_status_code": "PRODUCTIVE",
                "fitness_trend": "IMPROVING",
            },
            {
                "date": "2026-11-19",
                "reporting_device_id": 123,
                "atl": 110.0,
                "ctl": 410.0,
                "acwr": 0.91,
                "acwr_status": "OPTIMAL",
                "acwr_percent": 91.0,
                "training_status": "Productive",
                "training_status_code": "PRODUCTIVE",
            },
            {
                "date": "2026-11-20",
                "reporting_device_id": 123,
                "atl": 120.0,
                "ctl": 420.0,
                "acwr": 0.92,
                "acwr_status": "OPTIMAL",
                "acwr_percent": 92.0,
                "training_status": "Productive",
                "training_status_code": "PRODUCTIVE",
            },
        ],
    }
    data.update(overrides)
    return data


def _envelope(text: str, *, is_error: bool = False) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {"content": [{"type": "text", "text": text}], "isError": is_error},
    }


class FakeT10Transport:
    """字节级 MCP fake；只用于 T10 合成数据。"""

    def __init__(
        self,
        *,
        tools: list[dict] | None = None,
        status: dict | None = None,
        trend: dict | None = None,
        call_status: int = 200,
        rpc_error: dict | None = None,
        empty_text: bool = False,
    ) -> None:
        self.tools = copy.deepcopy(DEFAULT_TOOLS if tools is None else tools)
        self.status = copy.deepcopy(_status_payload() if status is None else status)
        self.trend = copy.deepcopy(_trend_payload() if trend is None else trend)
        self.call_status = call_status
        self.rpc_error = rpc_error
        self.empty_text = empty_text
        self.calls: list[tuple[str, dict | None, str | None]] = []
        self.tool_calls: list[tuple[str, dict]] = []
        self.tokens: list[str | None] = []
        self.init_count = 0

    @staticmethod
    def _json(payload: dict, status: int = 200, headers: dict | None = None):
        base = {"Content-Type": "application/json"}
        base.update(headers or {})
        return status, json.dumps(payload).encode("utf-8"), base

    def __call__(self, payload: dict, token: str | None, session_id: str | None):
        method = payload.get("method")
        params = payload.get("params")
        self.calls.append((method, params, session_id))
        self.tokens.append(token)

        if method == "initialize":
            self.init_count += 1
            return self._json(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "serverInfo": {"name": "Garmin Connect fake"},
                    },
                },
                headers={"Mcp-Session-Id": SESSION_ID},
            )
        if method == "notifications/initialized":
            return 202, b"", {}
        if method == "tools/list":
            return self._json(
                {"jsonrpc": "2.0", "id": 1, "result": {"tools": self.tools}}
            )
        if method == "tools/call":
            name = (params or {}).get("name")
            arguments = (params or {}).get("arguments") or {}
            self.tool_calls.append((name, arguments))
            if self.call_status != 200:
                return self.call_status, b"", {"Content-Type": "text/plain"}
            if self.rpc_error is not None:
                return self._json({"jsonrpc": "2.0", "id": 1, "error": self.rpc_error})
            if name == "get_training_status":
                text = "" if self.empty_text else json.dumps(self.status, indent=2)
                return self._json(_envelope(text))
            if name == "get_training_load_trend":
                text = "" if self.empty_text else json.dumps(self.trend, indent=2)
                return self._json(_envelope(text))
            return self._json(
                {"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "unknown tool"}}
            )
        return self._json({"jsonrpc": "2.0", "id": 1, "error": {"code": -32601}})


def _adapter(transport: FakeT10Transport, *, allow_unverified: bool = True) -> GarminMCPAdapter:
    return GarminMCPAdapter(
        endpoint=ENDPOINT,
        http=make_http(ENDPOINT, raw=transport),
        tz_offset_min=TZ,
        allow_unverified=allow_unverified,
    )


def _error_code(exc: pytest.ExceptionInfo[AdapterError]) -> str:
    return exc.value.code


# ------------------------------------------------------------------ 契约
def test_t10_contract_is_separate_and_read_only_unverified():
    assert READ_TOOLS == ("get_activities_by_date", "get_activity", "get_activity_splits")
    assert T10_READ_TOOLS == ("get_training_status", "get_training_load_trend")
    assert CONTRACT.t10_tools == T10_READ_TOOLS
    assert set(T10_SHAPES) == set(T10_READ_TOOLS)
    assert all(shape.verified is False for shape in T10_SHAPES.values())
    assert "training_status_feedback" in T10_STATUS_FIELD_MAP["raw_status_name"]
    assert T10_STATUS_FIELD_MAP["raw_status_code"] == "training_status"
    # 两个工具的“training_status”含义不同，映射必须显式分开。
    assert T10_TREND_FIELD_MAP["raw_status_name"] == "training_status"
    assert T10_TREND_FIELD_MAP["raw_status_code"] == "training_status_code"
    assert T10_STATUS_FIELD_MAP["raw_status_name"] != T10_TREND_FIELD_MAP["raw_status_name"]


# ------------------------------------------------------------------ 正常
def test_status_and_trend_parse_synthetic_payload():
    transport = FakeT10Transport()
    adapter = _adapter(transport)

    status = adapter.fetch_training_status("2026-11-20")
    assert status.date == "2026-11-20"
    assert status.raw_status_code == "PRODUCTIVE"
    assert status.raw_status_name == "Productive"
    assert status.acute_load == 123.4
    assert status.chronic_load == 456.7
    assert status.load_ratio == 0.93
    assert status.verified is False
    assert status.data["training_status"] == "PRODUCTIVE"

    trend = adapter.fetch_training_load_trend("2026-11-18", "2026-11-20")
    assert trend.start_date == "2026-11-18"
    assert trend.end_date == "2026-11-20"
    assert trend.days_with_data == 3
    assert len(trend.points) == 3
    assert trend.points[0].acute_load == 100.0
    assert trend.points[0].raw_status_code == "PRODUCTIVE"
    assert trend.points[0].raw_status_name == "Productive"
    assert trend.verified is False

    status_call = next(call for call in transport.tool_calls if call[0] == "get_training_status")
    trend_call = next(call for call in transport.tool_calls if call[0] == "get_training_load_trend")
    assert status_call[1] == {"date": "2026-11-20"}
    assert trend_call[1] == {"start_date": "2026-11-18", "end_date": "2026-11-20"}


def test_empty_trend_is_valid_insufficient_data_not_zero():
    transport = FakeT10Transport(
        trend={
            "start_date": "2026-11-18",
            "end_date": "2026-11-20",
            "days_with_data": 0,
            "trend": [],
        }
    )
    result = _adapter(transport).fetch_training_load_trend("2026-11-18", "2026-11-20")
    assert result.points == []
    assert result.days_with_data == 0


# -------------------------------------------------------------- 门禁/参数
def test_default_unverified_rejects_without_any_request():
    transport = FakeT10Transport()
    adapter = _adapter(transport, allow_unverified=False)
    with pytest.raises(AdapterError) as exc:
        adapter.fetch_training_status("2026-11-20")
    assert _error_code(exc) == T10_UNVERIFIED
    assert transport.calls == []


def test_missing_t10_tool_is_rejected():
    transport = FakeT10Transport(tools=ACTIVITY_TOOLS)
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_status("2026-11-20")
    assert _error_code(exc) == T10_TOOL_MISSING


def test_non_read_only_t10_tool_is_rejected():
    tools = copy.deepcopy(DEFAULT_TOOLS)
    tools[-1]["annotations"]["readOnlyHint"] = False
    transport = FakeT10Transport(tools=tools)
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_load_trend("2026-11-18", "2026-11-20")
    assert _error_code(exc) == T10_NOT_READ_ONLY


def test_missing_status_date_parameter():
    transport = FakeT10Transport()
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_status()
    assert _error_code(exc) == T10_DATE_REQUIRED
    assert transport.tool_calls == []


def test_missing_trend_parameters():
    transport = FakeT10Transport()
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_load_trend()
    assert _error_code(exc) == T10_DATE_REQUIRED
    assert transport.tool_calls == []


def test_trend_missing_one_parameter_is_rejected():
    transport = FakeT10Transport()
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_load_trend("2026-11-18")
    assert _error_code(exc) == T10_DATE_REQUIRED
    assert transport.tool_calls == []


def test_invalid_date_format_is_rejected_before_call():
    transport = FakeT10Transport()
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_status("2026/11/20")
    assert exc.value.code == "T10_INVALID_DATE_FORMAT"
    assert transport.tool_calls == []


def test_reversed_trend_range_is_rejected_before_call():
    transport = FakeT10Transport()
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_load_trend("2026-11-20", "2026-11-18")
    assert _error_code(exc) == T10_INVALID_DATE_RANGE
    assert transport.tool_calls == []


def test_trend_over_90_days_is_rejected_before_call():
    transport = FakeT10Transport()
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_load_trend("2026-01-01", "2026-04-02")
    assert _error_code(exc) == T10_DATE_RANGE_TOO_LARGE
    assert transport.tool_calls == []


# ------------------------------------------------------------- 传输/协议
def test_http_401_is_rejected():
    transport = FakeT10Transport(call_status=401)
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_status("2026-11-20")
    assert exc.value.code == "AUTH_EXPIRED"


def test_http_5xx_is_retryable_error():
    transport = FakeT10Transport(call_status=500)
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_status("2026-11-20")
    assert exc.value.code == "HTTP_500"
    assert exc.value.retryable is True


def test_jsonrpc_error_is_rejected():
    transport = FakeT10Transport(rpc_error={"code": -32000, "message": "fake rpc error"})
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_status("2026-11-20")
    assert exc.value.code == "T10_JSONRPC_ERROR"


def test_empty_response_is_rejected():
    transport = FakeT10Transport(empty_text=True)
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_status("2026-11-20")
    assert exc.value.code == "T10_GATE_EMPTY_TEXT"


# ---------------------------------------------------------------- 字段校验
def test_unknown_status_field_is_rejected():
    transport = FakeT10Transport(status=_status_payload(surprise_field="not allowed"))
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_status("2026-11-20")
    assert exc.value.code == "T10_UNKNOWN_FIELD"


def test_unknown_trend_entry_field_is_rejected():
    trend = _trend_payload()
    trend["trend"][0]["surprise_field"] = "not allowed"
    transport = FakeT10Transport(trend=trend)
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_load_trend("2026-11-18", "2026-11-20")
    assert exc.value.code == "T10_UNKNOWN_FIELD"


def test_missing_status_fields_are_rejected():
    payload = _status_payload()
    payload.pop("training_status")
    payload.pop("training_status_feedback")
    transport = FakeT10Transport(status=payload)
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_status("2026-11-20")
    assert exc.value.code == T10_STATUS_MISSING


def test_missing_load_fields_become_none_not_zero():
    payload = _status_payload()
    for key in ("acute_load", "chronic_load", "load_ratio", "acwr_percent"):
        payload.pop(key)
    transport = FakeT10Transport(status=payload)
    status = _adapter(transport).fetch_training_status("2026-11-20")
    assert status.acute_load is None
    assert status.chronic_load is None
    assert status.load_ratio is None
    assert status.acwr_percent is None
    assert "acute_load" in status.missing_fields
    assert "chronic_load" in status.missing_fields


def test_missing_trend_load_field_becomes_none_not_zero():
    trend = _trend_payload()
    trend["trend"][0].pop("atl")
    transport = FakeT10Transport(trend=trend)
    result = _adapter(transport).fetch_training_load_trend("2026-11-18", "2026-11-20")
    assert result.points[0].acute_load is None
    assert "acute_load" in result.points[0].missing_fields


@pytest.mark.parametrize("code", ["PRODUCTIVE", 2])
def test_status_code_string_or_numeric_is_preserved(code):
    transport = FakeT10Transport(status=_status_payload(training_status=code))
    status = _adapter(transport).fetch_training_status("2026-11-20")
    assert status.raw_status_code == code


def test_status_date_mismatch_is_rejected():
    transport = FakeT10Transport(status=_status_payload(date="2026-11-19"))
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_status("2026-11-20")
    assert exc.value.code == "T10_DATE_MISMATCH"


def test_status_device_mismatch_is_rejected():
    transport = FakeT10Transport(status=_status_payload(load_device_id=999))
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_status("2026-11-20")
    assert exc.value.code == T10_DEVICE_MISMATCH


def test_mixed_trend_devices_are_rejected():
    trend = _trend_payload()
    trend["trend"][1]["reporting_device_id"] = 999
    transport = FakeT10Transport(trend=trend)
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_load_trend("2026-11-18", "2026-11-20")
    assert exc.value.code == T10_MIXED_DEVICES


def test_trend_days_with_data_mismatch_is_rejected():
    transport = FakeT10Transport(trend=_trend_payload(days_with_data=2))
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_load_trend("2026-11-18", "2026-11-20")
    assert exc.value.code == "T10_DAYS_WITH_DATA_MISMATCH"


def test_trend_entry_out_of_range_is_rejected():
    trend = _trend_payload()
    trend["trend"][0]["date"] = "2026-11-17"
    transport = FakeT10Transport(trend=trend)
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_load_trend("2026-11-18", "2026-11-20")
    assert exc.value.code == "T10_ENTRY_DATE_OUT_OF_RANGE"


def test_trend_root_date_mismatch_is_rejected():
    transport = FakeT10Transport(trend=_trend_payload(end_date="2026-11-21"))
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_training_load_trend("2026-11-18", "2026-11-20")
    assert exc.value.code == "T10_DATE_MISMATCH"
