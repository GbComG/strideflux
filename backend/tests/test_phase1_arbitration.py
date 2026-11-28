"""P1-T07 主来源仲裁验收（A-07/A-08/A-09/A-10/A-11部分/A-28/A-29）。

跨源挂载说明：T07 不实现 ActivityLinkService（属 T11），因此「同一活动已有多个来源」
的场景在单测里用直接插入 `activity_sources` 行来构造，等价于 T11 关联完成后的事实状态。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.adapters.base import PageResult
from app.models.activity import Activity, ActivitySource
from app.repository import sync as sync_repo
from app.services.normalization import NormalizedRecord
from app.services.sync import SyncRequest, SyncService
from app.services.sync_persist import (
    can_write_substructures,
    source_payload_hash,
    upsert_normalized,
)

STARTED = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)


def _rec(source_type: str = "garmin_mcp", key: str = "g1", *, distance: float = 5000.0,
         duration: int = 1800, title: str | None = None) -> NormalizedRecord:
    return NormalizedRecord(
        source_type=source_type,
        source_record_id=key,
        activity_type="running",
        started_at=STARTED,
        tz_offset_min=480,
        duration_s=duration,
        distance_m=distance,
        avg_hr=150,
        title=title,
    )


def _upsert(db, user_id: int, record: NormalizedRecord, data_source_id: int | None = None):
    return upsert_normalized(
        db, user_id=user_id, data_source_id=data_source_id,
        source_type=record.source_type, record=record,
    )


def _source(db, key: str, source_type: str = "garmin_mcp") -> ActivitySource:
    db.expire_all()
    return db.execute(
        select(ActivitySource).where(
            ActivitySource.source_type == source_type,
            ActivitySource.source_record_id == key,
        )
    ).scalar_one()


def _primaries(db, activity_id: int) -> list[ActivitySource]:
    db.expire_all()
    return db.execute(
        select(ActivitySource).where(
            ActivitySource.activity_id == activity_id, ActivitySource.is_primary == 1
        )
    ).scalars().all()


def _attach_source(db, activity: Activity, source_type: str, key: str, *, is_primary: int = 0):
    """模拟 T11 关联结果：把另一来源挂到同一活动（本任务不实现关联服务）。"""
    source = ActivitySource(
        activity_id=activity.id,
        user_id=activity.user_id,
        data_source_id=None,
        source_type=source_type,
        source_record_id=key,
        started_at=activity.started_at,
        fetched_at=datetime(2026, 11, 1, 8, 0),
        is_primary=is_primary,
    )
    db.add(source)
    db.commit()
    return source


def _assert_single_primary(db, activity_id: int, expected_source_type: str) -> None:
    primaries = _primaries(db, activity_id)
    assert len(primaries) == 1, [s.source_type for s in primaries]
    assert primaries[0].source_type == expected_source_type
    activity = db.get(Activity, activity_id)
    db.refresh(activity)
    assert activity.display_source == expected_source_type


# --------------------------------------------------------------------- A-07
def test_a07_first_source_creates_primary_and_display_source(db, seeded_user):
    result = _upsert(db, seeded_user.id, _rec("garmin_mcp", "g1"))
    db.commit()

    assert result.kind == "created"
    assert result.is_primary is True
    assert can_write_substructures(result) is True
    assert _source(db, "g1").is_primary == 1
    _assert_single_primary(db, result.activity_id, "garmin_mcp")


# --------------------------------------------------------------------- A-09
def test_a09_primary_update_changes_canonical(db, seeded_user):
    first = _upsert(db, seeded_user.id, _rec("garmin_mcp", "g1"))
    db.commit()
    assert first.kind == "created"

    second = _upsert(db, seeded_user.id, _rec("garmin_mcp", "g1", distance=6000.0))
    db.commit()

    assert second.kind == "updated"
    assert second.is_primary is True
    assert "distance_m" in second.changed_fields
    assert "duration_s" not in second.changed_fields
    activity = db.get(Activity, first.activity_id)
    db.refresh(activity)
    assert float(activity.distance_m) == 6000.0
    _assert_single_primary(db, first.activity_id, "garmin_mcp")


# --------------------------------------------------------------------- A-08
def test_a08_non_primary_update_keeps_canonical_and_display_source(db, seeded_user):
    garmin = _upsert(db, seeded_user.id, _rec("garmin_mcp", "g1"))
    db.commit()
    activity = db.get(Activity, garmin.activity_id)
    _attach_source(db, activity, "coros_mcp", "c1", is_primary=0)

    coros_record = _rec("coros_mcp", "c1", distance=9000.0)
    result = _upsert(db, seeded_user.id, coros_record)
    db.commit()

    assert result.kind == "skipped_non_primary"
    assert result.is_primary is False
    assert can_write_substructures(result) is False
    assert float(db.get(Activity, garmin.activity_id).distance_m) == 5000.0
    _assert_single_primary(db, garmin.activity_id, "garmin_mcp")

    coros = _source(db, "c1", "coros_mcp")
    assert coros.is_primary == 0
    assert coros.payload_hash == source_payload_hash(coros_record)
    assert coros.fetched_at is not None


# --------------------------------------------------------------------- A-10
def test_a10_primary_update_respects_manual_override(db, seeded_user):
    first = _upsert(db, seeded_user.id, _rec("garmin_mcp", "g1"))
    db.commit()

    activity = db.get(Activity, first.activity_id)
    activity.is_manual_edited = 1
    activity.manual_override_fields = ["distance_m"]
    activity.distance_m = 9999.0
    db.commit()

    result = _upsert(db, seeded_user.id, _rec("garmin_mcp", "g1", distance=7000.0))
    db.commit()

    assert result.kind == "updated"
    assert "distance_m" not in result.changed_fields
    activity = db.get(Activity, first.activity_id)
    db.refresh(activity)
    assert float(activity.distance_m) == 9999.0
    assert activity.display_source == "garmin_mcp"


# --------------------------------------------------------------------- 重复同步
def test_repeat_sync_is_duplicate_and_keeps_primary(db, seeded_user):
    first = _upsert(db, seeded_user.id, _rec("garmin_mcp", "g1"))
    db.commit()
    before = _source(db, "g1").fetched_at

    again = _upsert(db, seeded_user.id, _rec("garmin_mcp", "g1"))
    db.commit()

    assert again.kind == "duplicate"
    assert again.is_primary is True
    # duplicate 仍可能携带新的 streams，门禁按「主来源」放行，具体写入由 T08 判定。
    assert can_write_substructures(again) is True
    after = _source(db, "g1").fetched_at
    assert after >= before
    assert float(db.get(Activity, first.activity_id).distance_m) == 5000.0
    _assert_single_primary(db, first.activity_id, "garmin_mcp")


# ------------------------------------------------------- 无主来源：确定性补选
def test_missing_primary_is_repaired_from_only_source(db, seeded_user):
    first = _upsert(db, seeded_user.id, _rec("garmin_mcp", "g1"))
    db.commit()

    source = _source(db, "g1")
    source.is_primary = 0
    activity = db.get(Activity, first.activity_id)
    activity.display_source = None
    db.commit()

    result = _upsert(db, seeded_user.id, _rec("garmin_mcp", "g1", distance=6000.0))
    db.commit()

    assert result.kind == "updated"
    assert result.is_primary is True
    activity = db.get(Activity, first.activity_id)
    db.refresh(activity)
    assert float(activity.distance_m) == 6000.0
    _assert_single_primary(db, first.activity_id, "garmin_mcp")


def test_missing_primary_promotes_by_documented_priority(db, seeded_user):
    """无主来源且有多个来源时，按 manual > garmin_mcp > coros_mcp 补选。"""
    manual = _upsert(db, seeded_user.id, _rec("manual", "m1"))
    db.commit()
    activity = db.get(Activity, manual.activity_id)
    _attach_source(db, activity, "coros_mcp", "c1", is_primary=0)

    manual_source = _source(db, "m1", "manual")
    manual_source.is_primary = 0
    activity.display_source = None
    db.commit()

    result = _upsert(db, seeded_user.id, _rec("coros_mcp", "c1", distance=9000.0))
    db.commit()

    assert result.kind == "skipped_non_primary"
    assert result.is_primary is False
    assert float(db.get(Activity, manual.activity_id).distance_m) == 5000.0
    _assert_single_primary(db, manual.activity_id, "manual")


# ------------------------------------------------------- SQLite 部分唯一索引
def test_second_primary_is_rejected_or_repaired_by_supported_dialect(db, seeded_user):
    first = _upsert(db, seeded_user.id, _rec("garmin_mcp", "g1"))
    db.commit()
    activity = db.get(Activity, first.activity_id)
    coros = _attach_source(db, activity, "coros_mcp", "c1", is_primary=0)

    coros.is_primary = 1
    if db.get_bind().dialect.name == "sqlite":
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
    else:
        # MySQL has no partial index. Model a historical double primary and
        # exercise the lock-protected arbitration through the real sync writer.
        db.commit()
        assert len(_primaries(db, first.activity_id)) == 2
        outcome = _upsert(db, seeded_user.id, _rec("coros_mcp", "c1", distance=6000))
        db.commit()
        assert outcome.kind == "skipped_non_primary"
        assert float(db.get(Activity, first.activity_id).distance_m) == 5000

    primaries = _primaries(db, first.activity_id)
    assert len(primaries) == 1 and primaries[0].source_type == "garmin_mcp"


# --------------------------------------------------------------------- A-28
def test_a28_manual_import_path_stays_primary(db, seeded_user):
    created = _upsert(db, seeded_user.id, _rec("manual", "row-1"))
    db.commit()
    assert created.kind == "created"
    assert created.is_primary is True
    _assert_single_primary(db, created.activity_id, "manual")

    duplicate = _upsert(db, seeded_user.id, _rec("manual", "row-1"))
    db.commit()
    assert duplicate.kind == "duplicate"
    assert duplicate.is_primary is True
    _assert_single_primary(db, created.activity_id, "manual")


# --------------------------------------------------------------------- A-29
class _FakeAdapter:
    """同步批次假适配器：直接返回给定 NormalizedRecord 列表。"""

    source_type = "coros_mcp"

    def __init__(self, records: list[NormalizedRecord]) -> None:
        self.records = records

    def fetch_page(self, cfg, cursor, since, until):  # noqa: ANN001
        return PageResult(
            records=[{"raw": r.source_record_id} for r in self.records],
            next_cursor=None,
            has_more=False,
            server_meta={},
        )

    def normalize_records(self, records):  # noqa: ANN001
        class _Outcome:
            pass

        outcome = _Outcome()
        outcome.records = list(self.records)
        outcome.rejected = []
        return outcome


def test_a29_mixed_batch_counters(db, seeded_user):
    ds = sync_repo.create_data_source(
        seeded_user.id, db, source_type="coros_mcp", name="COROS",
        is_enabled=1, status="connected",
    )
    db.commit()

    _upsert(db, seeded_user.id, _rec("coros_mcp", "upd-1"))
    _upsert(db, seeded_user.id, _rec("coros_mcp", "dup-1"))
    garmin = _upsert(db, seeded_user.id, _rec("garmin_mcp", "g-1"))
    activity = db.get(Activity, garmin.activity_id)
    _attach_source(db, activity, "coros_mcp", "np-1", is_primary=0)
    db.commit()

    batch = [
        _rec("coros_mcp", "new-1"),
        _rec("coros_mcp", "upd-1", distance=6000.0),
        _rec("coros_mcp", "dup-1"),
        _rec("coros_mcp", "np-1", distance=9000.0),
    ]
    outcome = SyncService().run_sync(
        seeded_user.id, db, SyncRequest(data_source_id=ds.id, trigger_type="manual"),
        adapter=_FakeAdapter(batch),
    )

    assert outcome.status == "succeeded"
    assert outcome.fetched == 4
    assert (outcome.created, outcome.updated, outcome.skipped_duplicate) == (1, 2, 1)
    assert outcome.created + outcome.updated + outcome.skipped_duplicate == outcome.fetched

    job = sync_repo.get_sync_job(seeded_user.id, db, outcome.job_id)
    assert job.created_count == 1
    assert job.updated_count == 2
    assert job.skipped_duplicate == 1

    # 非主来源只刷自己的行：Garmin 的 canonical 与 display_source 不变。
    assert float(db.get(Activity, garmin.activity_id).distance_m) == 5000.0
    _assert_single_primary(db, garmin.activity_id, "garmin_mcp")
    assert _source(db, "np-1", "coros_mcp").payload_hash == source_payload_hash(batch[3])
