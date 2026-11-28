"""Garmin MCP 适配器：协议、解析、标准化、幂等（全部 fake 传输，无真实请求）。

真实 Garmin 请求需负责人单独授权，因此本文件所有用例都注入 `FakeGarminTransport`。
fake 响应按 `garmin_contract.py` 记录的服务端收敛输出形状构造，用来验证
"适配逻辑是否按契约工作"，不构成对真实厂商接口的验收。
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from sqlalchemy import select

from app.adapters.base import AdapterError, PageCursor, SourceConfig
from app.adapters.garmin import GarminMCPAdapter, TZ_OFFSET_UNKNOWN
from app.adapters.garmin_mcp_client import make_http
from app.models.activity import Activity, ActivitySource
from app.repository import sync as sync_repo
from app.services.sync import SyncRequest, SyncService

SESSION_ID = "sess-1"
ENDPOINT = "http://127.0.0.1:8765/mcp"
TZ = 480  # +08:00（测试显式注入，生产来自数据源配置）


def _tool(name: str, *, read_only: bool = True, destructive: bool = False) -> dict:
    return {
        "name": name,
        "description": f"{name}（fake tools/list）",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": read_only, "destructiveHint": destructive},
    }


DEFAULT_TOOLS = [
    _tool("get_activities_by_date"),
    _tool("get_activity"),
    _tool("get_activity_splits"),
]


def _activity(activity_id: int, *, type_key: str = "running", distance: float = 10_000.0,
              duration: int = 3600, start: str = "2026-11-01 07:30:00") -> dict:
    return {
        "id": activity_id,
        "name": f"Run {activity_id}",
        "type": type_key,
        "start_time": start,
        "distance_meters": distance,
        "duration_seconds": duration,
        "avg_hr_bpm": 150,
        "max_hr_bpm": 175,
        "calories": 620,
        "elevation_gain_meters": 42.0,
        "elevation_loss_meters": 40.0,
    }


def _envelope(text: str, *, is_error: bool = False) -> dict:
    return {"jsonrpc": "2.0", "id": 1, "result": {
        "content": [{"type": "text", "text": text}], "isError": is_error,
    }}


class FakeGarminTransport:
    """字节级 fake：输入 JSON-RPC payload，输出 (status, bytes, headers)。"""

    def __init__(self, pages: list[list[dict]], *, tools: list[dict] | None = None,
                 init_status: int = 200, tool_error: str | None = None,
                 enrichment: dict[str, dict | None] | None = None) -> None:
        self.pages = pages
        self.tools = DEFAULT_TOOLS if tools is None else tools
        self.init_status = init_status
        self.tool_error = tool_error
        self.enrichment = enrichment if enrichment is not None else {}
        self.calls: list[tuple[str, dict | None, str | None]] = []
        self.tokens: list[str | None] = []
        self.init_count = 0
        self.expire_next_call = False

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
            if self.init_status != 200:
                return self._json({"jsonrpc": "2.0", "id": 1, "error": {"code": -32000}},
                                  status=self.init_status)
            return self._json(
                {"jsonrpc": "2.0", "id": 1,
                 "result": {"protocolVersion": "2025-06-18", "capabilities": {},
                            "serverInfo": {"name": "Garmin Connect v1.0"}}},
                headers={"Mcp-Session-Id": SESSION_ID},
            )
        if method == "notifications/initialized":
            return 202, b"", {}
        if method == "tools/list":
            return self._json({"jsonrpc": "2.0", "id": 1, "result": {"tools": self.tools}})
        if method == "tools/call":
            if self.expire_next_call:
                self.expire_next_call = False
                return 404, b"", {"Content-Type": "text/plain"}
            name = (params or {}).get("name")
            arguments = (params or {}).get("arguments") or {}
            if name == "get_activities_by_date":
                page = int(arguments.get("page", 0))
                items = self.pages[page] if 0 <= page < len(self.pages) else []
                has_more = page < len(self.pages) - 1
                text = json.dumps({
                    "count": len(items), "page": page,
                    "page_size": int(arguments.get("page_size", 100)),
                    "has_more": has_more,
                    "date_range": {"start": arguments.get("start_date"),
                                   "end": arguments.get("end_date")},
                    "activities": items,
                }, indent=2)
                if self.tool_error:
                    return self._json(_envelope(self.tool_error, is_error=True))
                return self._json(_envelope(text))
            activity_id = arguments.get("activity_id")
            defaults = {
                "get_activity": {"id": activity_id},
                "get_activity_splits": {"activity_id": activity_id, "laps": []},
            }
            result = self.enrichment.get(name, defaults.get(name))
            if result is not None:
                return self._json(_envelope(json.dumps(result)))
            return self._json({"jsonrpc": "2.0", "id": 1,
                               "error": {"code": -32601, "message": "unknown tool"}})
        return self._json({"jsonrpc": "2.0", "id": 1, "error": {"code": -32601}})


def _adapter(transport: FakeGarminTransport, **kwargs) -> GarminMCPAdapter:
    return GarminMCPAdapter(
        endpoint=ENDPOINT,
        http=make_http(ENDPOINT, raw=transport),
        tz_offset_min=kwargs.pop("tz_offset_min", TZ),
        **kwargs,
    )


def _cfg(**options) -> SourceConfig:
    base = {"endpoint": ENDPOINT, "tz_offset_min": TZ}
    base.update(options)
    return SourceConfig(source_type="garmin_mcp",
                        options={key: value for key, value in base.items() if value is not None})


# ---------------------------------------------------------------- 连接/会话
def test_connection_verifies_read_only_tools():
    transport = FakeGarminTransport([[_activity(1)]])
    result = _adapter(transport).test_connection(_cfg())

    assert result.reachable is True and result.authenticated is True
    assert result.details["verified"] is True
    assert set(result.details["hashes"]) == {"get_activities_by_date", "get_activity",
                                            "get_activity_splits"}
    assert "3 个通过校验" in result.message
    assert transport.init_count == 1


def test_connection_rejects_writable_tool():
    tools = [_tool("get_activities_by_date", read_only=False),
             _tool("get_activity"), _tool("get_activity_splits")]
    transport = FakeGarminTransport([[]], tools=tools)
    result = _adapter(transport).test_connection(_cfg())

    assert result.reachable is True
    assert result.details["verified"] is False
    assert "NOT_READ_ONLY" in result.message


def test_token_is_forwarded_to_transport_without_leaking():
    transport = FakeGarminTransport([[_activity(1)]])
    adapter = GarminMCPAdapter(endpoint=ENDPOINT,
                               http=make_http(ENDPOINT, raw=transport, token="bearer-secret"),
                               tz_offset_min=TZ)

    adapter.test_connection(_cfg())

    tokens = {token for token in transport.tokens}
    assert tokens == {"bearer-secret"}  # 每次请求都带上凭据（不进入任何日志/响应）


def test_session_is_initialized_once_across_calls():
    transport = FakeGarminTransport([[_activity(1)]])
    adapter = _adapter(transport)
    adapter.test_connection(_cfg())
    adapter.list_capabilities(_cfg())
    adapter.fetch_page(_cfg(), None, datetime(2026, 11, 1), datetime(2026, 11, 2))

    assert transport.init_count == 1  # initialize 只发生一次
    call_sessions = {sid for method, _, sid in transport.calls if method == "tools/call"}
    assert call_sessions == {SESSION_ID}  # 后续调用复用 Mcp-Session-Id


def test_session_is_reinitialized_after_404():
    transport = FakeGarminTransport([[_activity(1)]])
    adapter = _adapter(transport)
    transport.expire_next_call = True

    page = adapter.fetch_page(_cfg(), None, datetime(2026, 11, 1), datetime(2026, 11, 2))

    assert len(page.records) == 1
    assert transport.init_count == 2  # 会话失效后重新 initialize


def test_initialize_failure_does_not_claim_connection():
    transport = FakeGarminTransport([[]], init_status=500)
    result = _adapter(transport).test_connection(_cfg())

    assert result.authenticated is False
    assert result.details["verified"] is False
    assert "INITIALIZE_HTTP_500" in result.message


def test_no_transport_makes_no_request_and_fails_closed():
    adapter = GarminMCPAdapter(endpoint=ENDPOINT)
    result = adapter.test_connection(_cfg())

    assert result.reachable is False
    assert result.details["endpoint"] == ENDPOINT
    assert "未发起真实请求" in result.message
    assert adapter.list_capabilities(_cfg()).tools == []
    with pytest.raises(AdapterError) as exc:
        adapter.fetch_page(_cfg(), None, datetime(2026, 11, 1), datetime(2026, 11, 2))
    assert exc.value.code == "TRANSPORT_NOT_CONFIGURED"


# ------------------------------------------------------------------- 取数
def test_pagination_collects_all_pages():
    transport = FakeGarminTransport([[_activity(1), _activity(2)], [_activity(3)]])
    adapter = _adapter(transport)

    page = adapter.fetch_page(_cfg(), None, datetime(2026, 11, 1), datetime(2026, 11, 3))

    assert [item["id"] for item in page.records] == [1, 2, 3]
    assert page.has_more is False
    assert page.server_meta["truncated"] is False
    assert page.server_meta["pages"] == 2
    # 窗口按天粒度前后各放宽 1 天
    params = [params for method, params, _ in transport.calls if method == "tools/call"]
    assert params[0]["name"] == "get_activities_by_date"
    assert params[0]["arguments"]["start_date"] == "2026-10-31"
    assert params[0]["arguments"]["end_date"] == "2026-11-04"


def test_pagination_cap_marks_truncated_instead_of_silent_loss():
    pages = [[_activity(i)] for i in range(1, 6)]
    transport = FakeGarminTransport(pages)
    adapter = _adapter(transport, max_pages=2)

    page = adapter.fetch_page(_cfg(), None, datetime(2026, 11, 1), datetime(2026, 11, 3))

    assert len(page.records) == 2
    assert page.server_meta["truncated"] is True
    assert page.has_more is True
    assert page.next_cursor is not None and page.next_cursor.page == 2


def test_cursor_resumes_from_page():
    transport = FakeGarminTransport([[_activity(1)], [_activity(2)]])
    adapter = _adapter(transport)

    page = adapter.fetch_page(_cfg(), PageCursor(page=1), datetime(2026, 11, 1), datetime(2026, 11, 2))

    assert [item["id"] for item in page.records] == [2]


def test_http_error_and_tool_error_are_distinct():
    class Http500(FakeGarminTransport):
        def __call__(self, payload, token, session_id):
            if payload.get("method") == "tools/call":
                return 500, b"", {"Content-Type": "application/json"}
            return super().__call__(payload, token, session_id)

    with pytest.raises(AdapterError) as exc:
        _adapter(Http500([[]])).fetch_page(_cfg(), None, datetime(2026, 11, 1), datetime(2026, 11, 2))
    assert exc.value.code == "HTTP_500" and exc.value.retryable is True

    transport = FakeGarminTransport([[]], tool_error="Error retrieving activities by date: boom")
    with pytest.raises(AdapterError) as exc:
        _adapter(transport).fetch_page(_cfg(), None, datetime(2026, 11, 1), datetime(2026, 11, 2))
    assert exc.value.code == "GATE_TOOL_ERROR"


def test_missing_activities_container_is_rejected():
    class WrongShape(FakeGarminTransport):
        def __call__(self, payload, token, session_id):
            if payload.get("method") == "tools/call":
                return self._json(_envelope(json.dumps({"records": []})))
            return super().__call__(payload, token, session_id)

    with pytest.raises(AdapterError) as exc:
        _adapter(WrongShape([[]])).fetch_page(_cfg(), None, datetime(2026, 11, 1), datetime(2026, 11, 2))
    assert exc.value.code == "GATE_RESPONSE_SHAPE_UNKNOWN"


# ------------------------------------------------------------------ 标准化
def test_normalize_maps_units_and_timezone():
    adapter = GarminMCPAdapter(tz_offset_min=TZ)
    outcome = adapter.normalize_records([_activity(1001)])

    assert outcome.ok is True
    record = outcome.records[0]
    assert record.source_record_id == "1001"
    assert record.activity_type == "running"
    assert record.duration_s == 3600
    assert record.distance_m == 10_000.0
    assert record.avg_hr == 150 and record.max_hr == 175
    assert record.calories == 620
    assert record.elevation_gain_m == 42.0
    assert record.tz_offset_min == TZ
    # 07:30 +08:00 → 前一天 23:30 UTC（naive，与库列一致）
    assert record.started_at == datetime(2026, 10, 31, 23, 30)
    assert record.raw_extras["garmin_type"] == "running"


def test_normalize_rejects_batch_when_timezone_missing():
    adapter = GarminMCPAdapter(tz_offset_min=None)
    outcome = adapter.normalize_records([_activity(1), _activity(2)])

    assert outcome.ok is False
    assert outcome.reason == TZ_OFFSET_UNKNOWN
    assert [item["reason"] for item in outcome.rejected] == [TZ_OFFSET_UNKNOWN, TZ_OFFSET_UNKNOWN]
    assert outcome.records == []


def test_bad_record_is_isolated_not_fatal():
    adapter = GarminMCPAdapter(tz_offset_min=TZ)
    broken = _activity(2)
    broken.pop("duration_seconds")
    outcome = adapter.normalize_records([_activity(1), broken, _activity(3)])

    assert [r.source_record_id for r in outcome.records] == ["1", "3"]
    assert outcome.rejected == [{"index": 1, "reason": "FIELD_MISSING", "field": "duration"}]
    assert outcome.partial is True


def test_unknown_sport_type_falls_back_to_other_with_warning():
    adapter = GarminMCPAdapter(tz_offset_min=TZ)
    record = adapter.normalize(_activity(7, type_key="e_sport_unknown"))

    assert record.activity_type == "other"
    assert any("未收录的运动类型" in w for w in record.warnings)


def test_out_of_range_duration_is_rejected():
    adapter = GarminMCPAdapter(tz_offset_min=TZ)
    with pytest.raises(AdapterError) as exc:
        adapter.normalize(_activity(8, duration=0))
    assert exc.value.code == "NORMALIZE_VALUE_OUT_OF_RANGE"


def test_sport_type_mapping_covers_core_garmin_types():
    adapter = GarminMCPAdapter(tz_offset_min=TZ)
    cases = {
        "running": "running", "trail_running": "trail_running",
        "virtual_run": "treadmill_running", "indoor_cycling": "cycling",
        "lap_swimming": "swimming", "strength_training": "strength_training",
        "hiking": "hiking", "walking": "walking",
    }
    for type_key, expected in cases.items():
        assert adapter.normalize(_activity(9, type_key=type_key)).activity_type == expected


# ------------------------------------------------------------ SyncService 端到端
def _run_sync(db, user_id, data_source, adapter) -> object:
    return SyncService().run_sync(
        user_id, db,
        SyncRequest(data_source_id=data_source.id, trigger_type="manual"),
        adapter=adapter,
    )


def _activities(db) -> list[Activity]:
    db.expire_all()
    return list(db.execute(select(Activity)).scalars().all())


def _sources(db) -> list[ActivitySource]:
    db.expire_all()
    return list(db.execute(select(ActivitySource)).scalars().all())


@pytest.fixture()
def garmin_source(db, seeded_user):
    source = sync_repo.create_data_source(
        seeded_user.id, db, source_type="garmin_mcp", name="Garmin",
        implementation="Taxuspt/garmin_mcp", config_json={"endpoint": ENDPOINT, "tz_offset_min": TZ},
        is_enabled=1, status="configured",
    )
    db.commit()
    return source


def test_sync_end_to_end_create_then_idempotent_then_update(db, seeded_user, garmin_source):
    records = [_activity(1001), _activity(1002, distance=5000.0, duration=1800, start="2026-11-02 06:00:00")]

    first = _run_sync(db, seeded_user.id, garmin_source, _adapter(FakeGarminTransport([records])))
    assert first.status == "succeeded"
    assert (first.fetched, first.created, first.updated) == (2, 2, 0)
    sources = _sources(db)
    assert sorted(s.source_record_id for s in sources) == ["1001", "1002"]
    assert all(s.source_type == "garmin_mcp" for s in sources)
    assert all(s.payload_hash and len(s.payload_hash) == 64 for s in sources)
    assert {s.raw_payload["summary"]["id"] for s in sources} == {1001, 1002}
    long_run = next(a for a in _activities(db) if a.distance_m == 10_000.0)
    assert long_run.user_id == seeded_user.id
    assert long_run.avg_pace_s_per_km == 360.0  # 3600s / 10km

    second = _run_sync(db, seeded_user.id, garmin_source, _adapter(FakeGarminTransport([records])))
    assert (second.created, second.updated, second.skipped_duplicate) == (0, 0, 2)
    assert len(_activities(db)) == 2 and len(_sources(db)) == 2

    changed = [_activity(1001, duration=3900), records[1]]
    third = _run_sync(db, seeded_user.id, garmin_source, _adapter(FakeGarminTransport([changed])))
    assert (third.created, third.updated) == (0, 1)
    assert len(_activities(db)) == 2
    assert next(a for a in _activities(db) if a.distance_m == 10_000.0).duration_s == 3900


def test_sync_all_records_rejected_is_failed_without_rows(db, seeded_user, garmin_source):
    # 数据源未配置时区偏移：整批拒绝，不猜 +08:00，也不产生任何 activity
    garmin_source.config_json = {"endpoint": ENDPOINT}
    db.commit()
    adapter = _adapter(FakeGarminTransport([[_activity(1001)]]), tz_offset_min=None)
    outcome = _run_sync(db, seeded_user.id, garmin_source, adapter)

    assert outcome.status == "failed"
    assert outcome.error_code == "NO_RECORDS_PERSISTED"
    assert outcome.skipped_invalid == 1
    assert _activities(db) == []


def test_sync_fetch_error_marks_job_failed(db, seeded_user, garmin_source):
    outcome = _run_sync(db, seeded_user.id, garmin_source, GarminMCPAdapter(endpoint=ENDPOINT))

    assert outcome.status == "failed"
    assert outcome.error_code == "TRANSPORT_NOT_CONFIGURED"
    assert _activities(db) == []
