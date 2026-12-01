"""增量同步集成测试：真实 SyncService + fake 适配器（无网络、无厂商）。

验证任务书 §7 的核心行为：
1. 首次同步仍是固定回看（30 天），并记录窗口与水位；
2. 第二次同步从「上次成功水位 − 24h」续跑，而不是再回溯 30 天；
3. 失败任务的 partial/failed 不推进水位；
4. 正常没有新增数据时仍为 succeeded（不报错）。
"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.adapters.base import PageResult
from app.repository import sync as sync_repo
from app.services.sync import SyncRequest, SyncService


class RecordingAdapter:
    """记录每次取数窗口的最小适配器。"""

    source_type = "manual"

    def __init__(self, records: list[dict] | None = None, *, fail: bool = False) -> None:
        self.records = records or []
        self.fail = fail
        self.windows: list[tuple[datetime | None, datetime | None]] = []

    def fetch_page(self, cfg, cursor, since, until) -> PageResult:  # noqa: ANN001 - 与 Protocol 对齐
        self.windows.append((since, until))
        if self.fail:
            from app.adapters.base import AdapterError

            raise AdapterError("上游不可用", code="UPSTREAM_DOWN", retryable=True)
        return PageResult(records=list(self.records), server_meta={"pages": 1})

    def normalize_records(self, records):  # noqa: ANN001 - 测试替身
        from dataclasses import dataclass, field

        from app.services.normalization import NormalizedRecord

        @dataclass
        class _Outcome:
            records: list = field(default_factory=list)
            rejected: list = field(default_factory=list)

        if not records:
            return _Outcome()
        return _Outcome(records=[NormalizedRecord(
            source_type="manual",
            source_record_id="act-1",
            activity_type="running",
            started_at=datetime(2026, 11, 28, 7, 0),
            tz_offset_min=480,
            duration_s=1800,
            distance_m=5000.0,
            avg_hr=150,
            raw_extras={},
        )], rejected=[])


def _source(db, user):
    return sync_repo.create_data_source(
        user.id, db, source_type="manual", name="增量测试源", is_enabled=1, status="configured",
    )


def test_first_sync_is_lookback_and_records_watermark(db, seeded_user):
    source = _source(db, seeded_user)
    adapter = RecordingAdapter()
    outcome = SyncService().run_sync(
        seeded_user.id, db, SyncRequest(data_source_id=source.id, trigger_type="manual"), adapter=adapter,
    )

    assert outcome.status == "succeeded"
    job = sync_repo.get_sync_job(seeded_user.id, db, outcome.job_id)
    window = (job.checkpoint or {})["window"]
    assert window["mode"] == "auto"
    assert window["reason"] == "lookback"
    assert window["first_sync"] is True
    assert (job.checkpoint or {})["watermark"] == window["until"]
    assert (job.checkpoint or {})["stages"]["activities"] == "complete"
    db.refresh(source)
    assert source.watermark_at is not None


def test_second_sync_resumes_from_watermark(db, seeded_user):
    source = _source(db, seeded_user)
    first = RecordingAdapter()
    SyncService().run_sync(
        seeded_user.id, db, SyncRequest(data_source_id=source.id, trigger_type="manual"), adapter=first,
    )
    first_job = sync_repo.get_sync_job(seeded_user.id, db, first.windows and 1 or 1)

    second = RecordingAdapter()
    outcome = SyncService().run_sync(
        seeded_user.id, db, SyncRequest(data_source_id=source.id, trigger_type="manual"), adapter=second,
    )

    assert outcome.status == "succeeded"
    since, until = second.windows[0]
    assert since is not None and until is not None
    # 从上次水位回退 24h，而不是 30 天
    assert (until - since) < timedelta(days=3)
    job = sync_repo.get_sync_job(seeded_user.id, db, outcome.job_id)
    assert (job.checkpoint or {})["window"]["reason"] == "last_success_minus_overlap"
    assert (job.checkpoint or {})["window"]["first_sync"] is False
    assert first_job is not None


def test_failed_sync_does_not_advance_watermark(db, seeded_user):
    source = _source(db, seeded_user)
    SyncService().run_sync(
        seeded_user.id, db, SyncRequest(data_source_id=source.id, trigger_type="manual"),
        adapter=RecordingAdapter(),
    )
    db.refresh(source)
    watermark_before = source.watermark_at

    outcome = SyncService().run_sync(
        seeded_user.id, db, SyncRequest(data_source_id=source.id, trigger_type="manual"),
        adapter=RecordingAdapter(fail=True),
    )
    assert outcome.status == "failed"
    db.refresh(source)
    assert source.watermark_at == watermark_before
    job = sync_repo.get_sync_job(seeded_user.id, db, outcome.job_id)
    assert (job.checkpoint or {})["stages"]["activities"] == "failed"


def test_no_new_records_is_success(db, seeded_user):
    source = _source(db, seeded_user)
    outcome = SyncService().run_sync(
        seeded_user.id, db, SyncRequest(data_source_id=source.id, trigger_type="manual"),
        adapter=RecordingAdapter(records=[]),
    )
    assert outcome.status == "succeeded"
    assert outcome.created == 0
    assert outcome.error_code is None


def test_backfill_requires_explicit_since(db, seeded_user):
    source = _source(db, seeded_user)
    import pytest

    from app.core.errors import ValidationAppError

    with pytest.raises(ValidationAppError):
        SyncService().run_sync(
            seeded_user.id, db,
            SyncRequest(data_source_id=source.id, trigger_type="manual", options={"mode": "backfill"}),
            adapter=RecordingAdapter(),
        )
