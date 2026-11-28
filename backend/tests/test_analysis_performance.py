"""跑步能力与成绩预测测试（performance-v1）。

覆盖：无实测锚点不可计算、估算 PB 排除、Riegel 与全马保守指数、个人指数拟合、
实测/预测分离、近期 vs 之前窗口变化、跨用户/模拟/软删隔离、区间校验。
"""

from datetime import UTC, datetime

from app.models.activity import Activity

AS_OF = "2026-11-22T12:00:00+08:00"


def _add_activity(
    db,
    *,
    distance_m: float,
    duration_s: float,
    started_at: datetime,
    user_id: int = 1,
    is_simulated: int = 0,
    deleted_at: datetime | None = None,
    title: str = "synthetic performance",
):
    activity = Activity(
        user_id=user_id,
        activity_type="running",
        started_at=started_at,
        duration_s=int(duration_s),
        distance_m=distance_m,
        avg_hr=150,
        is_simulated=is_simulated,
        deleted_at=deleted_at,
        title=title,
    )
    db.add(activity)
    db.flush()
    return activity


def _get(client, **params):
    response = client.get(
        "/api/v1/analysis/performance",
        params={"range": "90d", "as_of": AS_OF, **params},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _targets(body):
    return {item["distance_key"]: item for item in body["targets"]}


def test_no_actual_pb_returns_no_anchor_and_excludes_estimate(client, db, seeded_user):
    _add_activity(
        db,
        distance_m=6000,
        duration_s=1800,
        started_at=datetime(2026, 10, 2, 8, tzinfo=UTC),
    )
    db.commit()

    body = _get(client)
    assert body["status"] == "no_anchor"
    assert body["reason_codes"] == ["NO_ACTUAL_PB"]
    assert "ESTIMATED_PB_EXCLUDED" in body["warnings"]
    assert body["summary"]["actual_anchor_count"] == 0
    assert body["summary"]["estimated_pb_excluded_count"] >= 1
    assert body["anchors"] == []
    assert all(item["status"] == "unavailable" for item in body["targets"])
    assert all(item["prediction"] is None for item in body["targets"])
    assert body["current_ability"]["available"] is False
    assert body["all_time_ability"]["available"] is False
    assert body["change"]["available"] is False
    assert body["model"]["source"] == "riegel_1.06"


def test_single_5k_anchor_predicts_other_distances_with_marathon_conservatism(
    client, db, seeded_user
):
    _add_activity(
        db,
        distance_m=5000,
        duration_s=1200,
        started_at=datetime(2026, 10, 2, 8, tzinfo=UTC),
    )
    db.commit()

    body = _get(client)
    targets = _targets(body)
    assert body["status"] == "ok"
    assert len(body["anchors"]) == 1
    assert targets["5k"]["status"] == "actual"
    assert targets["5k"]["actual"]["time_s"] == 1200
    assert targets["10k"]["status"] == "predicted"
    assert abs(targets["10k"]["prediction"]["time_s"] - 2500) <= 5
    assert targets["half"]["prediction"]["time_s"] > 5000
    assert targets["full"]["status"] == "predicted"
    assert targets["full"]["prediction"]["time_s"] > 12000
    assert "MARATHON_ENDURANCE_UNKNOWN" in targets["full"]["prediction"]["reason_codes"]
    assert "SINGLE_ANCHOR" in targets["10k"]["prediction"]["reason_codes"]
    assert targets["10k"]["prediction"]["confidence"] == "medium"
    assert targets["10k"]["prediction"]["lower_s"] < targets["10k"]["prediction"]["time_s"]
    assert targets["10k"]["prediction"]["upper_s"] > targets["10k"]["prediction"]["time_s"]
    assert body["current_ability"]["available"] is True
    assert body["current_ability"]["source"]["derived"] is False
    assert body["change"]["available"] is False
    assert body["training_context"]["used_in_prediction"] is False


def test_two_anchors_are_reported_separately_and_actual_beats_prediction(client, db, seeded_user):
    _add_activity(db, distance_m=5000, duration_s=1200, started_at=datetime(2026, 10, 2, 8, tzinfo=UTC))
    _add_activity(db, distance_m=10000, duration_s=2500, started_at=datetime(2026, 10, 10, 8, tzinfo=UTC))
    db.commit()

    body = _get(client)
    targets = _targets(body)
    for key in ("5k", "10k"):
        assert targets[key]["status"] == "actual"
        assert targets[key]["prediction"] is not None  # 反向校验，不覆盖 actual
        assert abs(targets[key]["model_minus_actual_pct"]) <= 1.0
    assert targets["half"]["status"] == "predicted"
    assert targets["half"]["prediction"]["anchor_count"] == 2
    assert targets["half"]["prediction"]["confidence"] == "medium"
    assert targets["full"]["prediction"]["confidence"] == "low"
    assert body["summary"]["actual_target_count"] == 2
    assert body["summary"]["predicted_target_count"] == 2


def test_three_or_more_actual_pbs_use_personal_fitted_exponent(client, db, seeded_user):
    rows = [
        (5000, 1200, datetime(2026, 9, 1, 8, tzinfo=UTC)),
        (10000, 2500, datetime(2026, 9, 15, 8, tzinfo=UTC)),
        (21097.5, 5510, datetime(2026, 10, 1, 8, tzinfo=UTC)),
        (42195, 11500, datetime(2026, 10, 20, 8, tzinfo=UTC)),
    ]
    for distance, duration, started in rows:
        _add_activity(db, distance_m=distance, duration_s=duration, started_at=started)
    db.commit()

    body = _get(client)
    assert body["model"]["source"] == "personal_fit"
    assert body["model"]["fit"]["points"] == 4
    assert body["model"]["fit"]["r2"] > 0.99
    assert body["model"]["exponent"] > 1.0
    assert body["summary"]["actual_anchor_count"] == 4
    assert all(item["status"] == "actual" for item in body["targets"])
    assert body["current_ability"]["equivalent_5k_s"] == 1200
    assert body["change"]["available"] is False


def test_recent_actual_is_compared_with_prior_window(client, db, seeded_user):
    _add_activity(
        db,
        distance_m=5000,
        duration_s=1300,
        started_at=datetime(2026, 6, 1, 8, tzinfo=UTC),
        title="old 5k",
    )
    _add_activity(
        db,
        distance_m=5000,
        duration_s=1200,
        started_at=datetime(2026, 10, 1, 8, tzinfo=UTC),
        title="recent 5k",
    )
    db.commit()

    body = _get(client)
    assert body["current_ability"]["available"] is True
    assert body["current_ability"]["equivalent_5k_s"] == 1200
    assert body["prior_ability"]["available"] is True
    assert body["prior_ability"]["equivalent_5k_s"] == 1300
    assert body["change"]["available"] is True
    assert body["change"]["direction"] == "faster"
    assert body["change"]["recent_vs_prior_pct"] < 0
    assert body["change"]["baseline"] == "prior_5k_equivalent"


def test_estimated_pb_does_not_become_actual_target_but_can_be_predicted(client, db, seeded_user):
    _add_activity(
        db,
        distance_m=5000,
        duration_s=1200,
        started_at=datetime(2026, 10, 1, 8, tzinfo=UTC),
    )
    _add_activity(
        db,
        distance_m=7000,
        duration_s=1900,
        started_at=datetime(2026, 10, 5, 8, tzinfo=UTC),
    )
    db.commit()

    body = _get(client)
    targets = _targets(body)
    assert targets["10k"]["status"] == "predicted"
    assert targets["10k"]["actual"] is None
    assert body["summary"]["estimated_pb_excluded_count"] >= 1


def test_cross_user_simulated_and_deleted_are_ignored(client, db, seeded_user, second_user):
    _add_activity(
        db, user_id=2, distance_m=5000, duration_s=1000,
        started_at=datetime(2026, 10, 1, 8, tzinfo=UTC),
    )
    _add_activity(
        db, distance_m=5000, duration_s=1100,
        started_at=datetime(2026, 10, 1, 8, tzinfo=UTC),
        is_simulated=1,
    )
    _add_activity(
        db, distance_m=5000, duration_s=1150,
        started_at=datetime(2026, 10, 1, 8, tzinfo=UTC),
        deleted_at=datetime(2026, 10, 2, 8, tzinfo=UTC),
    )
    db.commit()

    body = _get(client, include_simulated="false")
    assert body["status"] == "no_anchor"
    assert body["anchors"] == []


def test_range_validation(client):
    response = client.get(
        "/api/v1/analysis/performance",
        params={"range": "custom", "start": "2026-11-22T00:00:00+08:00", "as_of": AS_OF},
    )
    assert response.status_code == 422
