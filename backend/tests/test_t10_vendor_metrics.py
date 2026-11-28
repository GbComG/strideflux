"""T10-A2：vendor_metrics 持久化、单源门禁、Load/Status 服务定向测试。

全部使用隔离 SQLite（由 conftest 建库）与合成数据；不发起真实 MCP，
不写正式数据库，不触碰 Agent。
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import func, select

from app.adapters.garmin import (
    TrainingLoadPoint,
    TrainingLoadTrend,
    TrainingStatusSnapshot,
)
from app.models.metric import VendorMetric
from app.models.source import DataSource
from app.repository import vendor_metrics as repo
from app.repository.vendor_metrics import (
    DataSourceConflict,
    VendorMetricInput,
    build_vendor_idem_key,
    upsert_vendor_metrics,
)
from app.services import load_service, status_service, training_metrics


def _source(db, user_id: int = 1, name: str = "Garmin 主源") -> DataSource:
    source = DataSource(
        user_id=user_id,
        source_type="garmin_mcp",
        name=name,
        status="connected",
        is_enabled=1,
    )
    db.add(source)
    db.commit()
    return source


def _status(**overrides) -> TrainingStatusSnapshot:
    data = {
        "date": "2026-11-20",
        "reporting_device_id": 123,
        "training_status": 4,
        "training_status_feedback": "MAINTAINING_6",
        "acute_load": 433,
        "chronic_load": 584,
        "load_ratio": 0.74,
        "acwr_status": "LOW",
        "acwr_percent": 29,
        "optimal_chronic_load_min": 467.2,
        "optimal_chronic_load_max": 876.0,
    }
    data.update(overrides)
    return TrainingStatusSnapshot(
        date=data["date"],
        raw_status_code=data.get("training_status"),
        raw_status_name=data.get("training_status_feedback"),
        reporting_device_id=data.get("reporting_device_id"),
        load_device_id=data.get("reporting_device_id"),
        acute_load=data.get("acute_load"),
        chronic_load=data.get("chronic_load"),
        load_ratio=data.get("load_ratio"),
        acwr_status=data.get("acwr_status"),
        acwr_percent=data.get("acwr_percent"),
        optimal_chronic_load_min=data.get("optimal_chronic_load_min"),
        optimal_chronic_load_max=data.get("optimal_chronic_load_max"),
        data=data,
        missing_fields=(),
    )


def _point(day: str, **overrides) -> TrainingLoadPoint:
    data = {
        "date": day,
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
    data.update(overrides)
    return TrainingLoadPoint(
        date=data["date"],
        reporting_device_id=data.get("reporting_device_id"),
        raw_status_code=data.get("training_status_code"),
        raw_status_name=data.get("training_status"),
        acute_load=data.get("atl"),
        chronic_load=data.get("ctl"),
        acwr=data.get("acwr"),
        acwr_status=data.get("acwr_status"),
        acwr_percent=data.get("acwr_percent"),
        optimal_chronic_load_min=data.get("optimal_chronic_load_min"),
        optimal_chronic_load_max=data.get("optimal_chronic_load_max"),
        data=data,
        missing_fields=(),
    )


def _trend(points: list[TrainingLoadPoint]) -> TrainingLoadTrend:
    return TrainingLoadTrend(
        start_date=points[0].date,
        end_date=points[-1].date,
        days_with_data=len(points),
        points=points,
    )


@pytest.fixture()
def garmin_source(db, seeded_user) -> DataSource:
    return _source(db)


@pytest.fixture()
def second_garmin_source(db, seeded_user) -> DataSource:
    return _source(db, name="Garmin 第二源")


def _count(db) -> int:
    return int(db.scalar(select(func.count()).select_from(VendorMetric)) or 0)


def test_t05b_v2_idem_key_matches_contract_sample():
    key = build_vendor_idem_key(
        1,
        source_type="garmin_mcp",
        metric_code="hrv.nightly_rmssd",
        granularity="daily",
        local_date=date(2026, 11, 1),
    )
    assert key == "41dc3398832b37ad51a163c3da18adb8ee32d4fb55099b823f92437afbc6c6ab"


def test_status_persist_is_idempotent_and_preserves_raw_code(db, seeded_user, garmin_source):
    first = training_metrics.persist_training_status(1, db, _status())
    assert first.created == 9
    assert _count(db) == 9

    second = training_metrics.persist_training_status(1, db, _status())
    assert second.duplicate == 9
    assert second.created == 0
    assert _count(db) == 9

    row = db.scalars(
        select(VendorMetric).where(VendorMetric.metric_code == training_metrics.CODE_STATUS_CODE)
    ).one()
    assert row.value_num == 4
    assert row.source_metric_name == "training_status"
    assert row.data_source_id == garmin_source.id
    assert row.idem_key_version == 1


def test_changed_value_updates_same_identity(db, seeded_user, garmin_source):
    training_metrics.persist_training_status(1, db, _status())
    result = training_metrics.persist_training_status(
        1, db, _status(acute_load=500, acwr_percent=40)
    )
    assert result.updated == 2
    assert result.created == 0
    assert _count(db) == 9
    acute = db.scalars(
        select(VendorMetric).where(VendorMetric.metric_code == training_metrics.CODE_ACUTE)
    ).one()
    assert float(acute.value_num) == 500.0


def test_empty_status_writes_no_zero_rows(db, seeded_user, garmin_source):
    empty = _status(training_status=None, training_status_feedback=None, acute_load=None,
                    chronic_load=None, load_ratio=None, acwr_status=None, acwr_percent=None,
                    optimal_chronic_load_min=None, optimal_chronic_load_max=None)
    result = training_metrics.persist_training_status(1, db, empty)
    assert result.rows == 0
    assert _count(db) == 0


def test_partial_status_only_persists_present_fields(db, seeded_user, garmin_source):
    partial = _status(chronic_load=None, load_ratio=None, acwr_percent=None)
    result = training_metrics.persist_training_status(1, db, partial)
    assert result.created == 6
    codes = set(db.scalars(select(VendorMetric.metric_code)).all())
    assert training_metrics.CODE_CHRONIC not in codes
    assert training_metrics.CODE_RATIO not in codes


def test_two_garmin_sources_are_rejected_not_merged(db, seeded_user, garmin_source,
                                                     second_garmin_source):
    with pytest.raises(training_metrics.DataSourceAmbiguity):
        training_metrics.persist_training_status(1, db, _status())
    assert _count(db) == 0


def test_user_isolation_in_persistence_and_query(db, seeded_user, second_user, garmin_source):
    training_metrics.persist_training_status(1, db, _status())
    result = status_service.get_status(2, db, local_date=date(2026, 11, 20))
    assert result.status == "empty"
    assert result.value is None


def test_trend_persist_and_load_service_success(db, seeded_user, garmin_source):
    trend = _trend([_point("2026-11-19"), _point("2026-11-20")])
    result = training_metrics.persist_training_load_trend(1, db, trend)
    assert result.created == 18
    query = load_service.get_load(1, db, start_date=date(2026, 11, 19),
                                  end_date=date(2026, 11, 20))
    assert query.status == "ok"
    assert len(query.days) == 2
    assert query.days[0].acute_load == 433.0
    assert query.days[0].chronic_load == 584.0
    assert query.days[0].load_ratio == 0.74
    assert query.days[0].units["acute_load"] is None


def test_load_service_empty_and_partial_are_explicit(db, seeded_user, garmin_source):
    empty = load_service.get_load(1, db, start_date=date(2026, 11, 19),
                                  end_date=date(2026, 11, 20))
    assert empty.status == "empty"
    assert empty.days == ()
    assert empty.missing_reason == "no_vendor_metrics"

    partial = _point("2026-11-19", ctl=None, acwr=None)
    training_metrics.persist_training_load_trend(1, db, _trend([partial]))
    result = load_service.get_load(1, db, start_date=date(2026, 11, 19),
                                   end_date=date(2026, 11, 19))
    assert result.status == "insufficient_data"
    assert result.days[0].chronic_load is None
    assert "garmin.training_load.chronic" in result.days[0].missing_fields


def test_status_service_reads_raw_code_and_name(db, seeded_user, garmin_source):
    training_metrics.persist_training_status(1, db, _status())
    result = status_service.get_status(1, db, local_date=date(2026, 11, 20))
    assert result.status == "ok"
    assert result.value.raw_status_code == 4
    assert result.value.raw_status_name == "MAINTAINING_6"
    assert result.value.feedback == "MAINTAINING_6"
    assert result.value.fetched_at is not None


def test_status_service_partial_is_insufficient(db, seeded_user, garmin_source):
    training_metrics.persist_training_status(
        1, db, _status(training_status_feedback=None)
    )
    result = status_service.get_status(1, db, local_date=date(2026, 11, 20))
    assert result.status == "insufficient_data"
    assert "raw_status_name" in result.value.missing_fields


def test_load_range_guards(db, seeded_user, garmin_source):
    with pytest.raises(load_service.LoadQueryError):
        load_service.get_load(1, db, start_date=date(2026, 11, 20),
                              end_date=date(2026, 11, 19))
    with pytest.raises(load_service.LoadQueryError):
        load_service.get_load(1, db, start_date=date(2026, 1, 1),
                              end_date=date(2026, 4, 2))


def test_batch_savepoint_keeps_good_row_and_rejects_conflict(db, seeded_user, garmin_source):
    first = VendorMetricInput(
        source_type="garmin_mcp", metric_code="garmin.test.one", granularity="daily",
        local_date=date(2026, 11, 20), data_source_id=garmin_source.id,
        value_num=1, source_metric_name="one", raw_ref={"tool": "test"},
    )
    conflict = VendorMetricInput(
        source_type="garmin_mcp", metric_code="garmin.test.one", granularity="daily",
        local_date=date(2026, 11, 20), data_source_id=garmin_source.id + 99,
        value_num=2, source_metric_name="one", raw_ref={"tool": "test"},
    )
    results = upsert_vendor_metrics(1, db, [first, conflict])
    assert [r.kind for r in results] == ["created", "rejected"]
    assert isinstance(results[1].reason, str)
    assert _count(db) == 1
    assert db.scalar(select(func.count()).select_from(VendorMetric)) == 1
    assert isinstance(results[1].reason, str)


def test_direct_row_rollback(db, seeded_user):
    row = VendorMetric(
        user_id=1, source_type="garmin_mcp", metric_code="garmin.test.raw",
        granularity="daily", local_date=date(2026, 11, 20),
        value_num=1, fetched_at=datetime.now(UTC).replace(tzinfo=None),
        idem_key="b" * 64, idem_key_version=1,
    )
    db.add(row)
    db.flush()
    assert _count(db) == 1
    db.rollback()
    assert _count(db) == 0


def test_service_facades_delegate_without_extra_logic(db, seeded_user, garmin_source):
    training_metrics.persist_training_status(1, db, _status())
    status = status_service.StatusService.get(1, db, local_date=date(2026, 11, 20))
    assert status.status == "ok"
    load = load_service.LoadService.get(1, db, start_date=date(2026, 11, 20),
                                        end_date=date(2026, 11, 20))
    assert load.status == "ok"
    assert load.days[0].acute_load == 433.0


def test_transaction_boundary_is_caller_owned(db, seeded_user, garmin_source):
    training_metrics.persist_training_status(1, db, _status())
    assert _count(db) == 9
    db.rollback()
    assert _count(db) == 0


def test_data_source_conflict_is_explicit():
    assert issubclass(DataSourceConflict, RuntimeError)
    assert training_metrics.SOURCE_TYPE == "garmin_mcp"
    assert datetime.now(UTC).tzinfo is not None
