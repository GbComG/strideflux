"""B0/B1：共享统计首片（公式、边界、隔离、API/Tool 同源）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.core.context import UserContext
from app.models.activity import Activity, ActivitySource
from app.models.user import UserProfile
from app.services.analysis import get_analysis_service
from app.tools.registry import get_tool_registry

SHANGHAI = "+08:00"
CUSTOM_RANGE = {
    "range": "custom",
    "start": "2026-11-02T00:00:00+08:00",
    "end": "2026-11-09T00:00:00+08:00",
    # 固定 as_of，保证 API 与 Tool 两次独立调用比较的是同一请求时点。
    "as_of": "2026-11-08T12:00:00+08:00",
}


def _utc_naive(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def add_activity(
    db,
    *,
    user_id: int = 1,
    started_at: datetime,
    distance_m: int = 1000,
    duration_s: int = 300,
    moving_duration_s: int | None = None,
    avg_hr: int | None = None,
    activity_type: str = "running",
    simulated: bool = False,
    deleted: bool = False,
):
    activity = Activity(
        user_id=user_id,
        activity_type=activity_type,
        started_at=_utc_naive(started_at),
        tz_offset_min=480,
        duration_s=duration_s,
        moving_duration_s=moving_duration_s,
        distance_m=Decimal(str(distance_m)),
        avg_hr=avg_hr,
        is_simulated=1 if simulated else 0,
        is_manual_edited=0,
        deleted_at=datetime(2026, 11, 10, 0, 0, 0) if deleted else None,
    )
    db.add(activity)
    db.commit()
    return activity


def add_source(db, activity, source_record_id: str):
    source = ActivitySource(
        activity_id=activity.id,
        user_id=activity.user_id,
        source_type="manual",
        source_record_id=source_record_id,
        started_at=activity.started_at,
    )
    db.add(source)
    db.commit()
    return source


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


def seed_ab(db):
    """验收样例：A=1km/300s/150bpm；B=3km/1200s/无心率。"""
    a = add_activity(
        db,
        started_at=datetime(2026, 11, 2, 0, 0, tzinfo=UTC),
        distance_m=1000,
        duration_s=300,
        avg_hr=150,
    )
    b = add_activity(
        db,
        started_at=datetime(2026, 11, 2, 1, 0, tzinfo=UTC),
        distance_m=3000,
        duration_s=1200,
        avg_hr=None,
    )
    return a, b


def test_formula_contract_and_legacy_fields(db, seeded_user):
    seed_ab(db)

    body = summary(db)

    assert body["total_distance_m"] == 4000.0
    assert body["activity_count"] == 2
    assert body["sample_size"] == 2
    assert body["total_duration_s"] == 1500
    assert body["total_elapsed_s"] == 1500
    assert body["duration_used_moving_count"] == 0
    assert body["duration_fallback_count"] == 2
    assert body["avg_pace_s_per_km"] == 375.0
    assert body["avg_pace_method"] == "weighted"
    assert body["avg_hr"] == 150
    assert body["avg_hr_exact"] == 150.0
    assert body["hr_valid_count"] == 1
    assert body["hr_valid_duration_s"] == 300
    assert body["hr_coverage"] == 0.2
    assert body["metric_status"]["hr"] == "partial"
    assert body["status"] == "partial"
    assert body["range"] == "custom"
    assert body["algorithm_version"] == "b1-v2"
    assert body["metric_definition_ref"] == "02 §9"


def test_moving_duration_is_used_with_fallback_counts(db, seeded_user):
    a, _b = seed_ab(db)
    a.moving_duration_s = 280
    db.commit()

    body = summary(db)

    assert body["total_duration_s"] == 1480  # 280 + 1200
    assert body["duration_used_moving_count"] == 1
    assert body["duration_fallback_count"] == 1
    # 配速仍按总耗时，不按移动时长
    assert body["avg_pace_s_per_km"] == 375.0


def test_period_is_half_open_and_activity_outside_is_excluded(db, seeded_user):
    add_activity(db, started_at=datetime(2026, 11, 2, 0, 0, tzinfo=UTC), distance_m=1000)
    add_activity(db, started_at=datetime(2026, 11, 9, 0, 0, tzinfo=UTC), distance_m=3000)

    body = summary(db)

    assert body["activity_count"] == 1
    assert body["total_distance_m"] == 1000.0


def test_simulated_excluded_by_default_and_optional(db, seeded_user):
    seed_ab(db)
    seed_ab_row = db.query(Activity).order_by(Activity.id.desc()).first()
    seed_ab_row.is_simulated = 1
    db.commit()

    assert summary(db)["activity_count"] == 1
    assert summary(db, include_simulated=True)["activity_count"] == 2


def test_soft_deleted_activity_is_always_excluded(db, seeded_user):
    seed_ab(db)
    newest = db.query(Activity).order_by(Activity.id.desc()).first()
    newest.deleted_at = datetime(2026, 11, 10, 0, 0, 0)
    db.commit()

    assert summary(db)["activity_count"] == 1
    assert summary(db, include_simulated=True)["activity_count"] == 1


def test_other_user_is_never_counted(db, seeded_user, second_user):
    seed_ab(db)
    newest = db.query(Activity).order_by(Activity.id.desc()).first()
    newest.user_id = 2
    db.commit()

    assert summary(db)["activity_count"] == 1
    body = get_analysis_service().summary(
        2, db, range_key="custom", start=CUSTOM_RANGE["start"], end=CUSTOM_RANGE["end"]
    )
    assert body["activity_count"] == 1
    assert body["total_distance_m"] == 3000.0


def test_duplicate_sources_do_not_duplicate_activities(db, seeded_user):
    a, b = seed_ab(db)
    add_source(db, a, "manual-a-1")
    add_source(db, a, "manual-a-2")
    add_source(db, b, "manual-b-1")

    body = summary(db)

    assert body["activity_count"] == 2
    assert body["total_distance_m"] == 4000.0


def test_iso_week_crosses_year_boundary(db, seeded_user):
    # 2025-12-28 是周日（2025-W52）；2025-12-29 是周一（2026-W01）。
    add_activity(db, started_at=datetime(2025, 12, 28, 9, 0, tzinfo=UTC), distance_m=500)
    add_activity(db, started_at=datetime(2025, 12, 29, 1, 0, tzinfo=UTC), distance_m=1000)

    body = get_analysis_service().summary(
        1,
        db,
        range_key="week",
        as_of="2025-12-30T12:00:00+08:00",
    )
    volume = get_analysis_service().volume(
        1,
        db,
        range_key="week",
        as_of="2025-12-30T12:00:00+08:00",
        group_by="week",
    )

    assert body["activity_count"] == 1
    assert body["total_distance_m"] == 1000.0
    assert body["range_start_local"].startswith("2025-12-29T00:00:00+08:00")
    assert body["partial_period"] is True
    assert volume["buckets"][0]["bucket"] == "2026-W01"
    assert volume["buckets"][0]["activity_count"] == 1


def test_dst_boundary_uses_iana_timezone(db, seeded_user):
    db.add(UserProfile(user_id=1, timezone="America/New_York"))
    db.commit()
    add_activity(db, started_at=datetime(2026, 3, 8, 12, 0, tzinfo=UTC), distance_m=1000)
    add_activity(db, started_at=datetime(2026, 3, 7, 4, 30, tzinfo=UTC), distance_m=3000)

    body = get_analysis_service().summary(
        1,
        db,
        range_key="custom",
        start="2026-03-07T00:00:00-05:00",
        end="2026-03-09T00:00:00-04:00",
    )

    assert body["timezone"] == "America/New_York"
    assert body["activity_count"] == 1
    assert body["total_distance_m"] == 1000.0
    start_utc = datetime.fromisoformat(body["range_start"])
    end_utc = datetime.fromisoformat(body["range_end"])
    assert start_utc == datetime(2026, 3, 7, 5, 0, tzinfo=UTC)
    assert end_utc == datetime(2026, 3, 9, 4, 0, tzinfo=UTC)
    assert end_utc - start_utc == timedelta(hours=47)  # 夏令时切换日不是 48 小时


def test_more_than_one_page_is_counted_in_full(db, seeded_user):
    for day in range(1, 26):
        add_activity(
            db,
            started_at=datetime(2026, 11, day, 0, 0, tzinfo=UTC),
            distance_m=1000,
            duration_s=300,
        )

    body = summary(
        db,
        start="2026-10-31T00:00:00+08:00",
        end="2026-11-26T00:00:00+08:00",
    )

    assert body["activity_count"] == 25
    assert body["total_distance_m"] == 25000.0
    assert body["total_duration_s"] == 7500


def test_no_activities_is_distinct_from_zero_data(db, seeded_user):
    body = summary(db)

    assert body["activity_count"] == 0
    assert body["total_distance_m"] == 0.0
    assert body["avg_pace_s_per_km"] is None
    assert body["avg_hr"] is None
    assert body["avg_hr_exact"] is None
    assert body["hr_coverage"] is None
    assert body["metric_status"]["hr"] == "no_activities"
    assert body["status"] == "no_activities"


def test_all_activities_without_hr_returns_null_not_zero(db, seeded_user):
    add_activity(db, started_at=datetime(2026, 11, 2, 0, 0, tzinfo=UTC), distance_m=1000)
    add_activity(db, started_at=datetime(2026, 11, 2, 1, 0, tzinfo=UTC), distance_m=3000, duration_s=1200)

    body = summary(db)

    assert body["avg_hr"] is None
    assert body["avg_hr_exact"] is None
    assert body["hr_coverage"] == 0.0
    assert body["metric_status"]["hr"] == "no_data"
    assert body["status"] == "partial"


def test_api_and_tool_return_same_business_result(client, db, seeded_user):
    seed_ab(db)

    response = client.get("/api/v1/analysis/summary", params=CUSTOM_RANGE)
    assert response.status_code == 200, response.text
    api_body = response.json()

    result = get_tool_registry().execute(
        "stats_compute",
        UserContext(user_id=1),
        metric="summary",
        **CUSTOM_RANGE,
    )
    assert result.ok is True, result.error_message
    assert result.data == api_body


@pytest.mark.parametrize(
    "scenario",
    ["base", "simulated", "soft_deleted", "other_user", "next_week", "no_hr", "no_activities", "duplicate_source"],
)
def test_api_and_tool_parity_matrix(client, db, seeded_user, second_user, scenario):
    """同一批活动、同一 as_of 下，HTTP 与 Tool 的业务结果必须逐字段一致。"""
    if scenario != "no_activities":
        seed_ab(db)
        newest = db.query(Activity).order_by(Activity.id.desc()).first()
        if scenario == "simulated":
            newest.is_simulated = 1
        elif scenario == "soft_deleted":
            newest.deleted_at = datetime(2026, 11, 10, 0, 0, 0)
        elif scenario == "other_user":
            newest.user_id = 2
        elif scenario == "next_week":
            newest.started_at = datetime(2026, 11, 10, 1, 0, tzinfo=UTC).replace(tzinfo=None)
        elif scenario == "duplicate_source":
            add_source(db, newest, "manual-dup-1")
            add_source(db, newest, "manual-dup-2")
        # no_hr 与 base 数据相同：B 本来就没有 avg_hr；这里保留独立场景名以固定验收矩阵。
        db.commit()

    api_body = client.get("/api/v1/analysis/summary", params=CUSTOM_RANGE).json()
    result = get_tool_registry().execute(
        "stats_compute",
        UserContext(user_id=1),
        metric="summary",
        **CUSTOM_RANGE,
    )

    assert result.ok is True, result.error_message
    assert result.data == api_body


def test_volume_api_and_tool_return_same_business_result(client, db, seeded_user):
    seed_ab(db)

    api_body = client.get(
        "/api/v1/analysis/volume", params={**CUSTOM_RANGE, "group_by": "week"}
    ).json()
    result = get_tool_registry().execute(
        "stats_compute",
        UserContext(user_id=1),
        metric="volume",
        **CUSTOM_RANGE,
    )

    assert result.ok is True, result.error_message
    assert result.data == api_body


def test_tool_respects_user_scope(db, seeded_user, second_user):
    seed_ab(db)

    result = get_tool_registry().execute(
        "stats_compute",
        UserContext(user_id=2),
        metric="summary",
        **CUSTOM_RANGE,
    )

    assert result.ok is True, result.error_message
    assert result.data["activity_count"] == 0
    assert result.data["status"] == "no_activities"


def test_tool_rejects_bad_metric_and_unknown_reserved_field(db, seeded_user):
    registry = get_tool_registry()

    bad_metric = registry.execute("stats_compute", UserContext(1), metric="sql")
    reserved = registry.execute("stats_compute", UserContext(1), metric="summary", user_id=2)

    assert bad_metric.error_code == "VALIDATION_ERROR"
    assert reserved.error_code == "VALIDATION_ERROR"


def test_volume_reuses_the_same_aggregation(db, seeded_user):
    seed_ab(db)

    summary_body = summary(db)
    volume_body = get_analysis_service().volume(
        1, db, range_key="custom", start=CUSTOM_RANGE["start"], end=CUSTOM_RANGE["end"], group_by="week"
    )

    assert len(volume_body["buckets"]) == 1
    bucket = volume_body["buckets"][0]
    assert bucket["activity_count"] == summary_body["activity_count"]
    assert bucket["total_distance_m"] == summary_body["total_distance_m"]
    assert bucket["total_duration_s"] == summary_body["total_duration_s"]
    assert bucket["avg_pace_s_per_km"] == summary_body["avg_pace_s_per_km"]
    assert bucket["hr_coverage"] == summary_body["hr_coverage"]


def test_invalid_custom_range_is_rejected(client, seeded_user):
    missing_end = client.get(
        "/api/v1/analysis/summary",
        params={"range": "custom", "start": "2026-11-02T00:00:00+08:00"},
    )
    naive = client.get(
        "/api/v1/analysis/summary",
        params={"range": "custom", "start": "2026-11-02T00:00:00", "end": "2026-11-09T00:00:00"},
    )

    assert missing_end.status_code == 422
    assert missing_end.json()["code"] == "VALIDATION_ERROR"
    assert naive.status_code == 422
    assert naive.json()["code"] == "VALIDATION_ERROR"
