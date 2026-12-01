"""Phase 2 适配器与规范化测试：全部 fake HTTP / 注入契约，无真实请求。"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest

from app.adapters import coros_contract as contract, coros_gate as gate
from app.adapters import coros_mcp_client as client
from app.adapters.base import AdapterError, PageCursor, SourceConfig
from app.adapters.coros import (
    FIELD_MAP_UNVERIFIED,
    SPORT_CODE_INVALID,
    SPORT_CODE_UNKNOWN,
    TIMESTAMP_UNIT_UNVERIFIED,
    UNITS_UNVERIFIED,
    VALUE_OUT_OF_RANGE,
    CorosMCPAdapter,
)
from app.adapters.coros_contract import SHAPES, FieldMap, ShapeSpec, UnitPolicy
from tests.coros_fakes import install_http, pin_sport_records

TOKEN = "SECRET-ACCESS-TOKEN"

# fake fixture：形状/字段名/单位都在测试里显式声明，**不代表真实响应已确认**
FAKE_SHAPE = ShapeSpec("querySportRecords", ("data",), "VERIFIED", "fake fixture (NOT a verification)")
FAKE_FIELD_MAP = FieldMap(
    sport_type="sportType",
    label_id="labelId",
    started_at="startTimestamp",
    duration="workoutTime",
    distance="distance",
    avg_hr="avgHeartRate",
    status="VERIFIED",
    evidence="fake fixture (NOT a verification)",
)
FAKE_POLICY = UnitPolicy(
    distance_unit="km", duration_unit="s", timestamp_unit="s",
    tz_offset_min=480, avg_hr_trusted=True,
    status="VERIFIED", evidence="fake fixture (NOT a verification)",
)

RECORD = {
    "labelId": "abc123",
    "sportType": 100,
    "startTimestamp": 1_700_000_000,
    "workoutTime": 1800,
    "distance": 5.0,
    "avgHeartRate": 152,
    "location": "Shenzhen",
}


def _tool(name: str, *, read_only: object = True) -> dict:
    return {
        "name": name,
        "description": "d",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
        "annotations": {"readOnlyHint": read_only, "destructiveHint": False},
    }


def _adapter(monkeypatch, *, records: list[dict] | None = None, status: int = 200,
             fail_gate: bool = False, **kwargs) -> tuple[CorosMCPAdapter, list[dict]]:
    """构造注入式适配器：记录每次 tools/call 的 arguments。"""
    calls: list[dict] = []
    body_records = records if records is not None else [RECORD]
    payload = json.dumps({"data": body_records})

    def fake_http(pl, token, session_id):  # noqa: ANN001
        method = pl.get("method")
        if method == "tools/list":
            return 200, {"result": {"tools": [_tool("queryDevices"), _tool("querySportRecords")]}}, client.HttpMeta(status=200)
        if method == "tools/call":
            calls.append(dict(pl.get("params") or {}))
            if status != 200:
                return status, {}, client.HttpMeta(status=status)
            if fail_gate:
                return 200, {"result": {"isError": True, "content": [{"type": "text", "text": payload}]}}, client.HttpMeta(status=200)
            return 200, {"result": {"isError": False, "content": [{"type": "text", "text": payload}]}}, client.HttpMeta(status=200)
        return 200, {"result": {}}, client.HttpMeta(status=200)

    params = dict(kwargs)
    params.setdefault("shapes", {"querySportRecords": FAKE_SHAPE})
    params.setdefault("field_map", FAKE_FIELD_MAP)
    params.setdefault("policy", FAKE_POLICY)
    install_http(monkeypatch, fake_http)
    pin_sport_records(monkeypatch, _tool("querySportRecords"), params["shapes"]["querySportRecords"])
    monkeypatch.setitem(contract.PINNED_SCHEMA_HASHES, "queryDevices",
                        gate.schema_hash(gate.sanitize_tool(_tool("queryDevices"))))
    params.setdefault("token_provider", lambda: TOKEN)
    return CorosMCPAdapter(**params), calls


# ---------------------------------------------------------------------------
# 取数：参数构造与门禁
# ---------------------------------------------------------------------------

def test_fetch_builds_documented_arguments_only(monkeypatch) -> None:
    adapter, calls = _adapter(monkeypatch)
    outcome = adapter.fetch_sport_records(since=date(2026, 10, 18), until=date(2026, 11, 17), limit=50)
    assert outcome.ok is True and outcome.records == [RECORD]
    assert calls == [{"name": "querySportRecords", "arguments": {
        "startDate": "20261018", "endDate": "20261117", "limit": 50}}]
    # 不得出现未在 schema 中的分页/游标参数
    assert not {"cursor", "page", "pageSize", "offset"} & set(calls[0]["arguments"])


def test_fetch_clamps_limit_and_rejects_reversed_range(monkeypatch) -> None:
    adapter, calls = _adapter(monkeypatch)
    adapter.fetch_sport_records(since=date(2026, 11, 1), until=date(2026, 11, 2), limit=99_999)
    assert calls[0]["arguments"]["limit"] == 500
    with pytest.raises(AdapterError) as excinfo:
        adapter.fetch_sport_records(since=date(2026, 11, 2), until=date(2026, 11, 1))
    assert excinfo.value.code == "INVALID_DATE_RANGE"


def test_fetch_default_shape_is_unverified_and_fails_closed(monkeypatch) -> None:
    """不注入 fake 形状时，生产默认必须拒绝解析（当前无任何真实响应样本）。"""
    adapter, calls = _adapter(monkeypatch, shapes=SHAPES)  # 生产默认契约：全部 UNVERIFIED
    with pytest.raises(AdapterError) as excinfo:
        adapter.fetch_sport_records(since=date(2026, 11, 1), until=date(2026, 11, 2))
    assert excinfo.value.code == f"GATE_{gate.SHAPE_UNVERIFIED}"
    assert calls == []


def test_fetch_rejects_unknown_container_and_non_object_records(monkeypatch) -> None:
    adapter, _ = _adapter(monkeypatch, records=[{"a": 1}])
    adapter._shapes["querySportRecords"] = ShapeSpec("querySportRecords", ("records",), "VERIFIED", "fake")
    with pytest.raises(AdapterError) as excinfo:
        adapter.fetch_sport_records(since=date(2026, 11, 1), until=date(2026, 11, 2))
    assert excinfo.value.code == f"GATE_{gate.RESPONSE_SHAPE_UNKNOWN}"

    adapter2, _ = _adapter(monkeypatch)
    adapter2._shapes["querySportRecords"] = ShapeSpec("querySportRecords", ("items",), "VERIFIED", "fake")
    with pytest.raises(AdapterError):
        adapter2.fetch_sport_records(since=date(2026, 11, 1), until=date(2026, 11, 2))


def test_fetch_marks_truncation_when_limit_hit(monkeypatch) -> None:
    adapter, _ = _adapter(monkeypatch, records=[RECORD, RECORD])
    outcome = adapter.fetch_sport_records(since=date(2026, 11, 1), until=date(2026, 11, 2), limit=2)
    assert outcome.truncated is True


def test_fetch_maps_auth_and_http_errors(monkeypatch) -> None:
    adapter, _ = _adapter(monkeypatch, status=401)
    with pytest.raises(AdapterError) as excinfo:
        adapter.fetch_sport_records(since=date(2026, 11, 1), until=date(2026, 11, 2))
    assert excinfo.value.code == "AUTH_EXPIRED"

    adapter, _ = _adapter(monkeypatch, status=500)
    with pytest.raises(AdapterError) as excinfo:
        adapter.fetch_sport_records(since=date(2026, 11, 1), until=date(2026, 11, 2))
    assert excinfo.value.code == "HTTP_500" and excinfo.value.retryable is True


def test_fetch_gate_failure_never_returns_partial_records(monkeypatch) -> None:
    adapter, _ = _adapter(monkeypatch, fail_gate=True)
    with pytest.raises(AdapterError) as excinfo:
        adapter.fetch_sport_records(since=date(2026, 11, 1), until=date(2026, 11, 2))
    assert "GATE_" in excinfo.value.code
    assert TOKEN not in str(excinfo.value)


def test_fetch_without_token_provider_is_auth_required() -> None:
    adapter = CorosMCPAdapter(shapes={"querySportRecords": FAKE_SHAPE})
    with pytest.raises(AdapterError) as excinfo:
        adapter.fetch_sport_records(since=date(2026, 11, 1), until=date(2026, 11, 2))
    assert excinfo.value.code == "AUTH_REQUIRED"


def test_fetch_page_refuses_cursor_and_never_paginates(monkeypatch) -> None:
    adapter, _ = _adapter(monkeypatch)
    with pytest.raises(AdapterError) as excinfo:
        adapter.fetch_page(SourceConfig(source_type="coros_mcp"), PageCursor(page=1), None, None)
    assert excinfo.value.code == "NO_PAGINATION"

    result = adapter.fetch_page(SourceConfig(source_type="coros_mcp"), None, None, None)
    assert result.next_cursor is None and result.has_more is False
    assert result.records == [RECORD]


def test_capabilities_report_no_pagination(monkeypatch) -> None:
    adapter, _ = _adapter(monkeypatch)
    caps = adapter.list_capabilities(SourceConfig(source_type="coros_mcp"))
    assert caps.supports_pagination is False
    assert {t.name for t in caps.tools} == {"queryDevices", "querySportRecords"}
    assert any("无分页参数" in note for note in caps.notes)


def test_test_connection_reports_tool_violations(monkeypatch) -> None:
    def fake_http(pl, token, session_id):  # noqa: ANN001
        if pl.get("method") == "initialize":
            return 200, {"result": {"protocolVersion": client.PROTOCOL_VERSION}}, client.HttpMeta(status=200)
        if pl.get("method") == "notifications/initialized":
            return 202, {}, client.HttpMeta(status=202)
        return 200, {"result": {"tools": [
            _tool("queryDevices", read_only=False), _tool("querySportRecords")]}}, client.HttpMeta(status=200)

    install_http(monkeypatch, fake_http)
    adapter = CorosMCPAdapter(token_provider=lambda: TOKEN)
    result = adapter.test_connection(SourceConfig(source_type="coros_mcp"))
    assert result.reachable is True and result.authenticated is True
    assert "NOT_READ_ONLY" in result.message or "NOT_READ_ONLY" in str(result.details)


# ---------------------------------------------------------------------------
# 规范化
# ---------------------------------------------------------------------------

def test_normalize_rejects_when_contract_unverified() -> None:
    """生产默认（无真实证据）下不得做任何换算。"""
    adapter = CorosMCPAdapter(token_provider=lambda: TOKEN)
    outcome = adapter.normalize_records([RECORD])
    assert outcome.ok is False and outcome.reason == FIELD_MAP_UNVERIFIED
    assert outcome.records == [] and len(outcome.rejected) == 1

    adapter2 = CorosMCPAdapter(field_map=FAKE_FIELD_MAP, token_provider=lambda: TOKEN)
    outcome2 = adapter2.normalize_records([RECORD])
    assert outcome2.ok is False and outcome2.reason == UNITS_UNVERIFIED


def test_normalize_happy_path_with_explicit_fake_contract() -> None:
    adapter = CorosMCPAdapter(field_map=FAKE_FIELD_MAP, policy=FAKE_POLICY,
                              token_provider=lambda: TOKEN)
    outcome = adapter.normalize_records([RECORD])
    assert outcome.ok is True and len(outcome.records) == 1
    record = outcome.records[0]
    assert record.source_type == "coros_mcp"
    assert record.source_record_id == "abc123:100"
    assert record.activity_type == "running"
    assert record.started_at == datetime.fromtimestamp(1_700_000_000, UTC).replace(tzinfo=None)
    assert record.duration_s == 1800
    assert record.distance_m == 5000.0
    assert record.avg_hr == 152
    assert record.tz_offset_min == 480
    # 未映射字段只保留名字，不保存取值
    assert record.unmapped_fields == ["location"]
    assert record.raw_extras == {"coros_sport_type": 100}
    assert "Shenzhen" not in json.dumps(record.raw_extras)


@pytest.mark.parametrize(("raw", "expected"), [
    (12345, SPORT_CODE_UNKNOWN),
    ("100", SPORT_CODE_INVALID),
    (True, SPORT_CODE_INVALID),
])
def test_normalize_rejects_unknown_or_invalid_sport_code(raw, expected) -> None:
    adapter = CorosMCPAdapter(field_map=FAKE_FIELD_MAP, policy=FAKE_POLICY,
                              token_provider=lambda: TOKEN)
    outcome = adapter.normalize_records([{**RECORD, "sportType": raw}])
    assert outcome.ok is False and outcome.rejected[0]["reason"] == expected


def test_normalize_allows_missing_optional_hr() -> None:
    adapter = CorosMCPAdapter(field_map=FAKE_FIELD_MAP, policy=FAKE_POLICY,
                              token_provider=lambda: TOKEN)
    record = {k: v for k, v in RECORD.items() if k != "avgHeartRate"}
    outcome = adapter.normalize_records([record])
    assert outcome.ok is True and outcome.records[0].avg_hr is None


def test_normalize_ignores_hr_when_source_untrusted() -> None:
    policy = UnitPolicy("km", "s", "s", 480, avg_hr_trusted=False, status="VERIFIED",
                        evidence="fake")
    adapter = CorosMCPAdapter(field_map=FAKE_FIELD_MAP, policy=policy, token_provider=lambda: TOKEN)
    outcome = adapter.normalize_records([RECORD])
    assert outcome.ok is True and outcome.records[0].avg_hr is None


def test_normalize_unit_conversions_follow_policy_only() -> None:
    km = CorosMCPAdapter(field_map=FAKE_FIELD_MAP, policy=FAKE_POLICY, token_provider=lambda: TOKEN)
    assert km.normalize_records([RECORD]).records[0].distance_m == 5000.0

    meters = CorosMCPAdapter(field_map=FAKE_FIELD_MAP,
                             policy=UnitPolicy("m", "s", "s", 480, True, "VERIFIED", "fake"),
                             token_provider=lambda: TOKEN)
    assert meters.normalize_records([{**RECORD, "distance": 5000}]).records[0].distance_m == 5000.0

    ms = CorosMCPAdapter(field_map=FAKE_FIELD_MAP,
                         policy=UnitPolicy("km", "ms", "ms", 480, True, "VERIFIED", "fake"),
                         token_provider=lambda: TOKEN)
    outcome = ms.normalize_records([{**RECORD, "workoutTime": 1_800_000, "startTimestamp": 1_700_000_000_000}])
    assert outcome.records[0].duration_s == 1800
    assert outcome.records[0].started_at == datetime.fromtimestamp(1_700_000_000, UTC).replace(tzinfo=None)


def test_normalize_rejects_out_of_range_values() -> None:
    adapter = CorosMCPAdapter(field_map=FAKE_FIELD_MAP, policy=FAKE_POLICY,
                              token_provider=lambda: TOKEN)
    outcome = adapter.normalize_records([{**RECORD, "distance": 0.05}])  # 50 m
    assert outcome.rejected[0]["reason"] == VALUE_OUT_OF_RANGE
    outcome = adapter.normalize_records([{**RECORD, "workoutTime": 90_000}])  # 25 h
    assert outcome.rejected[0]["reason"] == VALUE_OUT_OF_RANGE


def test_normalize_timestamp_guard_blocks_unverified_unit() -> None:
    """即使绕过整体合同校验，单项时间戳单位未验证也必须拒绝。"""
    adapter = CorosMCPAdapter(field_map=FAKE_FIELD_MAP,
                              policy=UnitPolicy("km", "s", "UNVERIFIED", 480, True,
                                                "VERIFIED", "fake"),
                              token_provider=lambda: TOKEN)
    with pytest.raises(Exception) as excinfo:  # noqa: B017 - 内部拒绝类型
        adapter._normalize_one(RECORD)
    assert TIMESTAMP_UNIT_UNVERIFIED in str(excinfo.value)


def test_normalize_partial_result_is_explicit() -> None:
    adapter = CorosMCPAdapter(field_map=FAKE_FIELD_MAP, policy=FAKE_POLICY,
                              token_provider=lambda: TOKEN)
    outcome = adapter.normalize_records([RECORD, {**RECORD, "sportType": 12345}])
    assert outcome.ok is False and outcome.partial is True
    # observed 是 2026-12-01 新增的诊断字段：拒绝时必须带上"是哪个未收录的码"，
    # 否则数据丢了也没法复盘（实测 22 个月里每月都有 1–3 条这样消失）。
    assert len(outcome.records) == 1 and outcome.rejected == [
        {"index": 1, "reason": SPORT_CODE_UNKNOWN, "field": "sport_type", "observed": 12345}]


def test_normalize_duplicate_records_keep_same_source_record_id() -> None:
    adapter = CorosMCPAdapter(field_map=FAKE_FIELD_MAP, policy=FAKE_POLICY,
                              token_provider=lambda: TOKEN)
    outcome = adapter.normalize_records([RECORD, RECORD])
    assert len({r.source_record_id for r in outcome.records}) == 1
    assert len(outcome.records) == 2  # 去重是 Phase 3 的职责，Phase 2 不静默丢弃


def test_normalize_missing_required_field_is_rejected() -> None:
    adapter = CorosMCPAdapter(field_map=FAKE_FIELD_MAP, policy=FAKE_POLICY,
                              token_provider=lambda: TOKEN)
    broken = {k: v for k, v in RECORD.items() if k != "labelId"}
    outcome = adapter.normalize_records([broken])
    assert outcome.rejected[0] == {"index": 0, "reason": "FIELD_MISSING", "field": "label_id"}
