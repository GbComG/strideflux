"""Agent 只读工具：真实库字段、跨用户隔离、最近 N 次口径。"""

from __future__ import annotations

from datetime import datetime

from app.core.context import UserContext
from app.tools.registry import get_tool_registry


def _seed(db, *, user_id: int = 1) -> list:
    from app.models.activity import Activity, ActivityLap, ActivitySource

    rows = []
    for index in range(3):
        activity = Activity(
            user_id=user_id,
            activity_type="running",
            started_at=datetime(2026, 11, 1 + index, 7, 0, 0),
            duration_s=1800 + index * 100,
            distance_m=5000,
            moving_duration_s=None,
            avg_pace_s_per_km=360.0 - index * 10,
            avg_hr=150 + index,
            max_hr=170 + index,
            title=f"run-{index}",
            is_simulated=0,
            is_manual_edited=0,
        )
        db.add(activity)
        rows.append(activity)
    db.commit()

    first = rows[0]
    db.add(
        ActivitySource(
            activity_id=first.id,
            user_id=user_id,
            source_type="manual",
            source_record_id="manual-seed-1",
            source_name="手动录入",
            started_at=first.started_at,
            fetched_at=first.started_at,
        )
    )
    db.add(
        ActivityLap(
            activity_id=first.id,
            lap_index=1,
            distance_m=1000,
            duration_s=360,
            avg_hr=152,
        )
    )
    db.commit()
    return rows


def test_activity_detail_returns_real_database_fields(db, seeded_user):
    rows = _seed(db)
    result = get_tool_registry().execute(
        "activity_detail", UserContext(user_id=1), activity_id=rows[0].id
    )

    assert result.ok is True, result.error_message
    data = result.data
    assert data["id"] == rows[0].id
    assert data["activity_type"] == "running"
    assert data["duration_s"] == 1800
    assert data["distance_m"] == 5000.0
    assert data["distance_km"] == 5.0
    assert data["avg_hr"] == 150
    assert data["max_hr"] == 170
    assert data["sources"] == [{"source_type": "manual", "source_name": "手动录入"}]
    assert data["laps"][0]["lap_index"] == 1
    assert "avg_hr" in data["available_fields"]
    assert "calories" in data["missing_fields"]
    assert data["meta"]["data_source"] == "database"


def test_activity_detail_is_user_scoped(db, seeded_user, second_user):
    rows = _seed(db)
    result = get_tool_registry().execute(
        "activity_detail", UserContext(user_id=2), activity_id=rows[0].id
    )

    assert result.ok is False
    assert result.error_code == "NOT_FOUND"
    assert result.data is None


def test_activity_query_exposes_pace_and_recent_order(db, seeded_user):
    _seed(db)
    result = get_tool_registry().execute(
        "activities_query", UserContext(user_id=1), activity_type="running", page_size=2
    )

    assert result.ok is True, result.error_message
    assert result.data["total"] == 3
    assert result.data["order"] == "started_at desc"
    items = result.data["items"]
    assert [item["title"] for item in items] == ["run-2", "run-1"]
    assert items[0]["avg_pace_s_per_km"] == 340.0
    assert items[0]["distance_km"] == 5.0
    assert items[0]["started_at"].endswith("Z")


def test_summary_limit_takes_latest_n_with_same_aggregation(db, seeded_user):
    _seed(db)
    common = {
        "metric": "summary",
        "range": "custom",
        "start": "2026-11-01T00:00:00Z",
        "end": "2026-11-05T00:00:00Z",
    }
    full = get_tool_registry().execute("stats_compute", UserContext(user_id=1), **common)
    limited = get_tool_registry().execute("stats_compute", UserContext(user_id=1), limit=2, **common)

    assert full.ok and limited.ok
    assert full.data["activity_count"] == 3
    assert limited.data["activity_count"] == 2
    assert limited.data["applied_activity_limit"] == 2
    # 最近两次：2000s/5km 与 1900s/5km -> 加权配速 390 s/km
    assert limited.data["avg_pace_s_per_km"] == 390.0
    # 与手工 SQL 口径一致：总距离与总时长只取最近两条。
    assert limited.data["total_distance_m"] == 10000.0
    assert limited.data["total_duration_s"] == 3900


def test_activity_detail_rejects_unknown_fields(db, seeded_user):
    result = get_tool_registry().execute(
        "activity_detail", UserContext(user_id=1), activity_id=1, user_id=2
    )
    assert result.ok is False
    assert result.error_code == "VALIDATION_ERROR"
