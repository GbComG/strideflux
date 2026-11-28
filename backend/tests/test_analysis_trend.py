from datetime import datetime

import pytest

from app.models.activity import Activity

PATH = "/api/v1/analysis/trend"
PARAMS = {
    "range": "custom",
    "start": "2026-11-03T00:00:00+08:00",
    "end": "2026-11-16T00:00:00+08:00",
    "window": "4w",
}


def test_rolling_uses_owned_activity_and_shared_weights(client, db, seeded_user, second_user):
    def record(day, distance, duration, hr, *, user=None, simulated=0):
        return Activity(
            user_id=seeded_user.id if user is None else user.id, activity_type="running",
            started_at=datetime.fromisoformat(day), duration_s=duration, distance_m=distance,
            avg_hr=hr, is_simulated=simulated,
        )

    db.add_all([
        record("2026-10-12T00:00:00", 10000, 3000, 130),
        record("2026-11-08T15:59:59", 5000, 2000, 155),
        record("2026-11-08T16:00:00", 6000, 1800, None),
        record("2026-11-15T16:00:00", 9999, 1900, 160),
        record("2026-11-05T00:00:00", 8888, 1000, 150, simulated=1),
        record("2026-11-05T00:00:00", 1000, 350, 170, user=second_user),
    ])
    db.commit()
    expected = {"distance": [(15000, 2), (11000, 2)], "pace": [(333.33, 2), (345.45, 2)],
                "hr": [(140, 2), (155, 1)]}
    for metric, values in expected.items():
        response = client.get(PATH, params={**PARAMS, "metric": metric})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["window_definition"] == {"weeks": 4, "alignment": "local_iso_week_end"}
        assert [(p["value"], p["valid_count"]) for p in body["points"]] == values
        assert body["points"][0]["end_local"] == "2026-11-09T00:00:00+08:00"
    included = client.get(PATH, params={**PARAMS, "include_simulated": True}).json()
    assert included["points"][0]["value"] == 23888


def test_empty_and_incomplete_windows_are_distinct_from_zero(client, seeded_user):
    params = {**PARAMS, "end": "2026-11-11T10:30:00+08:00", "window": "8w"}
    response = client.get(PATH, params=params)
    assert response.status_code == 200, response.text
    points = response.json()["points"]
    assert len(points) == 2 and all(p["value"] is None and p["valid_count"] == 0 for p in points)
    assert points[-1]["partial"] and points[-1]["end_local"] == params["end"]
    assert client.get(PATH, params={**PARAMS, "window": "5w"}).status_code == 422
