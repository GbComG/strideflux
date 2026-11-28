"""R4-C1-R1 定向回归：M1 窗口过滤 / M2 aware 窗口输入 / M3 指纹运行时门禁 / 逐调用门禁 / tzdata。

全部使用 Fake HTTP / Fake MCP 传输；数据库走 conftest 的隔离测试库。
本文件不发起任何真实 Garmin / COROS 请求。

命名约定：本文件只覆盖《R4-C1 第二轮独立复核》M1/M2/M3 与门禁加固的**新增**用例，
既有 53 条用例保持在 ``tests/test_r4_c1_remediation.py`` 不动。
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.garmin_schema_fixtures import synthetic_garmin_inventory
from app.adapters.base import AdapterError, SourceConfig
from app.adapters.garmin import (
    TOOL_FINGERPRINT_MISMATCH,
    TOOL_NOT_ALLOWED,
    TOOL_NOT_VERIFIED,
    GarminMCPAdapter,
)
from app.adapters.garmin_contract import CONTRACT, PINNED_FINGERPRINTS, fingerprint_tool
from app.adapters.garmin_mcp_client import make_http
from app.repository import sync as sync_repo
from app.services.sync import SyncRequest, SyncService

ENDPOINT = "http://127.0.0.1:8765/mcp"
SESSION_ID = "sess-r4c1r1"
BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent
EVIDENCE_TOOLS = PROJECT_ROOT / "evidence" / "r4_b" / "tools_contract.json"


# --------------------------------------------------------------------- fakes
class FakeTransport:
    """按页码返回预设响应；可注入 on_call 钩子、404 触发与工具清单。"""

    def __init__(self, pages: dict[int, dict] | None = None, *, tools: list[dict] | None = None,
                 reject_first_call: bool = False, on_tools_call=None) -> None:
        self.pages = pages or {}
        self.tools = tools or []
        self.reject_first_call = reject_first_call
        self.on_tools_call = on_tools_call
        self.calls: list[tuple[str, dict]] = []
        self.tool_call_args: list[dict] = []
        self.init_count = 0

    @staticmethod
    def _json(payload: dict, status: int = 200, headers: dict | None = None):
        base = {"Content-Type": "application/json"}
        base.update(headers or {})
        return status, json.dumps(payload).encode("utf-8"), base

    @staticmethod
    def _envelope(text: str) -> dict:
        return {"jsonrpc": "2.0", "id": 1,
                "result": {"content": [{"type": "text", "text": text}], "isError": False}}

    def __call__(self, payload, token, session_id):
        method = payload.get("method")
        params = payload.get("params") or {}
        self.calls.append((method, dict(params)))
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
            args = dict(params.get("arguments") or {})
            self.tool_call_args.append(args)
            if self.on_tools_call is not None:
                self.on_tools_call(len(self.tool_call_args), args)
            if self.reject_first_call and len(self.tool_call_args) == 1:
                return self._json({"jsonrpc": "2.0", "id": 1,
                                   "error": {"code": -32600, "message": "session expired"}},
                                  status=404)
            page = int(args.get("page", 0))
            spec = self.pages.get(page, {"activities": [], "has_more": False})
            body = {
                "count": len(spec.get("activities") or []),
                "page": page,
                "page_size": int(args.get("page_size", 100)),
                "has_more": spec.get("has_more", False),
                "activities": list(spec.get("activities") or []),
            }
            if "next_page" in spec:
                body["next_page"] = spec["next_page"]
            return self._json(self._envelope(json.dumps(body, indent=2)))
        return self._json({"jsonrpc": "2.0", "id": 1, "error": {"code": -32601}})


def _cfg(**options) -> SourceConfig:
    return SourceConfig(source_type="garmin_mcp", options={"endpoint": ENDPOINT, **options})


def _activity(activity_id: int, *, start: str = "2026-11-18 07:30:00") -> dict:
    return {
        "id": activity_id, "name": f"Run {activity_id}", "type": "running",
        "start_time": start, "distance_meters": 10_000.0, "duration_seconds": 3600,
        "avg_hr_bpm": 150, "max_hr_bpm": 175, "calories": 620,
        "elevation_gain_meters": 42.0, "elevation_loss_meters": 40.0,
    }


def _r4_adapter(transport: FakeTransport, **kwargs) -> GarminMCPAdapter:
    kwargs.setdefault("timezone_name", "Asia/Shanghai")
    return GarminMCPAdapter(
        endpoint=ENDPOINT,
        http=make_http(ENDPOINT, raw=transport),
        window_pad_days=0,
        max_activities=10,
        enforce_window=True,
        require_next_page=True,
        **kwargs,
    )


WEEK_SINCE = date(2026, 11, 17)
WEEK_UNTIL = date(2026, 11, 23)


# ============================================================ A. M1 窗口过滤
@pytest.mark.parametrize(
    ("raw_start", "expected_kept"),
    [
        # +02:00：真实本地（Asia/Shanghai）2026-11-17 00:30 → 窗口内
        ("2026-11-16T18:30:00+02:00", True),
        # +02:00：真实本地 2026-11-24 01:00 → 窗口外（第二轮报告的反例）
        ("2026-11-23T19:00:00+02:00", False),
        # -05:00：真实本地 2026-11-17 00:30 → 窗口内
        ("2026-11-16T11:30:00-05:00", True),
        # -05:00：真实本地 2026-11-24 00:30 → 窗口外
        ("2026-11-23T11:30:00-05:00", False),
        # Z：真实本地 2026-11-17 04:00 → 窗口内
        ("2026-11-16T20:00:00Z", True),
        # Z：真实本地 2026-11-24 00:30 → 窗口外
        ("2026-11-23T16:30:00Z", False),
    ],
)
def test_window_filter_explicit_offsets_use_real_instant(raw_start, expected_kept):
    """M1：显式偏移必须以真实时间点为准，不得二次套用偏移。"""
    adapter = GarminMCPAdapter(endpoint=ENDPOINT, timezone_name="Asia/Shanghai",
                               enforce_window=True, max_activities=10)
    kept, excluded = adapter._apply_window_filter(
        [_activity(1, start=raw_start)], since=WEEK_SINCE, until=WEEK_UNTIL
    )
    assert bool(kept) is expected_kept
    if expected_kept:
        assert excluded == []
    else:
        assert [item["reason"] for item in excluded] == ["ACTIVITY_OUT_OF_WINDOW"]


def test_window_filter_r2_counterexamples_in_one_batch():
    """M1 反例复现：同批次一内一外，必须一保一剔（修复前两个方向都错）。"""
    transport = FakeTransport({0: {"activities": [
        _activity(1, start="2026-11-16T18:30:00+02:00"),   # 本地 11-17 00:30 窗口内
        _activity(2, start="2026-11-23T19:00:00+02:00"),   # 本地 11-24 01:00 窗口外
    ], "has_more": False}})
    outcome = _r4_adapter(transport).fetch_activities(since=WEEK_SINCE, until=WEEK_UNTIL)

    assert [item["id"] for item in outcome.records] == [1]
    assert outcome.excluded == [
        {"index": 1, "reason": "ACTIVITY_OUT_OF_WINDOW", "field": "start_time"}
    ]


def test_window_filter_without_zone_uses_wall_clock_for_naive_time():
    """M1 原则 7：无时区文本沿用本地墙钟语义，不得当作 UTC。"""
    adapter = GarminMCPAdapter(endpoint=ENDPOINT, timezone_name="Asia/Shanghai",
                               enforce_window=True, max_activities=10)
    kept, excluded = adapter._apply_window_filter(
        [_activity(1, start="2026-11-17 00:00:00"),
         _activity(2, start="2026-11-23 23:59:59"),
         _activity(3, start="2026-11-16 23:59:59")],
        since=WEEK_SINCE, until=WEEK_UNTIL,
    )
    assert [item["id"] for item in kept] == [1, 2]
    assert [item["index"] for item in excluded] == [2]


def test_window_filter_offset_only_fallback_matches_user_zone_for_same_offset():
    """M1：仅数据源固定偏移 +480 时，与 Asia/Shanghai 判定一致（不丢记录）。"""
    records = [_activity(1, start="2026-11-18T01:00:00Z"),
               _activity(2, start="2026-11-18 09:00:00")]
    zone_adapter = GarminMCPAdapter(endpoint=ENDPOINT, timezone_name="Asia/Shanghai",
                                    enforce_window=True, max_activities=10)
    offset_adapter = GarminMCPAdapter(endpoint=ENDPOINT, tz_offset_min=480,
                                      enforce_window=True, max_activities=10)

    zone_kept, zone_exc = zone_adapter._apply_window_filter(
        copy.deepcopy(records), since=WEEK_SINCE, until=WEEK_UNTIL)
    off_kept, off_exc = offset_adapter._apply_window_filter(
        copy.deepcopy(records), since=WEEK_SINCE, until=WEEK_UNTIL)

    assert [item["id"] for item in zone_kept] == [1, 2] == [item["id"] for item in off_kept]
    assert zone_exc == off_exc == []


def test_window_filter_without_any_tz_basis_excludes_explicit_offset():
    """M1 原则 6：两种时区来源都缺失时，带显式偏移的记录必须剔除（fail-closed）。"""
    adapter = GarminMCPAdapter(endpoint=ENDPOINT, enforce_window=True, max_activities=10)
    kept, excluded = adapter._apply_window_filter(
        [_activity(1, start="2026-11-18T01:00:00Z")], since=WEEK_SINCE, until=WEEK_UNTIL
    )
    assert kept == []
    assert [item["reason"] for item in excluded] == ["ACTIVITY_OUT_OF_WINDOW"]


def test_window_filter_dst_switch_day_uses_local_wall_clock_date():
    """M1：DST 切换日（Europe/Berlin 2026-03-29）按墙钟日期判定，不因偏移跳日。"""
    adapter = GarminMCPAdapter(endpoint=ENDPOINT, timezone_name="Europe/Berlin",
                               enforce_window=True, max_activities=10)
    kept, excluded = adapter._apply_window_filter(
        [_activity(1, start="2026-03-29 01:30:00"),
         _activity(2, start="2026-03-29 23:30:00"),
         _activity(3, start="2026-03-28 23:30:00")],
        since=date(2026, 3, 29), until=date(2026, 3, 29),
    )
    assert [item["id"] for item in kept] == [1, 2]
    assert [item["index"] for item in excluded] == [2]


# ============================================================ B. M2 窗口输入
def _run_sync(seeded_user, db, since: datetime, until: datetime):
    source = sync_repo.create_data_source(
        seeded_user.id, db, source_type="garmin_mcp", name="Garmin R4C1R1",
        implementation="Taxuspt/garmin_mcp",
        config_json={"endpoint": ENDPOINT}, is_enabled=1, status="configured",
    )
    db.commit()
    transport = FakeTransport({0: {"activities": [], "has_more": False}})
    adapter = _r4_adapter(transport)
    SyncService().run_sync(
        seeded_user.id, db,
        SyncRequest(data_source_id=source.id, trigger_type="manual",
                    since=since, until=until),
        adapter=adapter,
    )
    assert transport.tool_call_args, "未发出任何 MCP 取数请求"
    return transport.tool_call_args[0]


@pytest.mark.parametrize(
    ("since", "until", "label"),
    [
        # 授权窗口 = Asia/Shanghai 2026-11-17 00:00 ~ 23:59，用不同偏移写法表达
        (datetime(2026, 11, 17, 0, 0, tzinfo=timezone(timedelta(hours=8))),
         datetime(2026, 11, 17, 23, 59, tzinfo=timezone(timedelta(hours=8))), "+08:00"),
        (datetime(2026, 11, 16, 18, 0, tzinfo=timezone(timedelta(hours=2))),
         datetime(2026, 11, 17, 17, 59, tzinfo=timezone(timedelta(hours=2))), "+02:00"),
        (datetime(2026, 11, 16, 11, 0, tzinfo=timezone(timedelta(hours=-5))),
         datetime(2026, 11, 17, 10, 59, tzinfo=timezone(timedelta(hours=-5))), "-05:00"),
        (datetime(2026, 11, 16, 16, 0, tzinfo=UTC),
         datetime(2026, 11, 17, 15, 59, tzinfo=UTC), "Z(UTC aware)"),
        # naive 保持既有 UTC 语义（公有接口不变）
        (datetime(2026, 11, 16, 16, 0), datetime(2026, 11, 17, 15, 59), "naive=UTC"),
    ],
)
def test_authorized_single_day_window_is_exact(seeded_user, db, since, until, label):
    """M2：带偏移的 since/until 必须先换算 UTC；单日授权不得变成 11-17~11-18。"""
    args = _run_sync(seeded_user, db, since, until)
    assert args["start_date"] == "2026-11-17", f"{label} 起点漂移"
    assert args["end_date"] == "2026-11-17", f"{label} 终点漂移"


def test_input_offset_differs_from_user_zone_still_maps_to_user_local_day(seeded_user, db):
    """M2：输入偏移(-05:00) 与用户时区(Asia/Shanghai) 不同时，仍按用户本地日取窗口。"""
    args = _run_sync(
        seeded_user, db,
        datetime(2026, 11, 16, 11, 0, tzinfo=timezone(timedelta(hours=-5))),
        datetime(2026, 11, 17, 10, 59, tzinfo=timezone(timedelta(hours=-5))),
    )
    assert (args["start_date"], args["end_date"]) == ("2026-11-17", "2026-11-17")


def test_utc_naive_helper_keeps_aware_and_naive_semantics():
    """M2 单元：_utc_naive 只对 aware 做换算，naive 原样保留。"""
    from app.services.sync import _utc_naive

    aware = datetime(2026, 11, 17, 8, 30, tzinfo=timezone(timedelta(hours=8)))
    assert _utc_naive(aware) == datetime(2026, 11, 17, 0, 30)
    naive = datetime(2026, 11, 17, 0, 30)
    assert _utc_naive(naive) == naive


# ====================================================== C. M3 指纹运行时门禁
def _evidence_tools() -> list[dict]:
    """R4-B 真实 tools/list 原始条目（含 inputSchema）；缺失则跳过而不伪造。"""
    assert EVIDENCE_TOOLS.is_file(), "私有回放需提供 R4-B 工具契约文件"
    payload = json.loads(EVIDENCE_TOOLS.read_text(encoding="utf-8"))
    tools = []
    for item in payload["tools"]:
        tools.append({
            "name": item["name"],
            "description": item.get("description") or "",
            "inputSchema": item.get("input_schema"),
            "annotations": item.get("annotations") or {},
        })
    return tools


def _by_name(tools: list[dict]) -> dict[str, dict]:
    return {tool["name"]: tool for tool in tools}


def _fp_adapter(transport: FakeTransport) -> GarminMCPAdapter:
    return GarminMCPAdapter(
        endpoint=ENDPOINT, http=make_http(ENDPOINT, raw=transport),
        timezone_name="Asia/Shanghai", window_pad_days=0, max_activities=10,
        enforce_window=True, require_next_page=True, enforce_pinned_fingerprints=True,
    )


@pytest.mark.private_replay
def test_all_six_pinned_fingerprints_match_evidence_baseline():
    """M3 素材：6 个钉住值必须能用证据里的原始 Schema 精确复算。"""
    by = _by_name(_evidence_tools())
    for name, pinned in PINNED_FINGERPRINTS.items():
        assert fingerprint_tool(by[name]) == pinned, f"{name} 与证据不一致"


def _mutated_tools(label: str, monkeypatch) -> list[dict]:
    """按变异标签返回 tools/list 条目；未登记的标签直接失败（防止拼错标签静默通过）。"""
    tools = synthetic_garmin_inventory(monkeypatch)
    by = _by_name(tools)
    if label == "anyOf":
        by["get_activity"]["inputSchema"]["properties"]["activity_id"]["anyOf"] = [
            {"type": "string"}
        ]
    elif label == "maximum":
        by["get_activities_by_date"]["inputSchema"]["properties"]["page_size"]["maximum"] = 5000
    elif label == "minimum":
        by["get_activities_by_date"]["inputSchema"]["properties"]["page_size"]["minimum"] = 0
    elif label == "required":
        by["get_activities_by_date"]["inputSchema"]["required"].append("activity_type")
    elif label == "missing_tool":
        # 必须从 tools 列表里删除，而不是只从名称映射里 pop
        tools = [tool for tool in tools if tool["name"] != "get_activity_splits"]
    else:  # pragma: no cover
        raise AssertionError(f"未登记的变异标签：{label}")
    return tools


@pytest.mark.parametrize(
    "label", ["anyOf", "maximum", "minimum", "required", "missing_tool"]
)
def test_live_schema_mutation_blocks_tool_calls(label, monkeypatch):
    """M3：服务端 Schema 结构变化必须导致**实际调用被拒**，而不是只换个哈希。"""
    transport = FakeTransport({0: {"activities": [_activity(1)], "has_more": False}},
                              tools=_mutated_tools(label, monkeypatch))
    adapter = _fp_adapter(transport)

    result = adapter.test_connection(_cfg())
    assert result.details["verified"] is False, f"{label}: live 校验不应通过"
    assert adapter.verification_mode == "live"  # 失败状态已记录，不回落 baseline

    with pytest.raises(AdapterError) as exc:
        adapter.fetch_activities(since=WEEK_SINCE, until=WEEK_UNTIL)
    assert exc.value.code in {TOOL_FINGERPRINT_MISMATCH, TOOL_NOT_VERIFIED}, label
    assert transport.tool_call_args == [], f"{label}: 门禁失败后不得发出业务调用"


def test_missing_pinned_fingerprint_entry_blocks_calls(monkeypatch):
    """M3：缺少 pin 时拒绝（不允许"没有基线就当通过"）。"""
    tools = synthetic_garmin_inventory(monkeypatch)
    broken = dict(PINNED_FINGERPRINTS)
    broken.pop("get_training_load_trend")
    monkeypatch.setattr("app.adapters.garmin.PINNED_FINGERPRINTS", broken)

    transport = FakeTransport({0: {"activities": [_activity(1)], "has_more": False}},
                              tools=tools)
    adapter = _fp_adapter(transport)
    result = adapter.test_connection(_cfg())

    assert result.details["verified"] is False
    assert "TOOL_NOT_VERIFIED" in result.message
    with pytest.raises(AdapterError) as exc:
        adapter.fetch_activities(since=WEEK_SINCE, until=WEEK_UNTIL)
    assert exc.value.code in {TOOL_FINGERPRINT_MISMATCH, TOOL_NOT_VERIFIED}
    assert transport.tool_call_args == []


def test_untampered_evidence_schema_passes_and_calls_succeed(monkeypatch):
    """M3 反向：未改动契约必须通过，且业务调用正常。"""
    tools = synthetic_garmin_inventory(monkeypatch)
    transport = FakeTransport({0: {"activities": [_activity(1)], "has_more": False}},
                              tools=tools)
    adapter = _fp_adapter(transport)

    assert adapter.test_connection(_cfg()).details["verified"] is True
    outcome = adapter.fetch_activities(since=WEEK_SINCE, until=WEEK_UNTIL)
    assert [item["id"] for item in outcome.records] == [1]
    assert outcome.verification == "live"
    assert len(transport.tool_call_args) == 1


def _fake_tools() -> list[dict]:
    """最小的 fake tools/list（只读、非破坏），用于"未开启 pin enforcement"口径。"""
    tools = []
    for name in (*CONTRACT.tools, *CONTRACT.t10_tools):
        tools.append({
            "name": name,
            "description": f"{name}（fake）",
            "inputSchema": {"type": "object", "properties": {}, "required": []},
            "annotations": {"readOnlyHint": True, "destructiveHint": False},
        })
    return tools


def test_pinned_enforcement_off_by_default_keeps_fake_tests_working():
    """M3：未开启 pin enforcement 的适配器（fake 测试口径）行为不变。"""
    transport = FakeTransport({0: {"activities": [_activity(1)], "has_more": False}},
                              tools=_fake_tools())
    adapter = GarminMCPAdapter(endpoint=ENDPOINT, http=make_http(ENDPOINT, raw=transport),
                               timezone_name="Asia/Shanghai", enforce_window=True,
                               max_activities=10)
    adapter.test_connection(_cfg())
    assert adapter.verification_mode == "live"
    assert len(adapter.fetch_activities(since=WEEK_SINCE, until=WEEK_UNTIL).records) == 1


# ============================================================ D. 逐调用门禁
def test_gate_runs_before_every_call_tool_in_page_loop():
    """门禁必须逐次执行：2 页 = 循环前 1 次 + Adapter 每页 2 次 + 客户端每页 1 次。"""
    transport = FakeTransport({
        0: {"activities": [_activity(1)], "has_more": True, "next_page": 1},
        1: {"activities": [_activity(2)], "has_more": False},
    })
    adapter = _r4_adapter(transport)
    gate_calls: list[str] = []
    original = adapter._assert_tool_allowed

    def counting(name, allowed):
        gate_calls.append(name)
        return original(name, allowed)

    adapter._assert_tool_allowed = counting  # type: ignore[method-assign]
    outcome = adapter.fetch_activities(since=WEEK_SINCE, until=WEEK_UNTIL)

    assert len(outcome.records) == 2
    assert len(transport.tool_call_args) == 2
    # Adapter 循环前 1 次 + 每页 Adapter gate 1 次 + 每页客户端前后两次 guard。
    assert len(gate_calls) == 7


def test_gate_state_invalidated_between_pages_blocks_second_call():
    """若验证状态在翻页之间失效，下一页的调用必须被拒绝（不能只在入口检查一次）。"""
    holder: dict[str, GarminMCPAdapter] = {}

    def invalidate_after_page0(index: int, args: dict) -> None:
        if index == 1:
            holder["adapter"]._tool_verification = {
                "mode": "live", "ok": True,
                "tools": {"get_activities_by_date": {
                    "read_only": True, "destructive": False,
                    "fingerprint": "x", "fingerprint_ok": False}},
            }

    transport = FakeTransport({
        0: {"activities": [_activity(1)], "has_more": True, "next_page": 1},
        1: {"activities": [_activity(2)], "has_more": False},
    }, on_tools_call=invalidate_after_page0)
    adapter = _r4_adapter(transport, enforce_pinned_fingerprints=True)
    holder["adapter"] = adapter

    with pytest.raises(AdapterError) as exc:
        adapter.fetch_activities(since=WEEK_SINCE, until=WEEK_UNTIL)
    assert exc.value.code == TOOL_FINGERPRINT_MISMATCH
    assert len(transport.tool_call_args) == 1  # 第二页从未发出


def test_unknown_tool_is_rejected_without_any_request():
    transport = FakeTransport({0: {"activities": [], "has_more": False}})
    adapter = _r4_adapter(transport)
    with pytest.raises(AdapterError) as exc:
        adapter._assert_tool_allowed("delete_activity", CONTRACT.tools)
    assert exc.value.code == TOOL_NOT_ALLOWED
    assert transport.tool_call_args == []


def test_session_recovery_retry_rechecks_gate_and_succeeds():
    """会话恢复（404）后的重试必须重新过门禁，然后正常完成。"""
    transport = FakeTransport({0: {"activities": [_activity(1)], "has_more": False}},
                              reject_first_call=True)
    adapter = _r4_adapter(transport)
    gate_calls: list[str] = []
    original = adapter._assert_tool_allowed

    def counting(name, allowed):
        gate_calls.append(name)
        return original(name, allowed)

    adapter._assert_tool_allowed = counting  # type: ignore[method-assign]
    outcome = adapter.fetch_activities(since=WEEK_SINCE, until=WEEK_UNTIL)

    assert [item["id"] for item in outcome.records] == [1]
    assert len(transport.tool_call_args) == 2      # 首发 + 重试
    assert transport.init_count == 2               # 会话恢复确实重新 initialize
    # 循环前 1 次 + Adapter 首发前 1 次 + 客户端 guard 4 次
    # （首次握手前/后、恢复前、恢复握手后）。
    assert len(gate_calls) == 6
    assert gate_calls == ["get_activities_by_date"] * 6


def test_session_recovery_retry_is_blocked_when_gate_invalidated():
    """会话恢复后若门禁状态失效，重试必须被拒（底层客户端不得绕过 Adapter）。"""
    holder: dict[str, GarminMCPAdapter] = {}

    def invalidate_on_first_call(index: int, args: dict) -> None:
        if index == 1:
            holder["adapter"]._tool_verification = {
                "mode": "live", "ok": True,
                "tools": {"get_activities_by_date": {
                    "read_only": True, "destructive": False,
                    "fingerprint": "x", "fingerprint_ok": False}},
            }

    transport = FakeTransport({0: {"activities": [_activity(1)], "has_more": False}},
                              reject_first_call=True, on_tools_call=invalidate_on_first_call)
    adapter = _r4_adapter(transport, enforce_pinned_fingerprints=True)
    holder["adapter"] = adapter

    with pytest.raises(AdapterError) as exc:
        adapter.fetch_activities(since=WEEK_SINCE, until=WEEK_UNTIL)
    assert exc.value.code == TOOL_FINGERPRINT_MISMATCH
    assert len(transport.tool_call_args) == 1  # 重试请求从未发出


def test_authorized_tool_still_executes_normally():
    """已授权工具在门禁通过后照常执行（防止门禁误杀）。"""
    transport = FakeTransport({0: {"activities": [_activity(1), _activity(2)],
                                   "has_more": False}})
    outcome = _r4_adapter(transport).fetch_activities(since=WEEK_SINCE, until=WEEK_UNTIL)
    assert [item["id"] for item in outcome.records] == [1, 2]
    assert outcome.verification == "baseline"


# ============================================================ E. tzdata 依赖
def test_tzdata_is_direct_runtime_dependency():
    """Windows 上 zoneinfo 依赖 tzdata：必须是直接依赖，不能只靠 pandas 间接带入。"""
    requirements = (BACKEND_DIR / "requirements.txt").read_text(encoding="utf-8")
    lines = [line.split("#", 1)[0].strip().lower() for line in requirements.splitlines()]
    assert any(line.startswith("tzdata") for line in lines), "requirements.txt 未声明 tzdata"


def test_zoneinfo_database_available_in_test_env():
    """当前运行环境必须能解析 IANA 时区（含 DST 切换）。"""
    from zoneinfo import ZoneInfo

    berlin = ZoneInfo("Europe/Berlin")
    assert datetime(2026, 1, 15, 12, tzinfo=berlin).utcoffset() == timedelta(hours=1)
    assert datetime(2026, 7, 15, 12, tzinfo=berlin).utcoffset() == timedelta(hours=2)
    assert datetime(2026, 11, 18, 12, tzinfo=ZoneInfo("Asia/Shanghai")).utcoffset() \
        == timedelta(hours=8)


# ================================================= F. 既有成果回归（十条/分页）
def test_ten_activity_cap_and_next_page_still_enforced():
    """R4-C1 既有成果回归：10 条硬上限 + 服务端 next_page 必须仍然有效。"""
    cap_transport = FakeTransport({0: {"activities": [_activity(i) for i in range(1, 11)],
                                       "has_more": True, "next_page": 1}})
    cap_outcome = _r4_adapter(cap_transport).fetch_activities(
        since=WEEK_SINCE, until=WEEK_UNTIL)
    assert len(cap_outcome.records) == 10
    assert cap_outcome.truncated is True
    assert [args["page"] for args in cap_transport.tool_call_args] == [0]

    shrink_transport = FakeTransport({
        0: {"activities": [_activity(i) for i in range(1, 7)], "has_more": True, "next_page": 1},
        1: {"activities": [_activity(i) for i in range(7, 11)], "has_more": True, "next_page": 2},
    })
    shrink_outcome = _r4_adapter(shrink_transport).fetch_activities(
        since=WEEK_SINCE, until=WEEK_UNTIL)
    assert len(shrink_outcome.records) == 10
    assert [(args["page"], args["page_size"]) for args in shrink_transport.tool_call_args] \
        == [(0, 10), (1, 4)]
