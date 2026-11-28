"""B1 P1 心率口径与 30–240 bpm 有效性专项回归。

覆盖规则来源：`app/core/hr.py`，以及 `AnalysisService` 的活动总耗时加权。
不访问真实 Provider、真实业务库或迁移。
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import text

from app.core.hr import HR_MAX_BPM, HR_MIN_BPM, is_valid_hr_bpm, parse_hr_bpm
from app.core.context import UserContext
from app.models.activity import Activity
from app.schemas.activity import ActivityCreate, ActivityPatch
from app.services.analysis import get_analysis_service
from app.services.normalization import NormalizationService, RawRecord
from app.tools.registry import get_tool_registry


CUSTOM_RANGE = {
    "range": "custom",
    "start": "2026-11-02T00:00:00+08:00",
    "end": "2026-11-09T00:00:00+08:00",
    "as_of": "2026-11-08T12:00:00+08:00",
}


def _utc_naive(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def add_activity(
    db,
    *,
    user_id: int = 1,
    started_at: datetime = datetime(2026, 11, 2, 0, 0, tzinfo=UTC),
    distance_m: int = 1000,
    duration_s: int = 300,
    moving_duration_s: int | None = None,
    avg_hr: int | None = None,
    max_hr: int | None = None,
    simulated: bool = False,
    deleted: bool = False,
):
    activity = Activity(
        user_id=user_id,
        activity_type="running",
        started_at=_utc_naive(started_at),
        tz_offset_min=480,
        duration_s=duration_s,
        moving_duration_s=moving_duration_s,
        distance_m=Decimal(str(distance_m)),
        avg_hr=avg_hr,
        max_hr=max_hr,
        is_simulated=1 if simulated else 0,
        is_manual_edited=0,
        deleted_at=datetime(2026, 11, 10, 0, 0, 0) if deleted else None,
    )
    db.add(activity)
    db.commit()
    return activity


def summary(db, **overrides):
    params = {**CUSTOM_RANGE, **overrides}
    return get_analysis_service().summary(
        1,
        db,
        range_key=params["range"],
        start=params.get("start"),
        end=params.get("end"),
        as_of=params.get("as_of"),
        include_simulated=params.get("include_simulated", False),
    )


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        (29, False),
        (30, True),
        (31, True),
        (200, True),
        (230, True),
        (240, True),
        (241, False),
        (299, False),
        (None, False),
    ],
)
def test_hr_validity_boundaries(value, valid):
    assert is_valid_hr_bpm(value) is valid


@pytest.mark.parametrize(
    ("raw", "stored", "has_warning"),
    [
        (29, 29, True),
        (30, 30, False),
        (240, 240, False),
        (241, 241, True),
        (299, 299, True),
        ("29.9", None, True),  # 不在取整后变成 30
        ("240.1", None, True),
        ("inf", None, True),
        ("not-a-number", None, True),
        (True, None, True),
        (None, None, False),
    ],
)
def test_parse_hr_preserves_valid_integers_and_never_clamps(raw, stored, has_warning):
    parsed, warning = parse_hr_bpm(raw, "avg_hr")
    assert parsed == stored
    if has_warning:
        assert warning is not None
    else:
        assert warning is None


@pytest.mark.parametrize(
    ("raw", "stored", "has_warning"),
    [
        ("240.0", 240, False),
        ("150.5", None, True),
        ("240.00000000000001", None, True),
        (Decimal("29.999999999999999"), None, True),
        ("9007199254740993", 9007199254740993, True),
        ("NaN", None, True),
        ("Infinity", None, True),
        ("1e309", None, True),
    ],
)
def test_hr_p1_exact_numeric_parsing(raw, stored, has_warning):
    parsed, warning = parse_hr_bpm(raw, "avg_hr")
    assert parsed == stored
    assert (warning is not None) is has_warning
    if stored == 9007199254740993:
        assert str(stored) in warning


def test_normalization_keeps_invalid_integer_and_does_not_swap_fields():
    service = NormalizationService()
    record = service.normalize(
        RawRecord(
            source_type="manual",
            source_record_id="hr-1",
            payload={
                "started_at": "2026-11-02 07:30:00",
                "activity_type": "跑步",
                "duration_s": "30:00",
                "distance_m": "5.0",
                "avg_hr": "299",
                "max_hr": "160",
            },
        )
    )

    assert record.avg_hr == 299  # 保留原值，统计侧再排除
    assert record.max_hr == 160
    assert any(field == "avg_hr" for field, _ in record.hr_warnings)
    assert any("不自动交换" in warning for warning in record.warnings)


def test_normalization_keeps_valid_avg_when_max_is_invalid():
    service = NormalizationService()
    record = service.normalize(
        RawRecord(
            source_type="manual",
            source_record_id="hr-2",
            payload={
                "started_at": "2026-11-02 07:30:00",
                "activity_type": "跑步",
                "duration_s": "30:00",
                "distance_m": "5.0",
                "avg_hr": "160",
                "max_hr": "299",
            },
        )
    )

    assert record.avg_hr == 160
    assert record.max_hr == 299
    assert [field for field, _ in record.hr_warnings] == ["max_hr"]


def test_normalization_bad_hr_does_not_raise_or_reject_row():
    service = NormalizationService()
    record = service.normalize(
        RawRecord(
            source_type="manual",
            source_record_id="hr-3",
            payload={
                "started_at": "2026-11-02 07:30:00",
                "activity_type": "跑步",
                "duration_s": "30:00",
                "distance_m": "5.0",
                "avg_hr": "inf",
                "max_hr": "160",
            },
        )
    )

    assert record.avg_hr is None
    assert record.max_hr == 160
    assert any(field == "avg_hr" for field, _ in record.hr_warnings)


def test_normalization_hr_fields_are_independent_for_multiple_values():
    service = NormalizationService()

    valid = service.normalize(
        RawRecord(
            source_type="manual",
            source_record_id="hr-4",
            payload={
                "started_at": "2026-11-02 07:30:00",
                "activity_type": "跑步",
                "duration_s": "30:00",
                "distance_m": "5.0",
                "avg_hr": "160",
                "max_hr": "180",
            },
        )
    )
    invalid = service.normalize(
        RawRecord(
            source_type="manual",
            source_record_id="hr-5",
            payload={
                "started_at": "2026-11-02 07:30:00",
                "activity_type": "跑步",
                "duration_s": "30:00",
                "distance_m": "5.0",
                "avg_hr": "299",
                "max_hr": "299",
            },
        )
    )

    assert valid.avg_hr == 160 and valid.max_hr == 180
    assert valid.hr_warnings == []
    assert invalid.avg_hr == 299 and invalid.max_hr == 299
    assert [field for field, _ in invalid.hr_warnings] == ["avg_hr", "max_hr"]


def test_hr_weight_uses_elapsed_duration_not_moving_duration(db, seeded_user):
    """Codex 冲突样例：A=600/300/180, B=600/NULL/120 → 150，不是 140。"""
    add_activity(
        db,
        started_at=datetime(2026, 11, 2, 0, 0, tzinfo=UTC),
        distance_m=1000,
        duration_s=600,
        moving_duration_s=300,
        avg_hr=180,
    )
    add_activity(
        db,
        started_at=datetime(2026, 11, 2, 1, 0, tzinfo=UTC),
        distance_m=3000,
        duration_s=600,
        moving_duration_s=None,
        avg_hr=120,
    )

    body = summary(db)

    assert body["total_distance_m"] == 4000.0
    assert body["activity_count"] == 2
    assert body["total_duration_s"] == 900  # 训练时长仍用移动时长 + 回退
    assert body["total_elapsed_s"] == 1200
    assert body["avg_pace_s_per_km"] == 300.0  # 1200s / 4km，和心率口径无关
    assert body["avg_hr"] == 150
    assert body["avg_hr_exact"] == 150.0
    assert body["hr_valid_duration_s"] == 1200
    assert body["hr_coverage"] == 1.0
    assert body["algorithm_version"] == "b1-v2"


def test_hr_weight_missing_activity_stays_in_coverage_denominator(db, seeded_user):
    add_activity(
        db,
        started_at=datetime(2026, 11, 2, 0, 0, tzinfo=UTC),
        duration_s=600,
        moving_duration_s=300,
        avg_hr=180,
    )
    add_activity(
        db,
        started_at=datetime(2026, 11, 2, 1, 0, tzinfo=UTC),
        duration_s=600,
        moving_duration_s=None,
        avg_hr=None,
    )

    body = summary(db)

    assert body["avg_hr"] == 180
    assert body["hr_valid_count"] == 1
    assert body["hr_valid_duration_s"] == 600
    assert body["hr_coverage"] == 0.5
    assert body["metric_status"]["hr"] == "partial"


def test_invalid_summary_hr_is_excluded_but_activity_still_counts(db, seeded_user):
    add_activity(db, duration_s=600, avg_hr=299)
    add_activity(
        db,
        started_at=datetime(2026, 11, 2, 1, 0, tzinfo=UTC),
        duration_s=600,
        avg_hr=150,
    )

    body = summary(db)

    assert body["activity_count"] == 2
    assert body["total_distance_m"] == 2000.0
    assert body["avg_hr"] == 150
    assert body["hr_valid_count"] == 1
    assert body["hr_valid_duration_s"] == 600
    assert body["hr_coverage"] == 0.5


def test_all_invalid_or_missing_hr_returns_no_data_not_zero(db, seeded_user):
    add_activity(db, duration_s=600, avg_hr=299)
    add_activity(
        db,
        started_at=datetime(2026, 11, 2, 1, 0, tzinfo=UTC),
        duration_s=600,
        avg_hr=None,
    )

    body = summary(db)

    assert body["avg_hr"] is None
    assert body["avg_hr_exact"] is None
    assert body["hr_coverage"] == 0.0
    assert body["metric_status"]["hr"] == "no_data"


def test_zero_duration_is_no_valid_duration_not_zero_coverage(db, seeded_user):
    add_activity(db, duration_s=0, distance_m=0, avg_hr=150)

    body = summary(db)

    assert body["activity_count"] == 1
    assert body["avg_hr"] is None
    assert body["hr_coverage"] is None
    assert body["metric_status"]["hr"] == "no_valid_duration"
    assert "NO_VALID_DURATION" in body["reason_codes"]


def test_historical_invalid_value_remains_readable_and_unchanged(db, seeded_user):
    invalid = add_activity(db, duration_s=600, avg_hr=299)
    add_activity(
        db,
        started_at=datetime(2026, 11, 2, 1, 0, tzinfo=UTC),
        duration_s=600,
        avg_hr=150,
    )

    body = summary(db)
    db.refresh(invalid)

    assert body["avg_hr"] == 150
    assert body["hr_coverage"] == 0.5
    assert invalid.avg_hr == 299


@pytest.mark.skipif(
    not os.environ.get("DATABASE_URL", "").startswith("sqlite"),
    reason="SQLite SMALLINT 列的历史 REAL 存储回归",
)
def test_hr_p1_sqlite_real_history_is_excluded_without_changing_storage(client, db, seeded_user, second_user):
    historical = add_activity(db, duration_s=600)
    history_id = historical.id
    db.execute(text("UPDATE activities SET avg_hr = :hr WHERE id = :id"), {"hr": 240.1, "id": history_id})
    db.commit()
    add_activity(db, duration_s=600, avg_hr=150)
    add_activity(db, user_id=2, duration_s=600, avg_hr=200)
    add_activity(db, duration_s=600, avg_hr=210, simulated=True)
    add_activity(db, duration_s=600, avg_hr=220, deleted=True)

    for metric in ("summary", "volume"):
        response = client.get(f"/api/v1/analysis/{metric}", params=CUSTOM_RANGE)
        assert response.status_code == 200, response.text
        body = response.json()
        tool = get_tool_registry().execute("stats_compute", UserContext(1), metric=metric, **CUSTOM_RANGE)
        assert tool.ok is True, tool.error_message
        assert tool.data == body
        assert body["algorithm_version"] == "b1-v2"
        if metric == "summary":
            assert body["hr_valid_count"] == 1
            assert body["hr_valid_duration_s"] == 600
            result = body
        else:
            assert len(body["buckets"]) == 1
            result = body["buckets"][0]
        assert result["activity_count"] == 2
        assert result["total_elapsed_s"] == 1200
        assert result["avg_hr"] == 150
        assert result["avg_hr_exact"] == 150.0
        assert result["hr_coverage"] == 0.5

    value, storage_type = db.execute(
        text("SELECT avg_hr, typeof(avg_hr) FROM activities WHERE id = :id"), {"id": history_id}
    ).one()
    assert (value, storage_type) == (240.1, "real")


def test_hr_scope_excludes_other_user_simulated_and_soft_deleted(db, seeded_user, second_user):
    add_activity(db, user_id=1, duration_s=600, avg_hr=150)
    add_activity(db, user_id=2, started_at=datetime(2026, 11, 2, 0, 0, tzinfo=UTC), duration_s=600, avg_hr=200)
    add_activity(db, user_id=1, started_at=datetime(2026, 11, 2, 1, 0, tzinfo=UTC), duration_s=600, avg_hr=200, simulated=True)
    add_activity(db, user_id=1, started_at=datetime(2026, 11, 2, 2, 0, tzinfo=UTC), duration_s=600, avg_hr=200, deleted=True)

    body = summary(db)

    assert body["activity_count"] == 1
    assert body["avg_hr"] == 150
    assert body["hr_coverage"] == 1.0


def test_api_and_tool_share_hr_result(client, db, seeded_user):
    add_activity(db, duration_s=600, moving_duration_s=300, avg_hr=180)
    add_activity(
        db,
        started_at=datetime(2026, 11, 2, 1, 0, tzinfo=UTC),
        duration_s=600,
        avg_hr=120,
    )

    api_body = client.get("/api/v1/analysis/summary", params=CUSTOM_RANGE).json()
    result = get_tool_registry().execute(
        "stats_compute",
        UserContext(user_id=1),
        metric="summary",
        **CUSTOM_RANGE,
    )

    assert result.ok is True, result.error_message
    assert result.data == api_body
    assert api_body["avg_hr"] == 150


def test_api_and_tool_share_invalid_hr_result(client, db, seeded_user):
    add_activity(db, duration_s=600, avg_hr=299)
    add_activity(
        db,
        started_at=datetime(2026, 11, 2, 1, 0, tzinfo=UTC),
        duration_s=600,
        avg_hr=150,
    )

    api_body = client.get("/api/v1/analysis/summary", params=CUSTOM_RANGE).json()
    result = get_tool_registry().execute(
        "stats_compute",
        UserContext(user_id=1),
        metric="summary",
        **CUSTOM_RANGE,
    )

    assert result.ok is True, result.error_message
    assert result.data == api_body
    assert api_body["avg_hr"] == 150
    assert api_body["hr_coverage"] == 0.5


def test_manual_activity_hr_boundaries_and_field_errors(client, seeded_user):
    base = {
        "activity_type": "running",
        "started_at": "2026-11-02T07:30:00+08:00",
        "duration_s": 600,
        "distance_m": 1000,
    }

    for field in ("avg_hr", "max_hr"):
        for value in (HR_MIN_BPM, HR_MAX_BPM):
            response = client.post("/api/v1/activities", json={**base, field: value})
            assert response.status_code == 201, response.text
            assert response.json()[field] == value

        for value in (HR_MIN_BPM - 1, HR_MAX_BPM + 1):
            response = client.post("/api/v1/activities", json={**base, field: value})
            assert response.status_code == 422, response.text
            detail = response.json()["detail"]
            assert any(field in error["loc"] for error in detail), detail


def test_manual_patch_rejects_out_of_range_without_changing_existing_value(client, seeded_user):
    created = client.post(
        "/api/v1/activities",
        json={
            "activity_type": "running",
            "started_at": "2026-11-02T07:30:00+08:00",
            "duration_s": 600,
            "distance_m": 1000,
            "avg_hr": 150,
        },
    )
    assert created.status_code == 201, created.text
    activity_id = created.json()["id"]

    response = client.patch(f"/api/v1/activities/{activity_id}", json={"avg_hr": 241})

    assert response.status_code == 422
    assert any("avg_hr" in error["loc"] for error in response.json()["detail"])
    assert client.get(f"/api/v1/activities/{activity_id}").json()["avg_hr"] == 150


def test_pydantic_manual_schema_enforces_hr_range():
    base = {
        "activity_type": "running",
        "started_at": "2026-11-02T07:30:00+08:00",
        "duration_s": 600,
        "distance_m": 1000,
    }
    assert ActivityCreate(**base, avg_hr=30).avg_hr == 30
    assert ActivityCreate(**base, max_hr=240).max_hr == 240
    assert ActivityPatch(avg_hr=30).avg_hr == 30
    assert ActivityPatch(max_hr=240).max_hr == 240
    with pytest.raises(ValidationError):
        ActivityCreate(**base, avg_hr=29)
    with pytest.raises(ValidationError):
        ActivityPatch(avg_hr=241)
    with pytest.raises(ValidationError):
        ActivityPatch(max_hr=241)
