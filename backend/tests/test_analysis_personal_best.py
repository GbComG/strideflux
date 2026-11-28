"""个人最佳（PB v1）口径与端点测试。

覆盖：活动实测、超出容差、连续分段、分段不可信、参考估算、模拟/软删/跨用户/
非跑步排除、全历史与周期范围、参数校验与空库行为。
"""

from datetime import datetime

from app.models.activity import Activity, ActivityLap


def _activity(db, *, user_id=1, distance=5000, duration=1200, started_at=datetime(2026, 11, 1),
              kind="running", simulated=False, deleted=False, title=None):
    activity = Activity(
        user_id=user_id, activity_type=kind, distance_m=distance, duration_s=duration,
        started_at=started_at, is_simulated=simulated, deleted_at=started_at if deleted else None,
        title=title,
    )
    db.add(activity)
    db.flush()
    return activity


def _laps(db, activity, splits):
    for index, (distance, duration) in enumerate(splits, start=1):
        db.add(ActivityLap(activity_id=activity.id, lap_index=index,
                           distance_m=distance, duration_s=duration))
    db.flush()


def _item(body, key):
    return next(item for item in body["items"] if item["distance_key"] == key)


def test_activity_total_is_measured_for_all_standard_distances(client, db, seeded_user):
    _activity(db, distance=5000, duration=1200, started_at=datetime(2026, 11, 3))
    _activity(db, distance=10000, duration=2460, started_at=datetime(2026, 11, 2))
    _activity(db, distance=21097.5, duration=5400, started_at=datetime(2026, 11, 1))
    _activity(db, distance=42195, duration=11100, started_at=datetime(2026, 10, 1))
    db.commit()

    body = client.get("/api/v1/analysis/personal-best").json()
    assert body["scope"] == "all", body
    assert body["distance_def_version"] == "pb-distance-v1"
    assert body["algorithm_version"] == "pb-v1"
    assert body["sample_size"] == 4
    expected = {"5k": 1200.0, "10k": 2460.0, "half": 5400.0, "full": 11100.0}
    for key, time_s in expected.items():
        item = _item(body, key)
        assert item["status"] == "available"
        best = item["best"]
        assert best["basis"] == "activity_total"
        assert best["precision"] == "exact"
        assert best["time_s"] == time_s
        assert best["overshoot_m"] == 0
        assert best["duration_source"] == "elapsed"
        assert best["pace_s_per_km"] > 0
        assert item["best_estimate"]["basis"] == "average_pace_scaled"


def test_tolerance_boundary_and_estimate_only(client, db, seeded_user):
    _activity(db, distance=5010, duration=1205, started_at=datetime(2026, 11, 1))
    _activity(db, distance=5100, duration=1200, started_at=datetime(2026, 11, 2))
    db.commit()

    body = client.get("/api/v1/analysis/personal-best").json()
    item = _item(body, "5k")
    assert item["status"] == "available"
    assert item["best"]["basis"] == "activity_total"
    assert item["best"]["precision"] == "measured"
    assert item["best"]["overshoot_m"] == 10
    # 5100 m 超出 100 m 容差：只能作为参考估算，且不得进入 best。
    assert item["best_estimate"]["time_s"] == 1176.5
    assert item["best_estimate"]["precision"] == "estimate"
    assert item["measured_candidates"] == 1
    assert item["estimate_candidates"] == 2


test_tolerance_boundary_and_estimate_only.__doc__ = "5010 m 在 10 m 容差内记为 measured；5100 m 仅作估算。"


def test_lap_segment_beats_activity_average(client, db, seeded_user):
    activity = _activity(db, distance=10000, duration=3000, started_at=datetime(2026, 11, 1))
    _laps(db, activity, [(1000, 280)] * 5 + [(1000, 300)] * 3 + [(1000, 340), (1000, 360)])
    db.commit()

    body = client.get("/api/v1/analysis/personal-best").json()
    five = _item(body, "5k")
    assert five["status"] == "available"
    assert five["best"]["basis"] == "lap_segment"
    assert five["best"]["time_s"] == 1400.0
    assert five["best"]["lap_index_start"] == 1
    assert five["best"]["lap_index_end"] == 5
    assert five["best"]["overshoot_m"] == 0
    # 活动均速折算为 1500 s，比分段实测慢，不能取代实测成绩。
    assert five["best_estimate"]["time_s"] == 1500.0
    # 1 km 分段上共有 6 个 5 km 滑动窗口（1–5 … 6–10），最快仍是前 5 个分段。
    assert five["measured_candidates"] == 6

    ten = _item(body, "10k")
    assert ten["best"]["time_s"] == 3000.0
    assert ten["best"]["precision"] == "exact"


def test_incomplete_laps_are_ignored(client, db, seeded_user):
    activity = _activity(db, distance=10000, duration=3000, started_at=datetime(2026, 11, 1))
    _laps(db, activity, [(1000, 280)] * 5)
    db.commit()

    body = client.get("/api/v1/analysis/personal-best").json()
    item = _item(body, "5k")
    assert item["status"] == "estimated_only"
    assert item["best"] is None
    assert item["reason_codes"] == ["NO_MEASURED_RESULT"]
    assert item["measured_candidates"] == 0


def test_estimate_only_and_no_data(client, db, seeded_user):
    _activity(db, distance=15000, duration=4500, started_at=datetime(2026, 11, 1))
    db.commit()

    body = client.get("/api/v1/analysis/personal-best").json()
    five = _item(body, "5k")
    assert five["status"] == "estimated_only"
    assert five["best_estimate"]["time_s"] == 1500.0
    assert five["best_estimate"]["basis"] == "average_pace_scaled"
    assert five["best_estimate"]["activity_id"] is not None
    assert _item(body, "half")["status"] == "no_data"
    assert _item(body, "half")["reason_codes"] == ["NO_DATA"]


def test_empty_database_reports_no_data_without_fabrication(client, db, seeded_user):
    body = client.get("/api/v1/analysis/personal-best", params={"as_of": "2026-11-25T00:00:00Z"}).json()
    assert body["sample_size"] == 0
    assert body["range_start"] == body["range_end"] == "2026-11-25T00:00:00+00:00"
    assert all(item["status"] == "no_data" and item["best"] is None and item["best_estimate"] is None
               for item in body["items"])


def test_excludes_simulated_deleted_other_user_and_non_running(client, db, seeded_user, second_user):
    _activity(db, distance=5000, duration=1200, simulated=True)
    _activity(db, distance=5000, duration=1210, deleted=True)
    _activity(db, distance=5000, duration=1190, user_id=second_user.id)
    _activity(db, distance=5000, duration=1180, kind="cycling")
    db.commit()

    body = client.get("/api/v1/analysis/personal-best").json()
    assert body["sample_size"] == 0
    assert _item(body, "5k")["status"] == "no_data"

    body = client.get("/api/v1/analysis/personal-best", params={"include_simulated": True}).json()
    five = _item(body, "5k")
    assert five["status"] == "available"
    assert five["best"]["time_s"] == 1200.0
    assert body["includes_simulated"] is True


def test_all_scope_keeps_history_and_range_scope_filters(client, db, seeded_user):
    _activity(db, distance=5000, duration=1200, started_at=datetime(2025, 3, 1))
    _activity(db, distance=5000, duration=1320, started_at=datetime(2026, 5, 1))
    db.commit()

    all_time = client.get("/api/v1/analysis/personal-best").json()
    assert _item(all_time, "5k")["best"]["time_s"] == 1200.0
    ranged = client.get("/api/v1/analysis/personal-best",
                        params={"scope": "range", "range": "year", "as_of": "2026-11-25T12:00:00Z"}).json()
    assert ranged["scope"] == "range"
    assert _item(ranged, "5k")["best"]["time_s"] == 1320.0


def test_rejects_custom_bounds_in_all_scope_and_invalid_values(client, db, seeded_user):
    response = client.get("/api/v1/analysis/personal-best",
                          params={"start": "2026-01-01T00:00:00Z", "end": "2026-02-01T00:00:00Z"})
    assert response.status_code == 422, response.text
    assert client.get("/api/v1/analysis/personal-best", params={"scope": "week"}).status_code == 422
    assert client.get("/api/v1/analysis/personal-best",
                      params={"scope": "range", "range": "custom"}).status_code == 422


def test_faster_measured_result_wins_and_overshoot_is_reported(client, db, seeded_user):
    _activity(db, distance=5002, duration=1200, started_at=datetime(2026, 11, 2))
    _activity(db, distance=5005, duration=1199, started_at=datetime(2026, 11, 1))
    db.commit()

    item = _item(client.get("/api/v1/analysis/personal-best").json(), "5k")
    assert item["best"]["time_s"] == 1199.0
    assert item["best"]["overshoot_m"] == 5
    assert item["best"]["precision"] == "measured"
