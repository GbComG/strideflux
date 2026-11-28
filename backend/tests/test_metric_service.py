"""T09-R1 专项测试：指标定义注册表 + MetricService 实时计算。

覆盖（指令 §八）：
- T09R1-01 有效心率摘要 → 1.0
- T09R1-02 缺失心率摘要 → 0.0
- T09R1-03 无效心率摘要 → 0.0
- T09R1-04 duration_s 缺失或 <= 0 → insufficient_data / NULL
- T09R1-05 心率有效性边界复用 app.core.hr
- T09R1-06 注册幂等
- T09R1-07 同 code/version 元数据冲突
- T09R1-08 用户隔离
- T09R1-09 重复计算确定性
- T09R1-10 输入变化后实时结果更新
- T09R1-11 deprecated 不被默认选中
- T09R1-12 不写 computed_metrics

全部使用 conftest 的隔离 SQLite（Alembic 迁移建库、每例清表）。
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import DataError

from app.models.activity import Activity
from app.models.metric import ComputedMetric, MetricDefinition
from app.services import metric_registry
from app.services import metric_service
from app.services.metric_registry import HR_SUMMARY_COVERAGE, MetricDefinitionConflict
from app.services.metric_service import (
    ActivityNotFound,
    MetricAlgorithmUnsupported,
    MetricDefinitionUnavailable,
    compute_activity_metric,
)


def _register(db) -> None:
    metric_registry.ensure_registered_definitions(db)
    db.flush()


def _make_activity(
    db,
    user_id: int,
    *,
    avg_hr: int | None,
    duration_s: int = 3600,
    distance_m: float = 10000.0,
) -> Activity:
    activity = Activity(
        user_id=user_id,
        activity_type="run",
        started_at=datetime(2026, 11, 1, 3, 0),
        tz_offset_min=480,
        duration_s=duration_s,
        distance_m=distance_m,
        avg_hr=avg_hr,
    )
    db.add(activity)
    db.flush()
    return activity


def _count(db, model) -> int:
    return int(db.scalar(select(func.count()).select_from(model)) or 0)


# --------------------------------------------------------------------------- #
# T09R1-01 / 02 / 03：值语义
# --------------------------------------------------------------------------- #
def test_t09r1_01_valid_hr_summary_returns_one(db, seeded_user):
    _register(db)
    activity = _make_activity(db, seeded_user.id, avg_hr=150)

    result = compute_activity_metric(seeded_user.id, db, activity.id)

    assert result.value == 1.0
    assert result.status == "ok"
    assert result.metric_code == "activity.hr_summary_coverage"
    assert result.algorithm_version == "1.0.0"
    assert result.name == "活动级摘要心率覆盖率"
    assert result.unit == "ratio"
    assert result.formula_ref == "docs/02_DATA_MODEL.md §9 心率覆盖率（活动级摘要）"


def test_t09r1_02_missing_hr_summary_returns_zero(db, seeded_user):
    _register(db)
    activity = _make_activity(db, seeded_user.id, avg_hr=None)

    result = compute_activity_metric(seeded_user.id, db, activity.id)

    assert result.value == 0.0
    assert result.status == "ok"


@pytest.mark.parametrize("invalid_hr", [0, 29, 241, 300])
def test_t09r1_03_invalid_hr_summary_returns_zero(db, seeded_user, invalid_hr):
    _register(db)
    activity = _make_activity(db, seeded_user.id, avg_hr=invalid_hr)

    result = compute_activity_metric(seeded_user.id, db, activity.id)

    assert result.value == 0.0
    assert result.status == "ok"


# --------------------------------------------------------------------------- #
# T09R1-04：duration_s 边界
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("bad_duration", [0, -1])
def test_t09r1_04_nonpositive_duration_is_insufficient(db, seeded_user, bad_duration):
    _register(db)
    if bad_duration < 0 and db.get_bind().dialect.name == "mysql":
        with pytest.raises(DataError) as rejected, db.begin_nested():
            _make_activity(db, seeded_user.id, avg_hr=150, duration_s=bad_duration)
        assert rejected.value.orig.args[0] == 1264  # UNSIGNED storage rejects negative elapsed time.
        activity = _make_activity(db, seeded_user.id, avg_hr=150)
        activity.duration_s = bad_duration
        with db.no_autoflush:
            result = compute_activity_metric(seeded_user.id, db, activity.id)
        db.expire(activity, ["duration_s"])
        assert activity.duration_s == 3600
    else:
        activity = _make_activity(db, seeded_user.id, avg_hr=150, duration_s=bad_duration)
        result = compute_activity_metric(seeded_user.id, db, activity.id)

    assert result.value is None
    assert result.status == "insufficient_data"


def test_t09r1_04_missing_duration_is_insufficient(db, seeded_user):
    """duration_s 为 NOT NULL 列；这里验证"读到缺失值"时的服务层防御分支。"""
    _register(db)
    activity = _make_activity(db, seeded_user.id, avg_hr=150)
    activity.duration_s = None  # 只在内存中模拟缺失，不写库

    result = compute_activity_metric(seeded_user.id, db, activity.id)

    assert result.value is None
    assert result.status == "insufficient_data"
    assert activity.duration_s is None


# --------------------------------------------------------------------------- #
# T09R1-05：心率有效性边界必须复用 app.core.hr
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("hr", "expected"),
    [(30, 1.0), (240, 1.0), (29, 0.0), (241, 0.0), (None, 0.0)],
)
def test_t09r1_05_hr_validity_boundaries(db, seeded_user, hr, expected):
    _register(db)
    activity = _make_activity(db, seeded_user.id, avg_hr=hr)

    result = compute_activity_metric(seeded_user.id, db, activity.id)

    assert result.value == expected


def test_t09r1_05_service_reuses_shared_parser(db, seeded_user, monkeypatch):
    """打桩 parse_hr_bpm，证明服务没有自造阈值，而是调用共享实现。"""
    _register(db)
    activity = _make_activity(db, seeded_user.id, avg_hr=150)

    calls: list[tuple[object, str]] = []

    def _stub(value, field):
        calls.append((value, field))
        return None, "stubbed"

    monkeypatch.setattr(metric_service, "parse_hr_bpm", _stub)

    result = compute_activity_metric(seeded_user.id, db, activity.id)

    assert calls == [(150, "avg_hr")]
    assert result.value == 0.0


# --------------------------------------------------------------------------- #
# T09R1-06 / 07：注册幂等与冲突
# --------------------------------------------------------------------------- #
def test_t09r1_06_registry_is_idempotent(db, seeded_user):
    first = metric_registry.ensure_registered_definitions(db)
    second = metric_registry.ensure_registered_definitions(db)

    key = "activity.hr_summary_coverage@1.0.0"
    assert first[key] == "created"
    assert second[key] == "exists"
    assert metric_registry.count_definitions(db) == 1

    row = db.scalars(select(MetricDefinition)).one()
    assert row.name == HR_SUMMARY_COVERAGE.name
    assert row.unit == "ratio"
    assert row.status == "active"
    assert row.inputs_json == {"fields": ["Activity.avg_hr", "Activity.duration_s"]}


def test_t09r1_07_conflicting_metadata_is_reported_not_overwritten(db, seeded_user):
    conflict = MetricDefinition(
        metric_code=HR_SUMMARY_COVERAGE.metric_code,
        name="被人工改过的名字",
        algorithm_version=HR_SUMMARY_COVERAGE.algorithm_version,
        formula_ref=HR_SUMMARY_COVERAGE.formula_ref,
        inputs_json=HR_SUMMARY_COVERAGE.inputs_json,
        unit=HR_SUMMARY_COVERAGE.unit,
        status="active",
        notes=HR_SUMMARY_COVERAGE.notes,
    )
    db.add(conflict)
    db.flush()
    conflict_id = conflict.id

    with pytest.raises(MetricDefinitionConflict) as excinfo:
        metric_registry.ensure_registered_definitions(db)

    assert excinfo.value.existing_id == conflict_id
    assert "name" in excinfo.value.mismatched
    assert metric_registry.count_definitions(db) == 1
    db.expire_all()
    preserved = db.scalars(select(MetricDefinition)).one()
    assert preserved.name == "被人工改过的名字"


# --------------------------------------------------------------------------- #
# T09R1-08：用户隔离
# --------------------------------------------------------------------------- #
def test_t09r1_08_user_isolation(db, seeded_user, second_user):
    _register(db)
    foreign = _make_activity(db, second_user.id, avg_hr=150)

    with pytest.raises(ActivityNotFound):
        compute_activity_metric(seeded_user.id, db, foreign.id)

    # 所有者本人可读，说明隔离而非数据缺失
    assert compute_activity_metric(second_user.id, db, foreign.id).value == 1.0


def test_t09r1_08_missing_activity_raises(db, seeded_user):
    _register(db)
    with pytest.raises(ActivityNotFound):
        compute_activity_metric(seeded_user.id, db, 999_999)


# --------------------------------------------------------------------------- #
# T09R1-09 / 10：确定性与实时性
# --------------------------------------------------------------------------- #
def test_t09r1_09_repeated_calls_are_deterministic(db, seeded_user):
    _register(db)
    activity = _make_activity(db, seeded_user.id, avg_hr=150)

    first = compute_activity_metric(seeded_user.id, db, activity.id)
    second = compute_activity_metric(seeded_user.id, db, activity.id)

    assert first == second
    assert (first.value, first.status) == (1.0, "ok")


def test_t09r1_10_result_tracks_input_changes(db, seeded_user):
    _register(db)
    activity = _make_activity(db, seeded_user.id, avg_hr=150)

    assert compute_activity_metric(seeded_user.id, db, activity.id).value == 1.0

    activity.avg_hr = None
    db.flush()
    assert compute_activity_metric(seeded_user.id, db, activity.id).value == 0.0

    activity.avg_hr = 120
    activity.duration_s = 0
    db.flush()
    latest = compute_activity_metric(seeded_user.id, db, activity.id)
    assert latest.value is None
    assert latest.status == "insufficient_data"


# --------------------------------------------------------------------------- #
# T09R1-11：deprecated 不被默认选中
# --------------------------------------------------------------------------- #
def test_t09r1_11_deprecated_definition_is_not_selected(db, seeded_user):
    _register(db)
    activity = _make_activity(db, seeded_user.id, avg_hr=150)
    row = db.scalars(select(MetricDefinition)).one()
    row.status = "deprecated"
    db.flush()

    with pytest.raises(MetricDefinitionUnavailable):
        compute_activity_metric(seeded_user.id, db, activity.id)


def test_t09r1_11_latest_active_version_wins(db, seeded_user):
    _register(db)
    deprecated = db.scalars(select(MetricDefinition)).one()
    deprecated.status = "deprecated"
    newer = MetricDefinition(
        metric_code=deprecated.metric_code,
        name=deprecated.name,
        algorithm_version="1.0.1",
        formula_ref=deprecated.formula_ref,
        inputs_json=deprecated.inputs_json,
        unit=deprecated.unit,
        status="active",
        notes=deprecated.notes,
    )
    db.add(newer)
    db.flush()
    activity = _make_activity(db, seeded_user.id, avg_hr=150)

    result = compute_activity_metric(seeded_user.id, db, activity.id)

    assert result.algorithm_version == "1.0.1"
    assert result.value == 1.0
    # 显式指定 deprecated 版本仍不可用
    with pytest.raises(MetricDefinitionUnavailable):
        compute_activity_metric(seeded_user.id, db, activity.id, algorithm_version="1.0.0")


def test_t09r1_11_unimplemented_algorithm_is_not_faked(db, seeded_user):
    fake = MetricDefinition(
        metric_code="activity.not_implemented",
        name="未实现指标",
        algorithm_version="1.0.0",
        unit="ratio",
        status="active",
    )
    db.add(fake)
    db.flush()
    activity = _make_activity(db, seeded_user.id, avg_hr=150)

    with pytest.raises(MetricAlgorithmUnsupported):
        compute_activity_metric(seeded_user.id, db, activity.id, metric_code="activity.not_implemented")


# --------------------------------------------------------------------------- #
# T09R1-12：不写 computed_metrics，也不改活动数据
# --------------------------------------------------------------------------- #
def test_t09r1_12_compute_writes_nothing(db, seeded_user):
    _register(db)
    activity = _make_activity(db, seeded_user.id, avg_hr=150)
    before = (activity.avg_hr, activity.duration_s, activity.distance_m)

    result = compute_activity_metric(seeded_user.id, db, activity.id)

    assert result.value == 1.0
    assert _count(db, ComputedMetric) == 0
    assert not db.new
    assert not db.dirty
    assert not db.deleted
    assert db.is_modified(activity) is False
    assert (activity.avg_hr, activity.duration_s, activity.distance_m) == before
