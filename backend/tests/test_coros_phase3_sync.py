"""Phase 3：幂等入库、任务生命周期、心跳与并发（全部 fake，无真实请求）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

import app.api.v1.sources as sources_api
from app.adapters import coros_contract as contract, coros_gate as gate
from app.adapters import coros_mcp_client as client
from app.adapters.base import AdapterError, PageResult
from app.adapters.coros import CorosMCPAdapter
from app.adapters.coros_contract import FieldMap, ShapeSpec, UnitPolicy
from app.core.errors import ConflictError
from app.models.activity import Activity, ActivitySource
from app.models.source import SyncJob
from app.models.user import UserProfile
from app.repository import sync as sync_repo
from app.services import sync as sync_module
from app.services.normalization import NormalizedRecord
from app.services.sync import SyncRequest, SyncService
from tests.coros_fakes import install_http, pin_sport_records
from tests.coros_schema_fixtures import load_private_descriptor, synthetic_descriptor

TOKEN = "SECRET-TOKEN"


def _rec(key: str = "abc:100", *, distance: float = 5000.0, duration: int = 1800,
         activity_type: str = "running", started: datetime | None = None) -> NormalizedRecord:
    return NormalizedRecord(
        source_type="coros_mcp",
        source_record_id=key,
        activity_type=activity_type,
        started_at=started or datetime(2026, 11, 1, 8, 0),
        tz_offset_min=480,
        duration_s=duration,
        distance_m=distance,
        avg_hr=150,
        raw_extras={"coros_sport_type": 100},
    )


class FakeAdapter:
    """最小适配器：直接给出标准化结果，用来验证持久化与状态机。"""

    source_type = "coros_mcp"

    def __init__(self, records: list[NormalizedRecord], *, rejected: list[dict] | None = None,
                 truncated: bool = False, error: Exception | None = None) -> None:
        self.records = records
        self.rejected = rejected or []
        self.truncated = truncated
        self.error = error
        self.fetch_calls: list[tuple] = []

    def fetch_page(self, cfg, cursor, since, until):  # noqa: ANN001
        self.fetch_calls.append((since, until))
        if self.error is not None:
            raise self.error
        # fetched 口径 = 抓到的原始条数（标准化通过 + 被拒绝），用于"无静默丢弃"核对
        raw = [{"raw": r.source_record_id} for r in self.records]
        raw += [{"raw": f"rejected-{i}"} for i in range(len(self.rejected))]
        return PageResult(records=raw, next_cursor=None, has_more=False,
                          server_meta={"truncated": self.truncated})

    def normalize_records(self, records):  # noqa: ANN001
        class _Outcome:
            pass

        outcome = _Outcome()
        outcome.records = list(self.records)
        outcome.rejected = list(self.rejected)
        return outcome


@pytest.fixture()
def data_source(db, seeded_user):
    return sync_repo.create_data_source(
        seeded_user.id, db, source_type="coros_mcp", name="COROS", is_enabled=1, status="connected")


def _run(db, user_id, data_source, adapter, **window) -> object:
    return SyncService().run_sync(
        user_id, db, SyncRequest(data_source_id=data_source.id, trigger_type="manual", **window), adapter=adapter)


def _activities(db) -> list[Activity]:
    db.expire_all()
    return db.execute(select(Activity)).scalars().all()


def _sources(db) -> list[ActivitySource]:
    db.expire_all()
    return db.execute(select(ActivitySource)).scalars().all()


# --------------------------------------------------------------------- 基本幂等
def test_first_sync_creates_activity_and_source(db, seeded_user, data_source):
    outcome = _run(db, seeded_user.id, data_source, FakeAdapter([_rec()]))

    assert outcome.status == "succeeded"
    assert (outcome.fetched, outcome.created, outcome.updated) == (1, 1, 0)
    activities, sources = _activities(db), _sources(db)
    assert len(activities) == 1 and len(sources) == 1
    assert sources[0].source_record_id == "abc:100"
    assert sources[0].payload_hash and len(sources[0].payload_hash) == 64
    assert sources[0].raw_payload is None  # MVP：不持久化原始载荷
    assert activities[0].distance_m == 5000 and activities[0].duration_s == 1800
    assert activities[0].avg_pace_s_per_km == 360.0  # 1800s / 5km 派生


def test_repeat_sync_is_idempotent(db, seeded_user, data_source):
    _run(db, seeded_user.id, data_source, FakeAdapter([_rec()]))
    outcome = _run(db, seeded_user.id, data_source, FakeAdapter([_rec()]))

    assert outcome.status == "succeeded"
    assert (outcome.created, outcome.updated, outcome.skipped_duplicate) == (0, 0, 1)
    assert len(_activities(db)) == 1 and len(_sources(db)) == 1


def test_source_change_updates_activity(db, seeded_user, data_source):
    _run(db, seeded_user.id, data_source, FakeAdapter([_rec()]))
    outcome = _run(db, seeded_user.id, data_source, FakeAdapter([_rec(distance=7200.0)]))

    assert (outcome.created, outcome.updated) == (0, 1)
    assert len(_activities(db)) == 1
    assert _activities(db)[0].distance_m == 7200.0


def test_user_edited_field_is_protected(db, seeded_user, data_source):
    _run(db, seeded_user.id, data_source, FakeAdapter([_rec()]))
    activity = _activities(db)[0]
    activity.is_manual_edited = 1
    activity.manual_override_fields = ["distance_m"]
    activity.distance_m = 9999.0
    db.commit()

    outcome = _run(db, seeded_user.id, data_source,
                   FakeAdapter([_rec(distance=7200.0, duration=2000)]))
    assert outcome.updated == 1
    refreshed = _activities(db)[0]
    assert refreshed.distance_m == 9999.0     # 用户覆盖保持不变
    assert refreshed.duration_s == 2000       # 未覆盖字段仍跟随来源


# --------------------------------------------------------------------- 失败隔离
def test_single_record_failure_is_isolated(db, seeded_user, data_source, monkeypatch):
    original = sync_module.upsert_normalized

    def flaky(db_, **kwargs):  # noqa: ANN001
        if kwargs["record"].source_record_id == "bad:100":
            raise RuntimeError("boom")
        return original(db_, **kwargs)

    monkeypatch.setattr(sync_module, "upsert_normalized", flaky)
    outcome = _run(db, seeded_user.id, data_source,
                   FakeAdapter([_rec("ok1:100"), _rec("bad:100"), _rec("ok2:100")]))

    assert outcome.status == "partial"
    assert (outcome.created, outcome.failed_records) == (2, 1)
    assert len(_activities(db)) == 2
    events = sync_repo.list_sync_events(seeded_user.id, db, outcome.job_id)
    assert any(e.code == "PERSIST_FAILED" for e in events)


def test_unknown_sport_mixed_with_valid_record(db, seeded_user, data_source):
    outcome = _run(db, seeded_user.id, data_source,
                   FakeAdapter([_rec("good:100")],
                               rejected=[{"index": 1, "reason": "SPORT_CODE_UNKNOWN",
                                          "field": "sport_type"}]))

    assert outcome.status == "partial"
    assert (outcome.created, outcome.skipped_invalid) == (1, 1)
    assert len(_activities(db)) == 1


def test_all_records_rejected_is_failed(db, seeded_user, data_source):
    outcome = _run(db, seeded_user.id, data_source,
                   FakeAdapter([], rejected=[{"index": 0, "reason": "SPORT_CODE_UNKNOWN"},
                                             {"index": 1, "reason": "FIELD_MISSING"}]))

    assert outcome.status == "failed" and outcome.error_code == "NO_RECORDS_PERSISTED"
    assert outcome.skipped_invalid == 2 and _activities(db) == []


def test_fetch_error_marks_failed_without_rows(db, seeded_user, data_source):
    error = AdapterError("COROS 需要重新授权（HTTP 401）", code="AUTH_EXPIRED")
    outcome = _run(db, seeded_user.id, data_source, FakeAdapter([], error=error))

    assert outcome.status == "failed" and outcome.error_code == "AUTH_EXPIRED"
    assert _activities(db) == []
    job = sync_repo.get_sync_job(seeded_user.id, db, outcome.job_id)
    assert job.status == "failed" and job.finished_at is not None


# --------------------------------------------------------------------- 生命周期
def test_job_lifecycle_and_events(db, seeded_user, data_source):
    outcome = _run(db, seeded_user.id, data_source, FakeAdapter([_rec()]))
    job = sync_repo.get_sync_job(seeded_user.id, db, outcome.job_id)

    assert job.status == "succeeded"
    assert job.started_at and job.finished_at and job.duration_ms is not None
    assert (job.fetched, job.created_count, job.pages) == (1, 1, 1)
    event_types = [e.event_type for e in sync_repo.list_sync_events(seeded_user.id, db, job.id)]
    for expected in ("connect", "page", "normalize", "insert"):
        assert expected in event_types


def test_heartbeat_is_recorded_in_checkpoint(db, seeded_user, data_source):
    outcome = _run(db, seeded_user.id, data_source, FakeAdapter([_rec()]))
    job = sync_repo.get_sync_job(seeded_user.id, db, outcome.job_id)
    checkpoint = job.checkpoint or {}
    assert checkpoint.get("phase") == "persist"
    heartbeat = datetime.fromisoformat(checkpoint["heartbeat_at"])
    assert (datetime.now(UTC).replace(tzinfo=None) - heartbeat).total_seconds() < 60


def test_stale_running_job_is_reaped_then_sync_proceeds(db, seeded_user, data_source):
    stale = sync_repo.create_sync_job(seeded_user.id, db, data_source_id=data_source.id,
                                      trigger_type="manual")
    stale.status = "running"
    stale.started_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=2)
    stale.checkpoint = {"heartbeat_at": (datetime.now(UTC).replace(tzinfo=None)
                                         - timedelta(hours=2)).isoformat(timespec="seconds")}
    db.commit()

    outcome = _run(db, seeded_user.id, data_source, FakeAdapter([_rec()]))
    assert outcome.status == "succeeded"

    db.refresh(stale)
    assert stale.status == "failed" and stale.error_code == "JOB_STALE"
    events = sync_repo.list_sync_events(seeded_user.id, db, stale.id)
    assert any(e.code == "JOB_STALE" for e in events)


def test_fresh_running_job_still_blocks(db, seeded_user, data_source):
    running = sync_repo.create_sync_job(seeded_user.id, db, data_source_id=data_source.id,
                                        trigger_type="manual")
    running.status = "running"
    running.started_at = datetime.now(UTC).replace(tzinfo=None)
    running.checkpoint = {"heartbeat_at": datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")}
    db.commit()

    with pytest.raises(ConflictError):
        _run(db, seeded_user.id, data_source, FakeAdapter([_rec()]))


# --------------------------------------------------------------------- 锁与截断
def test_only_sqlite_lock_errors_map_to_conflict(db):
    lock_error = OperationalError("SELECT 1", {}, Exception("(sqlite3.OperationalError) database is locked"))
    other = OperationalError("SELECT 1", {}, Exception("disk I/O error"))
    service = SyncService()
    dialect = db.get_bind().dialect.name

    if dialect == "sqlite":
        with pytest.raises(ConflictError) as excinfo:
            service._raise_if_locked(db, lock_error)
        assert excinfo.value.detail["reason"] == "db_locked"
    else:
        # 非 SQLite 方言（隔离 MySQL 回归）不得把写锁竞争映射成 409：
        # 原 OperationalError 必须原样向上抛出，交由调用方按数据库自身语义处理。
        with pytest.raises(OperationalError):
            service._raise_if_locked(db, lock_error)

    with pytest.raises(OperationalError):
        service._raise_if_locked(db, other)


def test_truncated_result_is_reported_as_partial(db, seeded_user, data_source):
    outcome = _run(db, seeded_user.id, data_source,
                   FakeAdapter([_rec("a:100"), _rec("b:100")], truncated=True))

    assert outcome.status == "partial" and outcome.truncated is True
    events = sync_repo.list_sync_events(seeded_user.id, db, outcome.job_id)
    assert any(e.code == "RESULT_TRUNCATED" for e in events)


def test_no_silent_drop_accounting(db, seeded_user, data_source, monkeypatch):
    original = sync_module.upsert_normalized

    def flaky(db_, **kwargs):  # noqa: ANN001
        if kwargs["record"].source_record_id == "boom:100":
            raise RuntimeError("boom")
        return original(db_, **kwargs)

    monkeypatch.setattr(sync_module, "upsert_normalized", flaky)
    records = [_rec("a:100"), _rec("b:100"), _rec("c:100"), _rec("boom:100"), _rec("a:100")]
    adapter = FakeAdapter(records, rejected=[{"index": 4, "reason": "SPORT_CODE_UNKNOWN"}])
    outcome = _run(db, seeded_user.id, data_source, adapter)

    accounted = (outcome.created + outcome.updated + outcome.skipped_duplicate
                 + outcome.skipped_invalid + outcome.failed_records)
    assert outcome.fetched == 6  # 5 条进入标准化 + 1 条被拒绝
    assert accounted == 6, (outcome, accounted)
    assert outcome.status == "partial"


# --------------------------------------------------------------------- 真实适配器
def _fake_control(payload):
    if payload.get("method") == "tools/list":
        return 200, {"result": {"tools": [{
            "name": "querySportRecords", "inputSchema": {"type": "object"},
            "annotations": {"readOnlyHint": True, "destructiveHint": False},
        }]}}, client.HttpMeta(status=200)
    if payload.get("method") == "initialize":
        return 200, {"result": {}}, client.HttpMeta(status=200)
    if payload.get("method") == "notifications/initialized":
        return 202, {}, client.HttpMeta(status=202)
    return None


def test_unverified_contract_still_blocks_pipeline(db, seeded_user, data_source, monkeypatch):
    monkeypatch.setattr(client, "_wire_post", lambda *_args, **_kwargs: pytest.fail("HTTP reached"))
    adapter = CorosMCPAdapter(token_provider=lambda: TOKEN)
    outcome = _run(db, seeded_user.id, data_source, adapter)

    assert outcome.status == "failed" and outcome.error_code == "GATE_SHAPE_UNVERIFIED"
    assert _activities(db) == []


FAKE_SHAPE = ShapeSpec("querySportRecords", ("data",), "VERIFIED", "fake fixture (NOT a verification)")
FAKE_FIELD_MAP = FieldMap(sport_type="sportType", label_id="labelId", started_at="startTimestamp",
                          duration="workoutTime", distance="distance", avg_hr="avgHeartRate",
                          status="VERIFIED", evidence="fake fixture (NOT a verification)")
FAKE_POLICY = UnitPolicy("km", "s", "s", 480, avg_hr_trusted=True, status="VERIFIED",
                         evidence="fake fixture (NOT a verification)")


def _adapter_with_fake_contract(monkeypatch, *, records=None, captured=None,
                                activity_tools=None, activity_reply=None) -> CorosMCPAdapter:
    sample = [
        {"labelId": "r1", "sportType": 100, "startTimestamp": 1_760_000_000,
         "workoutTime": 1800, "distance": 5.0, "avgHeartRate": 150},
        {"labelId": "r2", "sportType": 101, "startTimestamp": 1_760_100_000,
         "workoutTime": 1200, "distance": 3.0, "avgHeartRate": 140},
    ]
    payload = {"data": sample if records is None else records}

    def fake_http(pl, token, session_id):  # noqa: ANN001
        if control := _fake_control(pl):
            if pl["method"] == "tools/list" and activity_tools:
                control[1]["result"]["tools"].extend(activity_tools.values())
            return control
        assert pl["method"] == "tools/call"
        if pl["params"]["name"] != "querySportRecords":
            return activity_reply(pl["params"])
        if captured is not None:
            captured.append(pl["params"]["arguments"])
        return 200, {"result": {"isError": False, "content": [
            {"type": "text", "text": json.dumps(payload)}]}}, client.HttpMeta(status=200)

    install_http(monkeypatch, fake_http)
    inventory = _fake_control({"method": "tools/list"})[1]["result"]["tools"]
    pin_sport_records(monkeypatch, inventory[0], FAKE_SHAPE)
    return CorosMCPAdapter(token_provider=lambda: TOKEN,
                           shapes={"querySportRecords": FAKE_SHAPE},
                           field_map=FAKE_FIELD_MAP, policy=FAKE_POLICY)


@pytest.fixture()
def activity_tools(monkeypatch):
    synthetic_pins = {
        contract.DETAIL_TOOL: "39f3fb2e074644a081b1052ea0c20bfbb8dc43efec4e497ce7dcc836e8ce1087",
        contract.LAP_TOOL: "ec83232239ee933354e2bf4a502629514cb1363fe9a9aa0a7b6647932cd9a71c",
    }
    tools = {}
    for name, synthetic_pin in synthetic_pins.items():
        tool = load_private_descriptor(name)
        if tool is None:
            tool = synthetic_descriptor(name)
            assert gate.schema_hash(gate.sanitize_tool(tool)) == synthetic_pin
            monkeypatch.setitem(contract.ACTIVITY_TOOL_SCHEMA_HASHES, name, synthetic_pin)
        else:
            assert gate.schema_hash(gate.sanitize_tool(tool)) == contract.ACTIVITY_TOOL_SCHEMA_HASHES[name]
        tools[name] = tool
    assert set(tools) == {contract.DETAIL_TOOL, contract.LAP_TOOL}
    for name, group, path, fields in [
        (contract.DETAIL_TOOL, "hr", "sampleRows", {"t_offset_s": "elapsed", "value": "pulse"}),
        (contract.LAP_TOOL, "laps", "splitRows",
         {"distance_m": "metres", "duration_s": "elapsed", "avg_hr": "pulse"}),
    ]:
        spec = contract.ActivityRows(ShapeSpec(name, (path,), "VERIFIED", "synthetic only"), fields)
        monkeypatch.setitem(contract.ACTIVITY_TOOL_SPECS, name,
                            contract.ActivityToolSpec(gate.full_tool_sha256(tools[name]), {group: spec}))
    return tools


def test_coros_enrichment_sync_reads_and_preserves_substructures(client, db, seeded_user, data_source,
                                                         monkeypatch, activity_tools):
    from app.adapters.coros_mcp_client import HttpMeta

    start = datetime(2026, 11, 1, 8, tzinfo=UTC)
    row = {"labelId": "label:42", "sportType": 100, "startTimestamp": int(start.timestamp()),
           "workoutTime": 1800, "distance": 5.0}
    outside = {**row, "labelId": "outside", "startTimestamp": int(start.timestamp()) - 1}
    replies = {
        contract.DETAIL_TOOL: {"sampleRows": [{"elapsed": 30, "pulse": 152}]},
        contract.LAP_TOOL: {"splitRows": [{"metres": 1000, "elapsed": 300, "pulse": 150}]},
    }
    calls = []

    def activity_reply(params):
        calls.append((params["name"], params["arguments"]))
        result = replies[params["name"]]
        return 200, {"result": {"content": [{"type": "text", "text": json.dumps(result)}]}}, HttpMeta(status=200)

    adapter = _adapter_with_fake_contract(monkeypatch, records=[row, row, outside],
                                          activity_tools=activity_tools, activity_reply=activity_reply)
    window = {"since": start, "until": start + timedelta(hours=1)}
    result = _run(db, seeded_user.id, data_source, adapter, **window)
    assert (result.status, result.created, result.skipped_duplicate, result.skipped_invalid) == ("partial", 1, 1, 1)
    assert calls == [(name, {"labelId": "label:42", "sportType": 100}) for name in replies]
    activity_id = _activities(db)[0].id
    db.rollback()
    url = f"/api/v1/activities/{activity_id}"
    laps_before = client.get(f"{url}/laps").json()["items"]
    streams_before = client.get(f"{url}/streams", params={"type": "hr"}).json()["points"]
    assert [(lap["lap_index"], lap["distance_m"], lap["duration_s"], lap["avg_hr"]) for lap in laps_before] == [
        (1, 1000, 300, 150),
    ]
    assert streams_before == [{"t": 30, "v": 152.0, "lat": None, "lon": None}]

    # A malformed response leaves previous children intact and reports a partial sync.
    replies[contract.LAP_TOOL] = {"splitRows": [{}]}
    replies[contract.DETAIL_TOOL] = {"sampleRows": [{"elapsed": 30, "pulse": None}]}
    adapter = _adapter_with_fake_contract(monkeypatch, records=[row], activity_tools=activity_tools,
                                          activity_reply=activity_reply)
    repeated = _run(db, seeded_user.id, data_source, adapter, **window)
    assert (repeated.status, repeated.error_code, repeated.skipped_duplicate, repeated.failed_records) == (
        "partial", "ACTIVITY_ENRICHMENT_PARTIAL", 1, 0,
    )
    assert any(event["code"] == "COROS_ENRICHMENT_INVALID" for event in repeated.events)
    assert client.get(f"{url}/laps").json()["items"] == laps_before
    assert client.get(f"{url}/streams", params={"type": "hr"}).json()["points"] == streams_before

    replies[contract.LAP_TOOL] = {"splitRows": []}
    replies[contract.DETAIL_TOOL] = {"sampleRows": [{"elapsed": 30, "pulse": 152}]}
    cleared = _run(db, seeded_user.id, data_source, adapter, **window)
    assert cleared.status == "succeeded"
    assert client.get(f"{url}/laps").json()["items"] == []


def test_activity_tool_without_verified_response_stops_before_http(monkeypatch):
    monkeypatch.setattr(client, "_wire_post", lambda *_a, **_kw: pytest.fail("HTTP reached"))
    with pytest.raises(AdapterError) as error:
        list(client.call_activity_tool("synthetic", contract.LAP_TOOL, [("label", 100)]))
    assert error.value.code == "GATE_SHAPE_UNVERIFIED"


def test_activity_enrichment_chunks_large_sync_instead_of_giving_up(monkeypatch, activity_tools):
    """超过单次上限要分批补充，不是整批放弃。

    旧行为是 ``len(records) > MAX`` 时直接返回 ``COROS_ENRICHMENT_WINDOW_TOO_LARGE``
    且一次 HTTP 都不发，实测导致任何正常区间同步（34 条）都拿不到详情。
    新行为按上限切批：请求数仍然有界（ceil(n/上限)），不是无界放大。
    """
    adapter = CorosMCPAdapter(token_provider=lambda: TOKEN)
    total = contract.MAX_ENRICHMENT_ACTIVITIES + 1
    records = [_rec(key=f"activity-{i}:100") for i in range(total)]

    batches: list[int] = []

    def fake_batch(chunk, tools):
        batches.append(len(chunk))
        return {}

    monkeypatch.setattr(adapter, "_enrich_batch", fake_batch)
    assert adapter.enrich_activities(records) == {}
    assert batches == [contract.MAX_ENRICHMENT_ACTIVITIES, 1]
    assert sum(batches) == total


def test_activity_enrichment_stops_chunking_when_authorization_lapses(monkeypatch, activity_tools):
    """授权失效时必须停止后续批次，不能把剩下的批全部打一遍。"""
    adapter = CorosMCPAdapter(token_provider=lambda: TOKEN)
    records = [_rec(key=f"activity-{i}:100")
               for i in range(contract.MAX_ENRICHMENT_ACTIVITIES * 3)]

    batches: list[int] = []

    def fake_batch(chunk, tools):
        batches.append(len(chunk))
        return {"AUTH_EXPIRED": 1}

    monkeypatch.setattr(adapter, "_enrich_batch", fake_batch)
    assert adapter.enrich_activities(records) == {"AUTH_EXPIRED": 1}
    assert batches == [contract.MAX_ENRICHMENT_ACTIVITIES]


def test_activity_tool_drift_stops_before_business_call(monkeypatch, activity_tools):
    tool = activity_tools[contract.DETAIL_TOOL]
    tool["inputSchema"]["minProperties"] = 3

    def wire(payload, token, session_id):
        assert payload["method"] != "tools/call"
        status, body, meta = _fake_control(payload)
        if payload["method"] == "tools/list":
            body["result"]["tools"].append(tool)
        return status, body, meta

    install_http(monkeypatch, wire)
    with pytest.raises(AdapterError) as error:
        list(client.call_activity_tool("synthetic", contract.DETAIL_TOOL, [("label", 100)]))
    assert error.value.code == "COROS_TOOL_GATE_REJECTED"


def test_real_adapter_end_to_end_with_injected_fake_contract(db, seeded_user, data_source, monkeypatch):
    window = {"since": datetime.fromtimestamp(1_760_000_000, UTC),
              "until": datetime.fromtimestamp(1_760_100_000, UTC)}
    adapter = _adapter_with_fake_contract(monkeypatch)
    outcome = _run(db, seeded_user.id, data_source, adapter, **window)

    assert outcome.status == "succeeded"
    assert (outcome.fetched, outcome.created) == (2, 2)
    activities = _activities(db)
    assert {a.activity_type for a in activities} == {"running", "treadmill_running"}
    assert all(a.raw_extras == {"coros_sport_type": 100} or
               a.raw_extras == {"coros_sport_type": 101} for a in activities)

    again = _run(db, seeded_user.id, data_source, _adapter_with_fake_contract(monkeypatch), **window)
    assert (again.created, again.skipped_duplicate) == (0, 2)
    assert len(_activities(db)) == 2


@pytest.mark.parametrize(("zone", "local_start", "query_day"), [
    ("Asia/Shanghai", "2026-11-24T00:00:00+08:00", "20261124"),
    ("America/Los_Angeles", "2026-07-04T23:00:00-07:00", "20260704"),
])
def test_coros_sync_api_uses_local_query_day_and_exact_window(client, db, seeded_user, data_source,
                                                        monkeypatch, zone, local_start, query_day):
    db.merge(UserProfile(user_id=seeded_user.id, timezone=zone))
    db.commit()
    start = datetime.fromisoformat(local_start)
    end = start + timedelta(minutes=30)
    entries = [
        {"labelId": label, "sportType": 100, "startTimestamp": int(when.timestamp()),
         "workoutTime": 1800, "distance": 5.0, "avgHeartRate": 150}
        for label, when in (("before", start - timedelta(seconds=1)), ("start", start),
                            ("end", end), ("after", end + timedelta(seconds=1)))
    ]
    seen = []
    adapter = _adapter_with_fake_contract(monkeypatch, records=entries, captured=seen)
    monkeypatch.setattr(sources_api, "build_adapter", lambda source: adapter)
    url = f"/api/v1/sources/{data_source.id}"
    window = {"since": start.isoformat(), "until": end.isoformat()}

    response = client.post(f"{url}/sync", json=window)
    assert response.status_code == 202, response.text
    job = response.json()
    assert (job["status"], job["fetched"], job["created"], job["skipped_invalid"]) == ("partial", 4, 2, 2)
    assert seen == [{"startDate": query_day, "endDate": query_day, "limit": 200}]
    assert {row.source_record_id for row in _sources(db)} == {"start:100", "end:100"}
    activity = next(row for row in _activities(db) if row.started_at == start.astimezone(UTC).replace(tzinfo=None))
    detail = client.get(f"/api/v1/activities/{activity.id}")
    assert detail.status_code == 200
    assert detail.json()["sources"] == ["coros_mcp"]
    assert detail.json()["distance_m"] == 5000
    logs = client.get(f"{url}/logs", params={"job_id": job["id"]})
    assert logs.status_code == 200
    assert [item["code"] for item in logs.json()["items"]].count("ACTIVITY_OUT_OF_WINDOW") == 2

    repeated = client.post(f"{url}/sync", json=window)
    assert repeated.status_code == 202
    repeated_job = repeated.json()
    assert (repeated_job["created"], repeated_job["skipped_duplicate"], repeated_job["skipped_invalid"]) == (0, 2, 2)
    assert len(_activities(db)) == 2


def test_job_records_requested_window(db, seeded_user, data_source):
    adapter = FakeAdapter([_rec()])
    outcome = _run(db, seeded_user.id, data_source, adapter)
    job = sync_repo.get_sync_job(seeded_user.id, db, outcome.job_id)
    assert job.requested_since and job.requested_until
    assert (job.requested_until - job.requested_since) >= timedelta(days=29)
    since, until = adapter.fetch_calls[0]
    assert since <= until


def test_coros_enrichment_persists_two_groups_after_summary_only_sync(
    client, db, seeded_user, data_source, monkeypatch, activity_tools,
):
    from app.adapters.coros_mcp_client import HttpMeta
    from app.core.context import UserContext
    from app.tools.builtin import _activity_detail

    start = datetime(2026, 11, 1, 8, tzinfo=UTC)
    row = {"labelId": "synthetic-run", "sportType": 100, "startTimestamp": int(start.timestamp()),
           "workoutTime": 867, "distance": 4.0}
    window = {"since": start, "until": start + timedelta(hours=1)}
    lap_fields = {"distance_m": "metres", "duration_s": "elapsed", "avg_hr": "pulse"}
    detail = contract.ACTIVITY_TOOL_SPECS[contract.DETAIL_TOOL]
    for tool, group, path, stream_rows in (
        (contract.DETAIL_TOOL, "400m", "trackSplits", detail.rows),
        (contract.LAP_TOOL, "1000m", "distanceSplits", {}),
    ):
        shape = ShapeSpec(tool, (path,), "VERIFIED", "synthetic only")
        laps = {group: contract.ActivityRows(shape, lap_fields)}
        monkeypatch.setitem(contract.ACTIVITY_TOOL_SPECS, tool, contract.ActivityToolSpec(
            gate.full_tool_sha256(activity_tools[tool]), stream_rows, lap_groups=laps,
        ))

    replies = {
        contract.DETAIL_TOOL: {
            "sampleRows": [{"elapsed": 30, "pulse": 152}],
            "trackSplits": [{"metres": 400, "elapsed": seconds} for seconds in [86] * 3 + [87] * 7],
        },
        contract.LAP_TOOL: {
            "distanceSplits": [{"metres": 1000, "elapsed": seconds} for seconds in [216] + [217] * 3],
        },
    }
    calls = []
    lap_status = 503

    def activity_reply(params):
        tool = params["name"]
        calls.append((tool, params["arguments"]))
        result = replies[tool]
        status = lap_status if tool == contract.LAP_TOOL else 200
        body = {"result": {"content": [{"type": "text", "text": json.dumps(result)}]}}
        return status, body, HttpMeta(status=status)

    adapter = _adapter_with_fake_contract(monkeypatch, records=[row, row],
                                          activity_tools=activity_tools, activity_reply=activity_reply)

    def run():
        return _run(db, seeded_user.id, data_source, adapter, **window)

    first = run()
    assert (first.status, first.created, first.skipped_duplicate) == ("partial", 1, 1)
    activity_id = _activities(db)[0].id
    source_hash = _sources(db)[0].payload_hash
    url = f"/api/v1/activities/{activity_id}"
    assert client.get(url).json()["avg_hr"] is None
    assert not client.get(f"{url}/laps").json()["items"]
    assert calls == [(tool, {"labelId": "synthetic-run", "sportType": 100}) for tool in replies]

    lap_status = 200
    second = run()
    assert (second.status, second.created, second.updated) == ("succeeded", 0, 0)
    source = _sources(db)[0]
    assert source.payload_hash == source_hash
    assert source.raw_payload["summary"] == row
    assert source.raw_payload["detail"] == replies[contract.DETAIL_TOOL]
    assert source.raw_payload["lapResponse"] == replies[contract.LAP_TOOL]
    assert source.raw_payload["lapGroups"]["400m"] == replies[contract.DETAIL_TOOL]["trackSplits"]
    assert source.raw_payload["_runnerdata"]["normalized_payload_hash"] == source_hash
    lap_api = client.get(f"{url}/laps").json()
    assert lap_api["primary_group"] == "1000m"
    assert {name: group["lap_count"] for name, group in lap_api["groups"].items()} == {"1000m": 4, "400m": 10}
    assert [lap["distance_m"] for lap in lap_api["items"]] == [1000] * 4
    assert sum(lap["duration_s"] for lap in lap_api["items"]) == 867
    assert all(lap["avg_hr"] is None for lap in lap_api["items"])
    agent = _activity_detail(UserContext(user_id=seeded_user.id), activity_id=activity_id)
    assert agent["distance_m"] == client.get(url).json()["distance_m"] == 4000
    assert agent["avg_hr"] is None
    assert [lap["distance_m"] for lap in agent["laps"]] == [1000] * 4

    lap_status = 401
    third = run()
    assert third.status == "partial"
    assert any(event["code"] == "AUTH_EXPIRED" for event in third.events)
    assert client.get(f"{url}/laps").json() == lap_api
    assert _sources(db)[0].raw_payload["lapResponse"] == replies[contract.LAP_TOOL]
    assert len(_activities(db)) == len(_sources(db)) == 1
