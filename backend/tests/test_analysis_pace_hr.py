from datetime import datetime

from app.models.activity import Activity
from app.models.user import UserProfile


def test_scatter_keeps_only_owned_valid_pace_and_heart_rate_pairs(client, db, seeded_user, second_user):
    db.add(UserProfile(user_id=seeded_user.id, timezone="America/Los_Angeles"))
    def record(date="2026-11-02T07:30:00", *, owner=seeded_user.id, hr=149,
               distance=8300, duration=2573, simulated=False, kind="running"):
        return Activity(
            user_id=owner, activity_type=kind, started_at=datetime.fromisoformat(date),
            distance_m=distance, duration_s=duration, avg_hr=hr, is_simulated=simulated,
        )

    expected = record(kind="trail_running")
    db.add_all([
        expected, record(hr=None), record(distance=0), record(duration=0),
        record(simulated=True), record(owner=second_user.id),
        record(date="2026-11-02T08:00:00"), record(date="2026-11-01T06:59:59"),
        record(kind="cycling"),
    ])
    db.commit()
    path = "/api/v1/analysis/pace-hr"
    params = {"range": "custom", "start": "2026-11-01T00:00:00-07:00", "end": "2026-11-02T00:00:00-08:00"}
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["sample_size"], body["timezone"]) == (4, "America/Los_Angeles")
    assert body["points"] == [{
        "activity_id": expected.id, "activity_type": "trail_running", "started_at": "2026-11-02T07:30:00+00:00",
        "pace_s_per_km": 310, "avg_hr": 149,
    }]
    included = client.get(path, params={**params, "include_simulated": True}).json()
    assert len(included["points"]) == 2 and included["sample_size"] == 5
