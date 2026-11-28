"""P1-T08 专项：Lap / Streams 持久化、主来源门禁、None/[] 语义与边界。

所有用例使用隔离 SQLite（conftest 统一建库/清表），不连接正式数据库。
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from app.adapters.base import PageResult
from app.models.activity import Activity, ActivityLap, ActivitySource, ActivityStream
from app.repository import sync as sync_repo
from app.services import activity_substructures as substructures
from app.services.activity_substructures import persist_substructures
from app.services.import_execution import ImportExecutor
from app.services.normalization import (
    MAX_STREAM_POINTS,
    LapRecord,
    NormalizationError,
    NormalizationService,
    NormalizedRecord,
    StreamRecord,
    downsample_streams,
)
from app.services.sync import SyncRequest, SyncService
from app.services.sync_persist import (
    UpsertResult,
    can_write_substructures,
    upsert_normalized,
)

STARTED = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)
IMPORT_URL = "/api/v1/data/import"
KM = {"units": {"distance": "km"}}


# --------------------------------------------------------------------------- helpers
def _rec(source_type: str = "garmin_mcp", key: str = "g1", *, distance: float = 5000.0,
         duration: int = 1800, laps: list[LapRecord] | None = None,
         streams: list[StreamRecord] | None = None) -> NormalizedRecord:
    return NormalizedRecord(
        source_type=source_type,
        source_record_id=key,
        activity_type="running",
        started_at=STARTED,
        tz_offset_min=480,
        duration_s=duration,
        distance_m=distance,
        avg_hr=150,
        laps=laps,
        streams=streams,
    )


def _upsert(db, user_id: int, record: NormalizedRecord, data_source_id: int | None = None):
    return upsert_normalized(
        db, user_id=user_id, data_source_id=data_source_id,
        source_type=record.source_type, record=record,
    )


def _activity(db, user_id: int, key: str = "a1", source_type: str = "garmin_mcp") -> Activity:
    result = _upsert(db, user_id, _rec(source_type, key))
    db.commit()
    return db.get(Activity, result.activity_id)


def _laps(count: int = 2, *, duration: int = 300) -> list[LapRecord]:
    return [
        LapRecord(
            lap_index=index,
            distance_m=1000.0 * index,
            duration_s=duration + index,
            avg_pace_s_per_km=300.0,
            avg_hr=150,
            max_hr=160,
            elevation_gain_m=5.0,
        )
        for index in range(1, count + 1)
    ]


def _hr_points(count: int, start: int = 0) -> list[StreamRecord]:
    return [
        StreamRecord(
            stream_type="hr",
            sample_index=start + offset,
            t_offset_s=start + offset,
            value=140.0 + (offset % 20),
        )
        for offset in range(count)
    ]


def _gps_points(count: int, start: int = 0) -> list[StreamRecord]:
    return [
        StreamRecord(
            stream_type="gps",
            sample_index=start + offset,
            t_offset_s=start + offset,
            lat=30.0 + offset * 1e-5,
            lon=120.0 + offset * 1e-5,
            altitude_m=10.0,
        )
        for offset in range(count)
    ]


def _count(db, model) -> int:
    return db.execute(select(func.count()).select_from(model)).scalar_one()


def _rows(db, model):
    db.expire_all()
    return db.execute(select(model).order_by(model.id)).scalars().all()


def _data_source(db, user_id: int, source_type: str, name: str):
    source = sync_repo.create_data_source(
        user_id, db, source_type=source_type, name=name, is_enabled=1,
        status="connected" if source_type == "coros_mcp" else "configured",
    )
    db.commit()
    return source


def _attach_source(db, activity: Activity, source_type: str, key: str, *, is_primary: int = 0):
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


class _FakeAdapter:
    source_type = "coros_mcp"

    def __init__(self, records: list[NormalizedRecord]) -> None:
        self.records = records

    def fetch_page(self, cfg, cursor, since, until):  # noqa: ANN001
        return PageResult(
            records=[{"raw": record.source_record_id} for record in self.records],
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


def _sync(db, user_id: int, data_source, records: list[NormalizedRecord]):
    return SyncService().run_sync(
        user_id,
        db,
        SyncRequest(data_source_id=data_source.id, trigger_type="manual"),
        adapter=_FakeAdapter(records),
    )


# --------------------------------------------------------------------------- A-12
def test_a12_first_sync_persists_laps_and_streams(db, seeded_user):
    source = _data_source(db, seeded_user.id, "garmin_mcp", "Garmin")
    outcome = _sync(db, seeded_user.id, source, [
        _rec("garmin_mcp", "a12", laps=_laps(2), streams=_gps_points(2) + _hr_points(3)),
    ])

    assert outcome.status == "succeeded"
    assert outcome.created == 1
    assert _count(db, ActivityLap) == 2
    assert _count(db, ActivityStream) == 5

    laps = _rows(db, ActivityLap)
    assert [lap.lap_index for lap in laps] == [1, 2]
    assert float(laps[0].distance_m) == 1000.0
    assert laps[0].duration_s == 301

    streams = _rows(db, ActivityStream)
    gps = [row for row in streams if row.stream_type == "gps"]
    hr = [row for row in streams if row.stream_type == "hr"]
    assert [row.sample_index for row in gps] == [0, 1]
    assert [row.sample_index for row in hr] == [0, 1, 2]
    assert all(float(row.lat) >= 30.0 and float(row.lon) >= 120.0 for row in gps)
    assert all(row.value is not None for row in hr)
    assert all(row.lat is None and row.lon is None for row in hr)


# --------------------------------------------------------------------------- A-13
def test_a13_repeated_sync_replaces_without_duplicates_or_orphans(db, seeded_user):
    source = _data_source(db, seeded_user.id, "garmin_mcp", "Garmin")
    first = _rec("garmin_mcp", "a13", laps=_laps(2), streams=_hr_points(3))
    assert _sync(db, seeded_user.id, source, [first]).created == 1
    assert _count(db, ActivityLap) == 2
    assert _count(db, ActivityStream) == 3

    second = _rec("garmin_mcp", "a13", distance=6000.0, laps=_laps(3, duration=200),
                  streams=_hr_points(5))
    outcome = _sync(db, seeded_user.id, source, [second])

    assert outcome.status == "succeeded"
    assert outcome.updated == 1
    assert _count(db, ActivityLap) == 3
    assert _count(db, ActivityStream) == 5
    assert [lap.lap_index for lap in _rows(db, ActivityLap)] == [1, 2, 3]
    assert [row.sample_index for row in _rows(db, ActivityStream)] == [0, 1, 2, 3, 4]
    assert _count(db, Activity) == 1


# --------------------------------------------------------------------------- A-14
def test_a14_non_primary_cannot_write_or_delete_substructures(db, seeded_user):
    garmin_source = _data_source(db, seeded_user.id, "garmin_mcp", "Garmin")
    coros_source = _data_source(db, seeded_user.id, "coros_mcp", "COROS")
    batch = [_rec("garmin_mcp", "a14", laps=_laps(2), streams=_hr_points(3))]
    assert _sync(db, seeded_user.id, garmin_source, batch).created == 1
    activity = db.get(Activity, _row_activity_id(db))
    _attach_source(db, activity, "coros_mcp", "a14-coros", is_primary=0)

    outcome = _sync(db, seeded_user.id, coros_source, [
        _rec("coros_mcp", "a14-coros", distance=9000.0, laps=_laps(4),
             streams=_hr_points(6)),
    ])

    assert outcome.updated == 1  # skipped_non_primary 按既有口径计入 updated
    assert _count(db, ActivityLap) == 2
    assert _count(db, ActivityStream) == 3
    assert float(db.get(Activity, activity.id).distance_m) == 5000.0


def _row_activity_id(db) -> int:
    return db.execute(select(Activity.id)).scalar_one()


# --------------------------------------------------------------------------- A-15
def test_a15_stream_limit_and_counts_at_200k(db, seeded_user):
    activity = _activity(db, seeded_user.id, "a15")
    streams = _hr_points(MAX_STREAM_POINTS)

    started = time.perf_counter()
    result = persist_substructures(db, activity, None, streams)
    db.commit()
    write_elapsed = time.perf_counter() - started
    assert result.streams_written == MAX_STREAM_POINTS
    assert _count(db, ActivityStream) == MAX_STREAM_POINTS
    first = db.execute(select(ActivityStream).order_by(ActivityStream.id).limit(1)).scalar_one()
    last = db.execute(select(ActivityStream).order_by(ActivityStream.id.desc()).limit(1)).scalar_one()
    assert first.sample_index == 0
    assert last.sample_index == MAX_STREAM_POINTS - 1

    started = time.perf_counter()
    total = _count(db, ActivityStream)
    read_elapsed = time.perf_counter() - started
    print(f"\n[T08-PERF] 200000 写入 {write_elapsed:.3f}s，计数读取 {read_elapsed:.3f}s，total={total}")
    assert total == MAX_STREAM_POINTS


# --------------------------------------------------------------------------- 门禁
def test_t08_gate_protected_is_blocked_even_if_primary():
    assert can_write_substructures(UpsertResult("created", 1, [], is_primary=True)) is True
    assert can_write_substructures(UpsertResult("updated", 1, [], is_primary=True)) is True
    assert can_write_substructures(UpsertResult("duplicate", 1, [], is_primary=True)) is True
    assert can_write_substructures(
        UpsertResult("skipped_non_primary", 1, [], is_primary=False)
    ) is False
    assert can_write_substructures(UpsertResult("protected", 1, [], is_primary=True)) is False


def test_a15_over_limit_is_rejected_without_truncating_old_rows(db, seeded_user):
    activity = _activity(db, seeded_user.id, "a15b")
    persist_substructures(db, activity, None, _hr_points(2))
    db.commit()

    over_limit = _hr_points(MAX_STREAM_POINTS + 1)
    with pytest.raises(NormalizationError):
        persist_substructures(db, activity, None, over_limit)

    db.rollback()
    db.expire_all()
    assert _count(db, ActivityStream) == 2


# --------------------------------------------------------------------------- T08-01
def test_t08_01_duplicate_with_new_streams_is_written(db, seeded_user):
    source = _data_source(db, seeded_user.id, "garmin_mcp", "Garmin")
    assert _sync(db, seeded_user.id, source, [_rec("garmin_mcp", "d1")]).created == 1
    assert _count(db, ActivityStream) == 0

    outcome = _sync(db, seeded_user.id, source, [
        _rec("garmin_mcp", "d1", streams=_hr_points(4)),
    ])

    assert outcome.skipped_duplicate == 1
    assert _count(db, ActivityStream) == 4


# --------------------------------------------------------------------------- T08-02
def test_t08_02_none_preserves_existing_data(db, seeded_user):
    activity = _activity(db, seeded_user.id, "n1")
    persist_substructures(db, activity, _laps(2), _hr_points(3))
    db.commit()

    persist_substructures(db, activity, None, None)
    db.commit()

    assert _count(db, ActivityLap) == 2
    assert _count(db, ActivityStream) == 3


# --------------------------------------------------------------------------- T08-03
def test_t08_03_empty_list_clears_only_provided_kind(db, seeded_user):
    activity = _activity(db, seeded_user.id, "e1")
    persist_substructures(db, activity, _laps(2), _hr_points(3))
    db.commit()

    persist_substructures(db, activity, [], None)
    db.commit()
    assert _count(db, ActivityLap) == 0
    assert _count(db, ActivityStream) == 3

    persist_substructures(db, activity, None, [])
    db.commit()
    assert _count(db, ActivityLap) == 0
    assert _count(db, ActivityStream) == 0


# --------------------------------------------------------------------------- T08-04
def test_t08_04_laps_only_does_not_touch_streams(db, seeded_user):
    activity = _activity(db, seeded_user.id, "l1")
    persist_substructures(db, activity, _laps(2), _hr_points(3))
    db.commit()

    persist_substructures(db, activity, _laps(3, duration=250), None)
    db.commit()

    assert _count(db, ActivityLap) == 3
    assert _count(db, ActivityStream) == 3


# --------------------------------------------------------------------------- T08-05
def test_t08_05_streams_only_does_not_touch_laps(db, seeded_user):
    activity = _activity(db, seeded_user.id, "s1")
    persist_substructures(db, activity, _laps(2), _hr_points(3))
    db.commit()

    persist_substructures(db, activity, None, _hr_points(5))
    db.commit()

    assert _count(db, ActivityLap) == 2
    assert _count(db, ActivityStream) == 5
    assert [lap.lap_index for lap in _rows(db, ActivityLap)] == [1, 2]


# --------------------------------------------------------------------------- T08-06
def test_t08_06_insert_failure_rolls_back_delete(db, seeded_user, monkeypatch):
    activity = _activity(db, seeded_user.id, "r1")
    persist_substructures(db, activity, _laps(2), _hr_points(3))
    db.commit()

    def _boom(*args, **kwargs):  # noqa: ANN002, ANN003
        raise RuntimeError("synthetic insert failure")

    monkeypatch.setattr(substructures, "_bulk_insert", _boom)
    with pytest.raises(RuntimeError):
        with db.begin_nested():
            persist_substructures(db, activity, _laps(4), _hr_points(6))

    db.expire_all()
    assert _count(db, ActivityLap) == 2
    assert _count(db, ActivityStream) == 3


# --------------------------------------------------------------------------- T08-07
def test_t08_07_manual_import_path_persists_substructures(db, seeded_user, client, monkeypatch):
    def _fake_normalize(self, row, row_number, mapping, unit_hints, tz_offset_min, errors, *, synthetic):
        return _rec("manual", f"row-{row_number}", laps=_laps(2), streams=_hr_points(3))

    monkeypatch.setattr(ImportExecutor, "_normalize_row", _fake_normalize)
    content = (
        "开始时间,类型,距离,时长,平均心率\n"
        "2026-11-10 07:30:00,running,5.0,30:00,148\n"
    ).encode("utf-8")
    response = client.post(
        IMPORT_URL,
        files={"file": ("manual.csv", content, "application/octet-stream")},
        data={"dry_run": "false", "mapping": json.dumps(KM, ensure_ascii=False)},
    )

    body = response.json()
    assert response.status_code == 202, body
    assert body["status"] == "succeeded"
    assert body["created"] == 1
    assert _count(db, ActivityLap) == 2
    assert _count(db, ActivityStream) == 3


# --------------------------------------------------------------------------- T08-08
def test_t08_08_mixed_batch_counts_and_isolation(db, seeded_user):
    coros_source = _data_source(db, seeded_user.id, "coros_mcp", "COROS")
    _upsert(db, seeded_user.id, _rec("coros_mcp", "upd-1"))
    _upsert(db, seeded_user.id, _rec("coros_mcp", "dup-1"))
    garmin = _upsert(db, seeded_user.id, _rec("garmin_mcp", "g-1"))
    db.commit()
    activity = db.get(Activity, garmin.activity_id)
    _attach_source(db, activity, "coros_mcp", "np-1", is_primary=0)
    persist_substructures(db, activity, None, _hr_points(1))
    db.commit()

    outcome = _sync(db, seeded_user.id, coros_source, [
        _rec("coros_mcp", "new-1", streams=_hr_points(2)),
        _rec("coros_mcp", "upd-1", distance=6000.0, streams=_hr_points(3)),
        _rec("coros_mcp", "dup-1", streams=_hr_points(2)),
        _rec("coros_mcp", "np-1", distance=9000.0, streams=_hr_points(4)),
    ])

    assert outcome.status == "succeeded"
    assert (outcome.created, outcome.updated, outcome.skipped_duplicate) == (1, 2, 1)
    db.expire_all()
    counts = {
        row.activity_id: row.total
        for row in db.execute(
            select(ActivityStream.activity_id, func.count().label("total")).group_by(
                ActivityStream.activity_id
            )
        ).all()
    }
    # 仅主来源相关活动拥有 streams；np-1 仍挂在 garmin 活动上，不得写入 4 个新点。
    assert len(counts) == 4
    assert sorted(counts.values()) == [1, 2, 2, 3]
    assert float(db.get(Activity, activity.id).distance_m) == 5000.0


# --------------------------------------------------------------------------- T08-09
@pytest.mark.parametrize("bad_lap", [
    lambda: LapRecord(lap_index=1, distance_m=float("nan"), duration_s=300),
    lambda: LapRecord(lap_index=1, distance_m=1000.0, duration_s=300,
                      avg_pace_s_per_km=float("inf")),
    lambda: LapRecord(lap_index=1, distance_m=1000.0, duration_s=300, elevation_gain_m=float("nan")),
])
def test_t08_09_non_finite_laps_are_rejected(db, seeded_user, bad_lap):
    with pytest.raises(NormalizationError):
        bad_lap()


def test_t08_09_non_finite_streams_and_defense_reject_keeps_old_data(db, seeded_user):
    activity = _activity(db, seeded_user.id, "nan1")
    persist_substructures(db, activity, None, _hr_points(2))
    db.commit()

    with pytest.raises(NormalizationError):
        StreamRecord(stream_type="hr", sample_index=0, value=float("nan"))
    with pytest.raises(NormalizationError):
        StreamRecord(stream_type="gps", sample_index=0, lat=float("inf"), lon=120.0)
    with pytest.raises(NormalizationError):
        StreamRecord(stream_type="gps", sample_index=0, lat=30.0, lon=120.0,
                     altitude_m=float("-inf"))

    # 绕过 dataclass 校验、直接篡改后再持久化：服务层必须拒绝，且旧数据仍完整。
    point = _hr_points(1)[0]
    point.value = float("nan")
    with pytest.raises(NormalizationError):
        persist_substructures(db, activity, None, [point])
    db.rollback()
    assert _count(db, ActivityStream) == 2


# --------------------------------------------------------------------------- T08-10
def test_t08_10_tiny_limit_fails_closed_both_entries():
    streams = []
    for stream_type in ("gps", "pace", "hr", "elev", "cadence"):
        if stream_type == "gps":
            streams.append(StreamRecord(stream_type="gps", sample_index=0, lat=30.0, lon=120.0))
        else:
            streams.append(StreamRecord(stream_type=stream_type, sample_index=0, value=1.0))

    with pytest.raises(NormalizationError):
        downsample_streams(streams, limit=3)

    raw = {
        "gps": [{"lat": 30.0, "lon": 120.0}],
        "pace": [{"value": 300}],
        "hr": [{"value": 140}],
        "elev": [{"value": 10}],
        "cadence": [{"value": 180}],
    }
    with pytest.raises(NormalizationError):
        NormalizationService().build_streams(raw, limit=3)


# --------------------------------------------------------------------------- T08-11
def test_t08_11_duration_conversion_is_consistent():
    assert LapRecord(lap_index=1, distance_m=1000.0, duration_s=300.6).duration_s == 301
    assert LapRecord(lap_index=1, distance_m=1000.0, duration_s=300.4).duration_s == 300
    built = NormalizationService().build_laps([{"distance_m": 1000.0, "duration_s": 300.6}])
    assert built[0].duration_s == 301
    built_down = NormalizationService().build_laps([{"distance_m": 1000.0, "duration_s": 300.4}])
    assert built_down[0].duration_s == 300
    with pytest.raises(NormalizationError):
        LapRecord(lap_index=1, distance_m=1000.0, duration_s=float("nan"))
