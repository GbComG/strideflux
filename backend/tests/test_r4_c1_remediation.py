"""R4-C1 定向回归：时区 / 授权窗口 / 十条硬上限 / 分页门禁 / 逐调用安全门禁。

全部使用 Fake HTTP / Fake MCP 传输，**不发起任何真实 Garmin 请求**。
本文件的通过只证明"代码按契约与策略工作"，不代表真实响应结构已被验证
（真实响应取样仍待单独授权，见 docs/R4_C1_STATIC_REMEDIATION_REPORT.md）。
"""

from __future__ import annotations

import copy
import json
from datetime import date, datetime

import pytest

from tests.garmin_schema_fixtures import synthetic_garmin_inventory
from app.adapters import coros_gate
from app.adapters.base import AdapterError, SourceConfig
from app.adapters.garmin import (
    ACTIVITY_LIMIT_EXCEEDED,
    ACTIVITY_OUT_OF_WINDOW,
    GATE_PAGINATION_INVALID,
    GATE_PAGE_CURSOR_INVALID,
    GATE_PAGE_CURSOR_MISSING,
    GATE_PAGE_LOOP,
    GATE_PAGE_OVERFLOW,
    TOOL_DESTRUCTIVE,
    TOOL_FINGERPRINT_MISMATCH,
    TOOL_NOT_ALLOWED,
    TOOL_NOT_READ_ONLY,
    TOOL_NOT_VERIFIED,
    TZ_INVALID,
    TZ_OFFSET_UNKNOWN,
    GarminMCPAdapter,
)
from app.adapters.garmin_contract import (
    CONTRACT,
    PINNED_FINGERPRINTS,
    R4_MAX_ACTIVITIES,
    R4_WINDOW_PAD_DAYS,
    TOOL_SAFETY,
    fingerprint_tool,
)
from app.adapters.garmin_mcp_client import make_http
from app.models.activity import Activity
from app.repository import sync as sync_repo
from app.services.source_adapter import apply_adapter_timezone
from app.services.sync import SyncRequest, SyncService

SESSION_ID = "sess-r4c1"
ENDPOINT = "http://127.0.0.1:8765/mcp"


# --------------------------------------------------------------------- fakes
def _tool(name: str, *, read_only: bool | None = True,
          destructive: bool = False, union: bool = False) -> dict:
    activity_id = {"anyOf": [{"type": "integer"}, {"type": "string"}]} if union else {"type": "string"}
    schema: dict = {"type": "object", "properties": {}, "required": []}
    if name in ("get_activity", "get_activity_splits"):
        schema = {"type": "object", "properties": {"activity_id": activity_id},
                  "required": ["activity_id"]}
    annotations: dict = {}
    if read_only is not None:
        annotations = {"readOnlyHint": read_only, "destructiveHint": destructive}
    return {"name": name, "description": f"{name}（fake）",
            "inputSchema": schema, "annotations": annotations}


DEFAULT_TOOLS = [
    _tool("get_activities_by_date"), _tool("get_activity", union=True),
    _tool("get_activity_splits", union=True), _tool("get_training_status"),
    _tool("get_training_load_trend"),
]


def _activity(activity_id: int, *, start: str = "2026-11-18 07:30:00",
              distance: float = 10_000.0, duration: int = 3600) -> dict:
    return {
        "id": activity_id, "name": f"Run {activity_id}", "type": "running",
        "start_time": start, "distance_meters": distance, "duration_seconds": duration,
        "avg_hr_bpm": 150, "max_hr_bpm": 175, "calories": 620,
        "elevation_gain_meters": 42.0, "elevation_loss_meters": 40.0,
    }


def _envelope(text: str) -> dict:
    return {"jsonrpc": "2.0", "id": 1,
            "result": {"content": [{"type": "text", "text": text}], "isError": False}}


class FakePagedTransport:
    """按页码返回预设响应；可精确控制 has_more / next_page / 溢出。"""

    def __init__(self, pages: dict[int, dict] | None = None, *,
                 tools: list[dict] | None = None) -> None:
        # pages[page] = {"activities": [...], "has_more": bool, "next_page": int|None|"omit"}
        self.pages = pages or {}
        self.tools = DEFAULT_TOOLS if tools is None else tools
        self.calls: list[tuple[str, dict | None, str | None]] = []
        self.cursor_requests: list[dict] = []
        self.init_count = 0

    @staticmethod
    def _json(payload: dict, status: int = 200, headers: dict | None = None):
        base = {"Content-Type": "application/json"}
        base.update(headers or {})
        return status, json.dumps(payload).encode("utf-8"), base

    def __call__(self, payload: dict, token: str | None, session_id: str | None):
        method = payload.get("method")
        params = payload.get("params") or {}
        self.calls.append((method, params, session_id))
        if method == "initialize":
            self.init_count += 1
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
            name = params.get("name")
            arguments = params.get("arguments") or {}
            if name != "get_activities_by_date":
                return self._json({"jsonrpc": "2.0", "id": 1,
                                   "error": {"code": -32601, "message": "unknown tool"}})
            self.cursor_requests.append(dict(arguments))
            page = int(arguments.get("page", 0))
            spec = self.pages.get(page, {"activities": [], "has_more": False})
            body = {
                "count": len(spec.get("activities") or []),
                "page": page,
                "page_size": int(arguments.get("page_size", 100)),
                "has_more": spec.get("has_more", False),
                "activities": list(spec.get("activities") or []),
            }
            next_page = spec.get("next_page", "omit")
            if next_page != "omit":
                body["next_page"] = next_page
            return self._json(_envelope(json.dumps(body, indent=2)))
        return self._json({"jsonrpc": "2.0", "id": 1, "error": {"code": -32601}})


def _r4_adapter(transport: FakePagedTransport, **kwargs) -> GarminMCPAdapter:
    """按生产装配口径构造（R4 策略 + 用户时区）。"""
    kwargs.setdefault("timezone_name", "Asia/Shanghai")
    return GarminMCPAdapter(
        endpoint=ENDPOINT,
        http=make_http(ENDPOINT, raw=transport),
        window_pad_days=R4_WINDOW_PAD_DAYS,
        max_activities=R4_MAX_ACTIVITIES,
        enforce_window=True,
        require_next_page=True,
        **kwargs,
    )


def _cfg(**options) -> SourceConfig:
    return SourceConfig(source_type="garmin_mcp", options={"endpoint": ENDPOINT, **options})


WEEK_SINCE = date(2026, 11, 17)
WEEK_UNTIL = date(2026, 11, 23)


def _fetch(adapter: GarminMCPAdapter, *, since: date = WEEK_SINCE,
           until: date = WEEK_UNTIL, **kwargs):
    return adapter.fetch_activities(since=since, until=until, **kwargs)


# =========================================================== A. 时区（7+）
def test_timezone_valid_zone_uses_local_offset():
    adapter = GarminMCPAdapter(endpoint=ENDPOINT, timezone_name="Asia/Shanghai")
    record = adapter.normalize(_activity(1, start="2026-11-18 07:30:00"))

    assert record.started_at == datetime(2026, 11, 17, 23, 30)  # 07:30+08:00 → UTC
    assert record.tz_offset_min == 480


def test_timezone_dst_spring_forward_switch():
    adapter = GarminMCPAdapter(endpoint=ENDPOINT, timezone_name="Europe/Berlin")
    before = adapter.normalize(_activity(1, start="2026-03-29 01:30:00"))
    after = adapter.normalize(_activity(2, start="2026-03-30 01:30:00"))

    assert before.tz_offset_min == 60    # CET
    assert after.tz_offset_min == 120    # CEST（2026-03-29 之后）
    assert before.started_at == datetime(2026, 3, 29, 0, 30)
    assert after.started_at == datetime(2026, 3, 29, 23, 30)


def test_timezone_winter_and_summer_offsets():
    adapter = GarminMCPAdapter(endpoint=ENDPOINT, timezone_name="Europe/Berlin")
    winter = adapter.normalize(_activity(1, start="2026-01-15 12:00:00"))
    summer = adapter.normalize(_activity(2, start="2026-07-15 12:00:00"))

    assert (winter.tz_offset_min, summer.tz_offset_min) == (60, 120)


def test_timezone_historical_date_offset():
    adapter = GarminMCPAdapter(endpoint=ENDPOINT, timezone_name="Europe/Berlin")
    record = adapter.normalize(_activity(1, start="1995-06-15 12:00:00"))

    assert record.tz_offset_min == 120  # 1995 年 6 月已是 CEST
    assert record.started_at == datetime(1995, 6, 15, 10, 0)


def test_timezone_explicit_utc_is_not_shifted_twice():
    adapter = GarminMCPAdapter(endpoint=ENDPOINT, timezone_name="Asia/Shanghai")
    record = adapter.normalize(_activity(1, start="2026-11-01T07:30:00Z"))

    assert record.tz_offset_min == 0
    assert record.started_at == datetime(2026, 11, 1, 7, 30)


def test_timezone_explicit_offset_is_respected():
    adapter = GarminMCPAdapter(endpoint=ENDPOINT, timezone_name="Asia/Shanghai")
    record = adapter.normalize(_activity(1, start="2026-11-01T07:30:00+02:00"))

    assert record.tz_offset_min == 120
    assert record.started_at == datetime(2026, 11, 1, 5, 30)


def test_timezone_missing_everywhere_fails_closed():
    adapter = GarminMCPAdapter(endpoint=ENDPOINT)  # 无用户时区、无固定偏移
    outcome = adapter.normalize_records([_activity(1), _activity(2)])

    assert outcome.ok is False and outcome.reason == TZ_OFFSET_UNKNOWN
    assert [item["reason"] for item in outcome.rejected] == [TZ_OFFSET_UNKNOWN, TZ_OFFSET_UNKNOWN]


def test_timezone_invalid_name_fails_closed_with_clear_error():
    adapter = GarminMCPAdapter(endpoint=ENDPOINT, timezone_name="Mars/Olympus")

    with pytest.raises(AdapterError) as exc:
        adapter.normalize_records([_activity(1)])
    assert exc.value.code == TZ_INVALID

    with pytest.raises(AdapterError) as exc2:
        _fetch(adapter)
    assert exc2.value.code == TZ_INVALID


def test_timezone_injected_by_assembly_point_reaches_adapter():
    adapter = GarminMCPAdapter(endpoint=ENDPOINT)
    assert adapter.timezone_name is None
    assert apply_adapter_timezone(adapter, "Asia/Tokyo") is True
    assert adapter.timezone_name == "Asia/Tokyo"
    assert adapter.normalize(_activity(1, start="2026-11-18 07:30:00")).tz_offset_min == 540
    # COROS 等不支持时区注入的适配器不受影响（不报错、不改行为）
    assert apply_adapter_timezone(object(), "Asia/Tokyo") is False


# ==================================================== B. 授权窗口（6）
def test_window_request_has_no_padding():
    transport = FakePagedTransport({0: {"activities": [], "has_more": False}})
    _fetch(_r4_adapter(transport))

    args = transport.cursor_requests[0]
    assert args["start_date"] == "2026-11-17"
    assert args["end_date"] == "2026-11-23"


def test_window_start_and_end_boundaries_are_kept():
    records = [
        _activity(1, start="2026-11-17 00:00:00"),
        _activity(2, start="2026-11-23 23:59:59"),
    ]
    transport = FakePagedTransport({0: {"activities": records, "has_more": False}})
    outcome = _fetch(_r4_adapter(transport))

    assert [item["id"] for item in outcome.records] == [1, 2]
    assert outcome.excluded == []


def test_window_before_start_is_excluded_not_persisted():
    records = [
        _activity(1, start="2026-11-16 23:59:59"),
        _activity(2, start="2026-11-18 07:00:00"),
    ]
    transport = FakePagedTransport({0: {"activities": records, "has_more": False}})
    outcome = _fetch(_r4_adapter(transport))

    assert [item["id"] for item in outcome.records] == [2]
    assert outcome.excluded == [{"index": 0, "reason": ACTIVITY_OUT_OF_WINDOW,
                                 "field": "start_time"}]


def test_window_after_end_is_excluded_not_persisted():
    records = [_activity(1, start="2026-11-24 00:30:00")]
    transport = FakePagedTransport({0: {"activities": records, "has_more": False}})
    outcome = _fetch(_r4_adapter(transport))

    assert outcome.records == []
    assert [item["reason"] for item in outcome.excluded] == [ACTIVITY_OUT_OF_WINDOW]


def test_window_uses_user_local_date_not_utc_date():
    # 2026-11-16T20:00Z 在 Asia/Shanghai 是 2026-11-17 04:00 → 授权起点应为 11-17
    transport = FakePagedTransport({0: {"activities": [], "has_more": False}})
    adapter = _r4_adapter(transport)
    adapter.fetch_page(_cfg(), None, datetime(2026, 11, 16, 20, 0), datetime(2026, 11, 23, 4, 0))

    args = transport.cursor_requests[0]
    assert args["start_date"] == "2026-11-17"
    assert args["end_date"] == "2026-11-23"


def test_window_unparseable_start_time_is_excluded():
    broken = _activity(1)
    broken["start_time"] = "not-a-timestamp"
    transport = FakePagedTransport({0: {"activities": [broken], "has_more": False}})
    outcome = _fetch(_r4_adapter(transport))

    assert outcome.records == []
    assert outcome.excluded[0]["field"] == "start_time"


# ================================================ C. 十条硬上限（8）
def test_limit_five_records_completes_normally():
    records = [_activity(i) for i in range(1, 6)]
    transport = FakePagedTransport({0: {"activities": records, "has_more": False}})
    outcome = _fetch(_r4_adapter(transport))

    assert len(outcome.records) == 5
    assert outcome.truncated is False and outcome.limit_reached is False
    assert transport.cursor_requests[0]["page_size"] == 10


def test_limit_exactly_ten_without_more_is_complete():
    records = [_activity(i) for i in range(1, 11)]
    transport = FakePagedTransport({0: {"activities": records, "has_more": False}})
    outcome = _fetch(_r4_adapter(transport))

    assert len(outcome.records) == 10
    assert outcome.truncated is False and outcome.limit_reached is False
    assert len(transport.cursor_requests) == 1


def test_limit_ten_with_has_more_marks_truncated_and_stops():
    records = [_activity(i) for i in range(1, 11)]
    transport = FakePagedTransport(
        {0: {"activities": records, "has_more": True, "next_page": 1}}
    )
    outcome = _fetch(_r4_adapter(transport))

    assert len(outcome.records) == 10
    assert outcome.truncated is True and outcome.limit_reached is True
    assert "ACTIVITY_LIMIT_REACHED" in outcome.pagination_warnings
    assert len(transport.cursor_requests) == 1  # 达到上限后不再请求下一页


def test_limit_rejects_response_with_more_items_than_requested():
    records = [_activity(i) for i in range(1, 13)]  # 请求 10 条却返回 12 条
    transport = FakePagedTransport({0: {"activities": records, "has_more": False}})

    with pytest.raises(AdapterError) as exc:
        _fetch(_r4_adapter(transport))
    assert exc.value.code == GATE_PAGE_OVERFLOW


def test_limit_shrinks_next_page_request_to_remaining_quota():
    page0 = [_activity(i) for i in range(1, 7)]  # 6 条
    page1 = [_activity(i) for i in range(7, 11)]  # 4 条（正好补到 10）
    transport = FakePagedTransport({
        0: {"activities": page0, "has_more": True, "next_page": 1},
        1: {"activities": page1, "has_more": True, "next_page": 2},
    })
    outcome = _fetch(_r4_adapter(transport))

    assert [request["page_size"] for request in transport.cursor_requests] == [10, 4]
    assert len(outcome.records) == 10
    assert outcome.truncated is True and outcome.limit_reached is True
    assert [request["page"] for request in transport.cursor_requests] == [0, 1]


def test_limit_never_reads_eleventh_record():
    page0 = [_activity(i) for i in range(1, 11)]
    transport = FakePagedTransport({
        0: {"activities": page0, "has_more": True, "next_page": 1},
        1: {"activities": [_activity(11)], "has_more": False},
    })
    outcome = _fetch(_r4_adapter(transport))

    assert len(outcome.records) == 10
    assert 1 not in [request["page"] for request in transport.cursor_requests]


def test_limit_cannot_be_raised_by_constructor_or_call_parameter():
    transport = FakePagedTransport({0: {"activities": [], "has_more": False}})
    adapter = GarminMCPAdapter(
        endpoint=ENDPOINT, http=make_http(ENDPOINT, raw=transport),
        timezone_name="Asia/Shanghai", window_pad_days=R4_WINDOW_PAD_DAYS,
        max_activities=1000,  # 试图抬高上限：被 R4_MAX_ACTIVITIES 天花板钳住
        enforce_window=True, require_next_page=True,
    )
    assert adapter._max_activities == 10

    adapter.fetch_activities(since=WEEK_SINCE, until=WEEK_UNTIL, limit=1000)
    assert transport.cursor_requests[0]["page_size"] == 10


def test_limit_truncation_marks_job_partial_not_succeeded(db, seeded_user):
    source = sync_repo.create_data_source(
        seeded_user.id, db, source_type="garmin_mcp", name="Garmin R4C1",
        implementation="Taxuspt/garmin_mcp",
        config_json={"endpoint": ENDPOINT}, is_enabled=1, status="configured",
    )
    db.commit()
    records = [_activity(i) for i in range(1, 11)]
    transport = FakePagedTransport(
        {0: {"activities": records, "has_more": True, "next_page": 1}}
    )
    adapter = _r4_adapter(transport)
    apply_adapter_timezone(adapter, "Asia/Shanghai")

    outcome = SyncService().run_sync(
        seeded_user.id, db,
        SyncRequest(data_source_id=source.id, trigger_type="manual",
                    since=datetime(2026, 11, 17), until=datetime(2026, 11, 23)),
        adapter=adapter,
    )

    assert outcome.status == "partial"
    assert outcome.truncated is True
    assert outcome.created == 10
    job_rows = db.execute(
        Activity.__table__.select().where(Activity.user_id == seeded_user.id)
    ).all()
    assert len(job_rows) == 10


# =================================================== D. 分页（7）
def test_pagination_follows_server_next_page():
    transport = FakePagedTransport({
        0: {"activities": [_activity(1)], "has_more": True, "next_page": 1},
        1: {"activities": [_activity(2)], "has_more": False},
    })
    outcome = _fetch(_r4_adapter(transport))

    assert [request["page"] for request in transport.cursor_requests] == [0, 1]
    assert [item["id"] for item in outcome.records] == [1, 2]


def test_pagination_honours_non_contiguous_next_page():
    transport = FakePagedTransport({
        0: {"activities": [_activity(1)], "has_more": True, "next_page": 5},
        5: {"activities": [_activity(2)], "has_more": False},
    })
    outcome = _fetch(_r4_adapter(transport))

    assert [request["page"] for request in transport.cursor_requests] == [0, 5]
    assert [item["id"] for item in outcome.records] == [1, 2]


def test_pagination_missing_next_page_fails_closed_in_strict_mode():
    transport = FakePagedTransport({0: {"activities": [_activity(1)], "has_more": True}})

    with pytest.raises(AdapterError) as exc:
        _fetch(_r4_adapter(transport))
    assert exc.value.code == GATE_PAGE_CURSOR_MISSING


def test_pagination_invalid_next_page_is_rejected():
    transport = FakePagedTransport(
        {0: {"activities": [_activity(1)], "has_more": True, "next_page": "2"}}
    )
    with pytest.raises(AdapterError) as exc:
        _fetch(_r4_adapter(transport))
    assert exc.value.code == GATE_PAGE_CURSOR_INVALID


def test_pagination_repeated_page_is_rejected():
    transport = FakePagedTransport({
        0: {"activities": [_activity(1)], "has_more": True, "next_page": 1},
        1: {"activities": [_activity(2)], "has_more": True, "next_page": 0},
    })
    with pytest.raises(AdapterError) as exc:
        _fetch(_r4_adapter(transport))
    assert exc.value.code == GATE_PAGE_LOOP


def test_pagination_next_page_without_has_more_stops_and_warns():
    transport = FakePagedTransport(
        {0: {"activities": [_activity(1)], "has_more": False, "next_page": 1}}
    )
    outcome = _fetch(_r4_adapter(transport))

    assert len(transport.cursor_requests) == 1
    assert "NEXT_PAGE_IGNORED_WITHOUT_HAS_MORE" in outcome.pagination_warnings


def test_pagination_max_pages_marks_truncated():
    pages = {i: {"activities": [_activity(i + 1)], "has_more": True,
                 "next_page": i + 1} for i in range(5)}
    transport = FakePagedTransport(pages)
    adapter = _r4_adapter(transport, max_pages=2)
    outcome = _fetch(adapter)

    assert len(transport.cursor_requests) == 2
    assert outcome.truncated is True
    assert "MAX_PAGES_REACHED" in outcome.pagination_warnings


def test_pagination_non_boolean_has_more_is_rejected():
    class WeirdHasMore(FakePagedTransport):
        def __call__(self, payload, token, session_id):
            if payload.get("method") == "tools/call":
                body = {"page": 0, "page_size": 10, "has_more": "yes", "activities": []}
                return self._json(_envelope(json.dumps(body)))
            return super().__call__(payload, token, session_id)

    with pytest.raises(AdapterError) as exc:
        _fetch(_r4_adapter(WeirdHasMore()))
    assert exc.value.code == GATE_PAGINATION_INVALID


# ============================================== E. 安全门禁（9）
def test_gate_allows_whitelisted_tool_with_baseline_verification():
    transport = FakePagedTransport({0: {"activities": [_activity(1)], "has_more": False}})
    adapter = _r4_adapter(transport)
    outcome = _fetch(adapter)

    assert outcome.verification == "baseline"
    assert adapter.verification_mode == "baseline"


def test_gate_rejects_tool_outside_whitelist():
    adapter = _r4_adapter(FakePagedTransport())
    with pytest.raises(AdapterError) as exc:
        adapter._assert_tool_allowed("delete_activity", CONTRACT.tools)
    assert exc.value.code == TOOL_NOT_ALLOWED

    # T10 白名单与活动白名单互不通用
    with pytest.raises(AdapterError) as exc2:
        adapter._assert_tool_allowed("get_training_load_trend", CONTRACT.tools)
    assert exc2.value.code == TOOL_NOT_ALLOWED


def test_gate_rejects_non_read_only_tool_from_live_list():
    tools = [_tool("get_activities_by_date", read_only=False),
             _tool("get_activity", union=True), _tool("get_activity_splits", union=True),
             _tool("get_training_status"), _tool("get_training_load_trend")]
    transport = FakePagedTransport({0: {"activities": [], "has_more": False}}, tools=tools)
    adapter = _r4_adapter(transport)
    adapter.test_connection(_cfg())  # live 校验记录 NOT_READ_ONLY
    assert adapter.verification_mode == "live"

    with pytest.raises(AdapterError) as exc:
        _fetch(adapter)
    assert exc.value.code == TOOL_NOT_READ_ONLY


def test_gate_rejects_tool_without_read_only_hint():
    tools = [_tool("get_activities_by_date", read_only=None),
             _tool("get_activity", union=True), _tool("get_activity_splits", union=True),
             _tool("get_training_status"), _tool("get_training_load_trend")]
    transport = FakePagedTransport({0: {"activities": [], "has_more": False}}, tools=tools)
    adapter = _r4_adapter(transport)
    adapter.test_connection(_cfg())

    with pytest.raises(AdapterError) as exc:
        _fetch(adapter)
    assert exc.value.code == TOOL_NOT_READ_ONLY


def test_gate_rejects_destructive_tool():
    tools = [_tool("get_activities_by_date", destructive=True),
             _tool("get_activity", union=True), _tool("get_activity_splits", union=True),
             _tool("get_training_status"), _tool("get_training_load_trend")]
    transport = FakePagedTransport({0: {"activities": [], "has_more": False}}, tools=tools)
    adapter = _r4_adapter(transport)
    adapter.test_connection(_cfg())

    with pytest.raises(AdapterError) as exc:
        _fetch(adapter)
    assert exc.value.code == TOOL_DESTRUCTIVE


def test_gate_t10_production_path_no_longer_skips_verification(monkeypatch):
    # 生产路径（t10_enabled=True）必须仍有有效验证状态；缺基线就 fail-closed。
    broken = dict(PINNED_FINGERPRINTS)
    broken.pop("get_training_load_trend")
    monkeypatch.setattr("app.adapters.garmin.PINNED_FINGERPRINTS", broken)
    adapter = GarminMCPAdapter(endpoint=ENDPOINT, http=make_http(ENDPOINT, raw=FakePagedTransport()),
                              t10_enabled=True, timezone_name="Asia/Shanghai")

    with pytest.raises(AdapterError) as exc:
        adapter.fetch_training_load_trend("2026-11-18", "2026-11-20")
    assert exc.value.code == TOOL_NOT_VERIFIED


def test_gate_is_enforced_before_any_underlying_call_tool():
    transport = FakePagedTransport({0: {"activities": [_activity(1)], "has_more": False}})
    adapter = _r4_adapter(transport)

    with pytest.raises(AdapterError) as exc:
        adapter._assert_tool_allowed("delete_activity", CONTRACT.tools)
    assert exc.value.code == TOOL_NOT_ALLOWED
    assert [call[0] for call in transport.calls if call[0] == "tools/call"] == []


def test_fingerprint_detects_union_change_but_coros_hash_does_not():
    transport_tools = {tool["name"]: tool for tool in DEFAULT_TOOLS}
    original = transport_tools["get_activity"]
    changed = copy.deepcopy(original)
    changed["inputSchema"]["properties"]["activity_id"]["anyOf"] = [{"type": "string"}]

    assert fingerprint_tool(original) != fingerprint_tool(changed)
    # 旧指纹（COROS 域）对 union 变化不敏感 —— 这正是本轮新增 Garmin 指纹的原因
    assert (coros_gate.schema_hash(coros_gate.sanitize_tool(original))
            == coros_gate.schema_hash(coros_gate.sanitize_tool(changed)))


def test_fingerprint_detects_numeric_bound_change():
    base = _tool("get_activities_by_date")
    base["inputSchema"]["properties"]["page_size"] = {"type": "integer", "default": 100}
    bounded = copy.deepcopy(base)
    bounded["inputSchema"]["properties"]["page_size"]["maximum"] = 200

    assert fingerprint_tool(base) != fingerprint_tool(bounded)


def test_pinned_fingerprints_match_contract_baseline():
    # 钉住值与安全基线必须覆盖契约里的全部工具，否则逐调用门禁会 fail-closed。
    required = {*CONTRACT.tools, *CONTRACT.t10_tools}
    assert required <= set(PINNED_FINGERPRINTS)
    assert required <= set(TOOL_SAFETY)
    assert all(value["read_only"] and not value["destructive"]
               for value in TOOL_SAFETY.values())


def test_shape_verified_flag_is_enforced_on_garmin_path(monkeypatch):
    from app.adapters.garmin_contract import CONTRACT as GARMIN_CONTRACT

    unverified = copy.copy(GARMIN_CONTRACT.shapes["get_activities_by_date"])
    object.__setattr__(unverified, "verified", False)
    monkeypatch.setitem(GARMIN_CONTRACT.shapes, "get_activities_by_date", unverified)

    transport = FakePagedTransport({0: {"activities": [_activity(1)], "has_more": False}})
    adapter = _r4_adapter(transport)
    with pytest.raises(AdapterError) as exc:
        _fetch(adapter)
    assert exc.value.code == "SHAPE_UNVERIFIED"


def test_sync_counts_excluded_records_as_rejected(db, seeded_user):
    source = sync_repo.create_data_source(
        seeded_user.id, db, source_type="garmin_mcp", name="Garmin window",
        implementation="Taxuspt/garmin_mcp",
        config_json={"endpoint": ENDPOINT}, is_enabled=1, status="configured",
    )
    db.commit()
    records = [_activity(1, start="2026-11-16 23:00:00"),
               _activity(2, start="2026-11-18 07:00:00")]
    transport = FakePagedTransport({0: {"activities": records, "has_more": False}})
    adapter = _r4_adapter(transport)

    outcome = SyncService().run_sync(
        seeded_user.id, db,
        SyncRequest(data_source_id=source.id, trigger_type="manual",
                    since=datetime(2026, 11, 17), until=datetime(2026, 11, 23)),
        adapter=adapter,
    )

    assert outcome.status == "partial"
    assert outcome.skipped_invalid == 1
    assert outcome.created == 1
    assert ACTIVITY_LIMIT_EXCEEDED not in {outcome.error_code}


# =============================== G. 独立复核 M1/M2/M3 的回归用例
def test_window_filter_does_not_double_apply_explicit_offset():
    """M1：带显式偏移的时间不得被二次应用偏移（既不能误删，也不能放行越界）。"""
    # 真实本地时间 = 2026-11-17 00:30（窗口内）；UTC = 2026-11-16 16:30
    inside = _activity(1, start="2026-11-16T18:30:00+02:00")
    # 真实本地时间 = 2026-11-24 01:00（窗口外）；UTC = 2026-11-23 17:00
    outside = _activity(2, start="2026-11-23T19:00:00+02:00")
    transport = FakePagedTransport(
        {0: {"activities": [inside, outside], "has_more": False}}
    )
    outcome = _fetch(_r4_adapter(transport))

    assert [item["id"] for item in outcome.records] == [1]
    assert outcome.excluded == [{"index": 1, "reason": ACTIVITY_OUT_OF_WINDOW,
                                 "field": "start_time"}]


def test_window_filter_uses_source_offset_when_user_zone_absent():
    """M1 同源：没有用户 IANA 时区时，用数据源固定偏移判定，而不是丢弃记录。"""
    transport = FakePagedTransport({
        0: {"activities": [_activity(1, start="2026-11-18T01:00:00Z"),
                           _activity(2, start="2026-11-18 09:00:00")],
            "has_more": False}
    })
    adapter = GarminMCPAdapter(
        endpoint=ENDPOINT, http=make_http(ENDPOINT, raw=transport),
        tz_offset_min=480, window_pad_days=0, max_activities=R4_MAX_ACTIVITIES,
        enforce_window=True, require_next_page=True,
    )
    outcome = _fetch(adapter)

    assert [item["id"] for item in outcome.records] == [1, 2]
    assert outcome.excluded == []


def test_tz_aware_since_until_do_not_widen_window(db, seeded_user):
    """M2：带 +08:00 偏移的 since/until 必须先换算 UTC，否则窗口右端会多一天。"""
    from datetime import timedelta, timezone as dt_timezone

    source = sync_repo.create_data_source(
        seeded_user.id, db, source_type="garmin_mcp", name="Garmin tz-aware",
        implementation="Taxuspt/garmin_mcp",
        config_json={"endpoint": ENDPOINT}, is_enabled=1, status="configured",
    )
    db.commit()
    transport = FakePagedTransport({0: {"activities": [], "has_more": False}})
    adapter = _r4_adapter(transport)
    tz8 = dt_timezone(timedelta(hours=8))

    SyncService().run_sync(
        seeded_user.id, db,
        SyncRequest(data_source_id=source.id, trigger_type="manual",
                    since=datetime(2026, 11, 17, 0, 0, tzinfo=tz8),
                    until=datetime(2026, 11, 17, 23, 59, tzinfo=tz8)),
        adapter=adapter,
    )

    args = transport.cursor_requests[0]
    assert args["start_date"] == "2026-11-17"
    assert args["end_date"] == "2026-11-17"  # 不是 11-18


@pytest.mark.private_replay
def test_pinned_fingerprints_match_real_tools_list_evidence():
    """M3 素材核对：钉住值必须能用真实 tools/list 证据精确复算。"""
    import pathlib

    evidence = (pathlib.Path(__file__).resolve().parents[2]
                / "evidence" / "r4_b" / "tools_list_sanitized.json")
    # 证据缺失时硬失败：静默 skip 会让指纹用例"看起来通过"。
    assert evidence.exists(), "缺少 R4-B 真实 tools/list 证据（本用例不允许 skip）"
    raw = json.loads(evidence.read_text(encoding="utf-8"))["result"]["tools"]
    by_name = {tool["name"]: tool for tool in raw}

    for name in (*CONTRACT.tools, *CONTRACT.t10_tools):
        assert fingerprint_tool(by_name[name]) == PINNED_FINGERPRINTS[name]


def test_live_fingerprint_drift_blocks_calls_when_enforced(monkeypatch):
    """M3：live tools/list 里 anyOf 被改动 → 指纹比对失败 → 拒绝业务调用。"""
    tampered = synthetic_garmin_inventory(monkeypatch)  # 基线：全部与钉住值一致
    for tool in tampered:
        if tool["name"] == "get_activity":
            tool["inputSchema"]["properties"]["activity_id"]["anyOf"] = [{"type": "string"}]
    transport = FakePagedTransport({0: {"activities": [_activity(1)], "has_more": False}},
                                   tools=tampered)
    adapter = GarminMCPAdapter(
        endpoint=ENDPOINT, http=make_http(ENDPOINT, raw=transport),
        timezone_name="Asia/Shanghai", window_pad_days=0,
        max_activities=R4_MAX_ACTIVITIES, enforce_window=True, require_next_page=True,
        enforce_pinned_fingerprints=True,
    )

    result = adapter.test_connection(_cfg())
    assert result.details["verified"] is False
    assert "TOOL_FINGERPRINT_MISMATCH" in result.message
    assert "get_activity" in result.message

    with pytest.raises(AdapterError) as exc:
        _fetch(adapter)
    assert exc.value.code == TOOL_FINGERPRINT_MISMATCH


def test_live_fingerprint_numeric_bound_change_is_detected(monkeypatch):
    """M3：数值边界（maximum）变化同样要能被指纹比对发现。"""
    tampered = synthetic_garmin_inventory(monkeypatch)
    for tool in tampered:
        if tool["name"] == "get_activities_by_date":
            tool["inputSchema"]["properties"]["page_size"]["maximum"] = 5000
    transport = FakePagedTransport({0: {"activities": [], "has_more": False}}, tools=tampered)
    adapter = GarminMCPAdapter(
        endpoint=ENDPOINT, http=make_http(ENDPOINT, raw=transport),
        timezone_name="Asia/Shanghai", enforce_pinned_fingerprints=True,
    )

    result = adapter.test_connection(_cfg())
    assert result.details["verified"] is False
    assert "TOOL_FINGERPRINT_MISMATCH" in result.message


def test_untampered_evidence_tools_pass_fingerprint_enforcement(monkeypatch):
    """M3 反向验证：未改动的合成工具条目必须通过（避免"永远失败"的假门禁）。"""
    tools = synthetic_garmin_inventory(monkeypatch)
    transport = FakePagedTransport({0: {"activities": [_activity(1)], "has_more": False}},
                                   tools=tools)
    adapter = GarminMCPAdapter(
        endpoint=ENDPOINT, http=make_http(ENDPOINT, raw=transport),
        timezone_name="Asia/Shanghai", window_pad_days=0,
        max_activities=R4_MAX_ACTIVITIES, enforce_window=True, require_next_page=True,
        enforce_pinned_fingerprints=True,
    )

    result = adapter.test_connection(_cfg())
    assert result.details["verified"] is True
    assert _fetch(adapter).verification == "live"


def test_enforce_window_requires_time_basis_before_any_request():
    """复核建议 #1：启用窗口强制但无时区来源时，不发"按 UTC 猜日期"的请求。"""
    transport = FakePagedTransport({0: {"activities": [], "has_more": False}})
    adapter = GarminMCPAdapter(
        endpoint=ENDPOINT, http=make_http(ENDPOINT, raw=transport),
        enforce_window=True, require_next_page=True,
    )
    with pytest.raises(AdapterError) as exc:
        adapter.fetch_page(_cfg(), None, datetime(2026, 11, 17), datetime(2026, 11, 23))
    assert exc.value.code == TZ_OFFSET_UNKNOWN
    assert transport.cursor_requests == []
