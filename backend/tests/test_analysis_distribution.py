from datetime import datetime

from app.models.activity import Activity


def test_exact_distance_buckets_and_null_sample_exclusion(client, db, seeded_user, second_user):
    params = {"range": "custom", "start": "2026-11-01T00:00:00Z", "end": "2026-12-01T00:00:00Z"}
    path = "/api/v1/analysis/distribution"
    assert client.get(path, params=params).json()["buckets"] == []

    def record(distance, kind="running", owner=seeded_user.id, simulated=False):
        return Activity(user_id=owner, activity_type=kind, distance_m=distance, duration_s=900,
                        started_at=datetime(2026, 11, 19), is_simulated=simulated)
    db.add_all([
        record(0), record(5000), record(5000.01), record(10000, "trail_running"), record(21097.5),
        record(42195), record(42195.01), record(8000, "cycling"), record(9000, owner=second_user.id),
        record(3000, simulated=True),
    ])
    db.commit()
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["sample_size"], body["valid_count"], body["bucket_def_version"]) == (7, 6, "run-distance-v1")
    assert [(row["activity_count"], row["total_distance_m"]) for row in body["buckets"]] == [
        (1, 5000), (2, 15000.01), (1, 21097.5), (1, 42195), (1, 42195.01),
    ]
