"""T10-B：SyncService 训练指标子任务、隔离事务与部分成功测试（Fake MCP）。"""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from sqlalchemy import func, select

from app.adapters.garmin import GarminMCPAdapter
from app.adapters.garmin_mcp_client import make_http
from app.core.errors import NotFoundError
from app.models.activity import Activity
from app.models.source import DataSource
from app.models.source import SyncJob
from app.repository import vendor_metrics as vendor_repo
from app.services.sync import SyncRequest, SyncService
from tests.test_garmin_adapter import FakeGarminTransport, _activity

TZ = 480
ENDPOINT = "http://127.0.0.1:8765/mcp"
START = "2026-10-27"
END = "2026-11-23"


class FakeT10Transport:
    """只实现 initialize / tools/call，用于 T10 趋势的 Fake 响应。"""

    def __init__(self, payload: dict | None = None, *, status: int = 200,
                 rpc_error: bool = False) -> None:
        self.payload = payload
        self.status = status
        self.rpc_error = rpc_error
        self.calls: list[tuple[str, dict | None]] = []

    def __call__(self, body: dict, token: str | None, session_id: str | None):
        self.calls.append((body.get("method"), body.get("params")))
        if body.get("method") == "initialize":
            return 200, json.dumps({
                "jsonrpc": "2.0", "id": 1,
                "result": {"protocolVersion": "2025-06-18", "capabilities": {},
                           "serverInfo": {"name": "Fake T10"}},
            }).encode(), {"Content-Type": "application/json", "Mcp-Session-Id": "t10-session"}
        if body.get("method") == "notifications/initialized":
            return 202, b"", {}
        if self.status != 200:
            return self.status, b"", {"Content-Type": "text/plain"}
        if self.rpc_error:
            return 200, json.dumps({"jsonrpc": "2.0", "id": 1,
                                    "error": {"code": -32000, "message": "fake"}}).encode(), {
                "Content-Type": "application/json"}
        return 200, json.dumps({
            "jsonrpc": "2.0", "id": 1,
            "result": {"content": [{"type": "text", "text": json.dumps(self.payload)}],
                       "isError": False},
        }).encode(), {"Content-Type": "application/json"}


def _trend_payload(*, extra: dict | None = None, date: str = "2026-11-23") -> dict:
    entry = {
        "date": date,
        "reporting_device_id": 123,
        "atl": 433,
        "ctl": 584,
        "acwr": 0.74,
        "acwr_status": "LOW",
        "acwr_percent": 29,
        "optimal_chronic_load_min": 467.2,
        "optimal_chronic_load_max": 876.0,
        "training_status": "MAINTAINING_6",
        "training_status_code": 4,
        "tsb": 151,
        "fitness_trend": 2,
        "vo2_max": 64.0,
    }
    if extra:
        entry.update(extra)
    return {"start_date": START, "end_date": END, "days_with_data": 1, "trend": [entry]}


def _source(db, *, name: str = "Garmin 主源") -> DataSource:
    source = DataSource(
        user_id=1, source_type="garmin_mcp", name=name, status="connected", is_enabled=1,
        config_json={"endpoint": ENDPOINT, "tz_offset_min": TZ},
    )
    db.add(source)
    db.commit()
    return source


def _adapter(activity: FakeGarminTransport, trend: FakeT10Transport) -> GarminMCPAdapter:
    return GarminMCPAdapter(
        endpoint=ENDPOINT,
        http=make_http(ENDPOINT, raw=activity),
        t10_http=make_http(ENDPOINT, raw=trend),
        tz_offset_min=TZ,
        t10_enabled=True,
    )


def _run(db, source, adapter, *, include_training: bool = True):
    outcome = SyncService().run_sync(
        1, db,
        SyncRequest(
            data_source_id=source.id, trigger_type="manual",
            since=datetime(2026, 10, 1), until=datetime(2026, 11, 23),
            include_training_metrics=include_training,
        ),
        adapter=adapter,
    )
    return outcome


def _job(db, outcome):
    db.expire_all()
    job = db.execute(select(SyncJob).where(SyncJob.id == outcome.job_id)).scalar_one()
    return job


def test_activity_success_and_training_success(db, seeded_user):
    source = _source(db)
    adapter = _adapter(FakeGarminTransport([[_activity(1)]]), FakeT10Transport(_trend_payload()))
    outcome = _run(db, source, adapter)
    job = _job(db, outcome)

    assert outcome.status == "succeeded"
    assert outcome.created == 1
    assert outcome.training_metrics["status"] == "succeeded"
    assert outcome.training_metrics["days_with_data"] == 1
    assert outcome.training_metrics["created"] > 0
    assert job.checkpoint["training_metrics"]["start_date"] == START
    assert db.execute(select(func.count()).select_from(Activity)).scalar_one() == 1
    assert db.execute(select(func.count()).select_from(vendor_repo.VendorMetric)).scalar_one() == outcome.training_metrics["created"]


def test_activity_success_training_failure_is_partial_and_activity_kept(db, seeded_user):
    source = _source(db)
    adapter = _adapter(FakeGarminTransport([[_activity(2)]]),
                       FakeT10Transport(status=500))
    outcome = _run(db, source, adapter)
    job = _job(db, outcome)

    assert outcome.status == "partial"
    assert outcome.error_code == "TRAINING_METRICS_PARTIAL"
    assert outcome.created == 1
    assert outcome.training_metrics["status"] == "failed"
    assert outcome.training_metrics["error_code"] == "HTTP_500"
    assert job.status == "partial"
    assert job.checkpoint["training_metrics"]["error_code"] == "HTTP_500"
    assert db.execute(select(func.count()).select_from(Activity)).scalar_one() == 1


def test_activity_failure_marks_training_skipped_and_does_not_run_it(db, seeded_user):
    source = _source(db)
    trend = FakeT10Transport(_trend_payload())
    adapter = _adapter(FakeGarminTransport([[_activity(3)]], init_status=500), trend)
    outcome = _run(db, source, adapter)
    job = _job(db, outcome)

    assert outcome.status == "failed"
    assert outcome.training_metrics["status"] == "skipped"
    assert outcome.training_metrics["reason"] == "activity_sync_failed"
    assert job.status == "failed"
    assert trend.calls == []


def test_training_skipped_when_disabled_or_not_applicable(db, seeded_user):
    source = _source(db)
    trend = FakeT10Transport(_trend_payload())
    adapter = _adapter(FakeGarminTransport([[_activity(4)]]), trend)
    outcome = _run(db, source, adapter, include_training=False)
    assert outcome.training_metrics["status"] == "skipped"
    assert outcome.training_metrics["reason"] == "disabled"
    assert trend.calls == []


def test_repeat_window_is_idempotent_duplicate(db, seeded_user):
    source = _source(db)
    trend = FakeT10Transport(_trend_payload())
    adapter = _adapter(FakeGarminTransport([[_activity(5)]]), trend)
    first = _run(db, source, adapter)
    second = _run(db, source, adapter)

    assert first.training_metrics["created"] > 0
    assert second.status == "succeeded"
    assert second.training_metrics["created"] == 0
    assert second.training_metrics["duplicate"] > 0
    assert db.execute(select(func.count()).select_from(vendor_repo.VendorMetric)).scalar_one() == first.training_metrics["created"]


def test_unknown_trend_field_fails_closed_but_activity_survives(db, seeded_user):
    source = _source(db)
    trend = FakeT10Transport(_trend_payload(extra={"unexpected_field": "x"}))
    adapter = _adapter(FakeGarminTransport([[_activity(6)]]), trend)
    outcome = _run(db, source, adapter)

    assert outcome.status == "partial"
    assert outcome.training_metrics["error_code"] == "T10_UNKNOWN_FIELD"
    assert db.execute(select(func.count()).select_from(Activity)).scalar_one() == 1
    assert db.execute(select(func.count()).select_from(vendor_repo.VendorMetric)).scalar_one() == 0


def test_empty_trend_is_success_without_zero_fill(db, seeded_user):
    source = _source(db)
    trend = FakeT10Transport({
        "start_date": START, "end_date": END, "days_with_data": 0, "trend": [],
    })
    adapter = _adapter(FakeGarminTransport([[_activity(9)]]), trend)
    outcome = _run(db, source, adapter)

    assert outcome.status == "succeeded"
    assert outcome.training_metrics["status"] == "succeeded"
    assert outcome.training_metrics["created"] == 0
    assert outcome.training_metrics["days_with_data"] == 0
    assert db.execute(select(func.count()).select_from(vendor_repo.VendorMetric)).scalar_one() == 0


def test_multiple_garmin_sources_rejects_training_without_losing_activity(db, seeded_user):
    source = _source(db)
    _source(db, name="Garmin 第二源")
    adapter = _adapter(FakeGarminTransport([[_activity(7)]]), FakeT10Transport(_trend_payload()))
    outcome = _run(db, source, adapter)

    assert outcome.status == "partial"
    assert outcome.training_metrics["status"] == "failed"
    assert outcome.training_metrics["error_code"] == "DATA_SOURCE_AMBIGUITY"
    assert db.execute(select(func.count()).select_from(Activity)).scalar_one() == 1


def test_sync_refuses_other_users_source(db, seeded_user, second_user):
    source = _source(db)
    adapter = _adapter(FakeGarminTransport([[_activity(8)]]), FakeT10Transport(_trend_payload()))
    with pytest.raises(NotFoundError):
        SyncService().run_sync(
            2, db,
            SyncRequest(
                data_source_id=source.id, trigger_type="manual",
                since=datetime(2026, 10, 1), until=datetime(2026, 11, 23),
            ),
            adapter=adapter,
        )
    assert db.execute(select(func.count()).select_from(Activity)).scalar_one() == 0
