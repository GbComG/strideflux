"""B2 分析端点：配速 / 心率 / 心率区间 / 训练结构。

口径要求：所有数字来自 AnalysisService（与 summary/volume 同源），
心率区间是“活动级摘要”分布，不是采样级停留时间。
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from app.models.activity import Activity
from app.models.user import UserProfile

RANGE = {
    "range": "custom",
    "start": "2026-11-01T00:00:00+08:00",
    "end": "2026-12-01T00:00:00+08:00",
    "as_of": "2026-11-30T12:00:00+08:00",
}


def _add(db, *, day: int, distance_m: int, duration_s: int, avg_hr: int | None, activity_type: str = "running"):
    started = datetime(2026, 11, day, 7, 0, tzinfo=UTC)
    activity = Activity(
        user_id=1,
        activity_type=activity_type,
        started_at=started.replace(tzinfo=None),
        tz_offset_min=480,
        duration_s=duration_s,
        distance_m=Decimal(str(distance_m)),
        avg_hr=avg_hr,
        is_simulated=0,
        is_manual_edited=0,
    )
    db.add(activity)
    db.commit()
    return activity


def test_pace_series_buckets_by_week(client, db, seeded_user):
    _add(db, day=2, distance_m=10000, duration_s=3600, avg_hr=150)
    _add(db, day=4, distance_m=5000, duration_s=1800, avg_hr=150)
    response = client.get("/api/v1/analysis/pace", params={**RANGE, "group_by": "week"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sample_size"] == 2
    assert len(body["points"]) == 1
    point = body["points"][0]
    assert point["activity_count"] == 2
    assert point["total_distance_m"] == 15000.0
    assert point["avg_pace_s_per_km"] == 360.0  # 5400s / 15km


def test_hr_series_weights_by_duration(client, db, seeded_user):
    _add(db, day=2, distance_m=10000, duration_s=3600, avg_hr=140)
    _add(db, day=3, distance_m=5000, duration_s=1800, avg_hr=170)
    response = client.get("/api/v1/analysis/hr", params={**RANGE, "group_by": "week"})
    assert response.status_code == 200, response.text
    body = response.json()
    point = body["points"][0]
    # (140*3600 + 170*1800) / 5400 = 150
    assert point["avg_hr"] == 150
    assert point["avg_hr_exact"] == 150.0
    assert point["hr_coverage"] == 1.0


def test_hr_zones_distribution_uses_profile_baseline(client, db, seeded_user):
    # HRR：hr_max=200、hr_rest=50 → 储备 150；Z2=140–155、Z4=170–185（五区间 50–100%）。
    db.add(UserProfile(user_id=1, hr_max=200, hr_rest=50, hr_zone_model="karvonen"))
    db.commit()
    _add(db, day=2, distance_m=10000, duration_s=3600, avg_hr=145)  # Z2 (140–155)
    _add(db, day=3, distance_m=5000, duration_s=1800, avg_hr=175)  # Z4 (170–185)
    _add(db, day=4, distance_m=5000, duration_s=1800, avg_hr=None)  # 无心率摘要
    response = client.get("/api/v1/analysis/hr-zones", params=RANGE)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["model"] == "karvonen"
    assert body["sample_size"] == 2
    assert body["activity_count"] == 3
    zones = {zone["zone"]: zone for zone in body["zones"]}
    assert zones["Z2"]["seconds"] == 3600
    assert zones["Z4"]["seconds"] == 1800
    assert zones["Z2"]["percent"] == 66.67
    assert zones["Z4"]["percent"] == 33.33
    assert body["unclassified_seconds"] == 1800


def test_hr_zones_requires_baseline(client, db, seeded_user):
    response = client.get("/api/v1/analysis/hr-zones", params=RANGE)
    assert response.status_code == 409
    assert response.json()["code"] == "CONFLICT"
    assert "身体指标" in response.json()["message"]


def test_structure_groups_by_activity_type(client, db, seeded_user):
    _add(db, day=2, distance_m=10000, duration_s=3600, avg_hr=150, activity_type="running")
    _add(db, day=3, distance_m=5000, duration_s=1500, avg_hr=150, activity_type="trail_running")
    response = client.get("/api/v1/analysis/structure", params=RANGE)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sample_size"] == 2
    items = {item["activity_type"]: item for item in body["items"]}
    assert items["running"]["total_distance_m"] == 10000.0
    assert items["running"]["distance_share"] == 66.67
    assert items["trail_running"]["distance_share"] == 33.33
    assert round(sum(item["duration_share"] for item in body["items"]), 2) == 100.0


def test_pace_rejects_unknown_group_by(client, db, seeded_user):
    response = client.get("/api/v1/analysis/pace", params={**RANGE, "group_by": "hour"})
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
