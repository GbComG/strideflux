"""数据质量报告（P2-T10）：只读计数、排除模拟数据、按用户隔离。"""

from __future__ import annotations

PAYLOAD = {
    "activity_type": "running",
    "started_at": "2026-11-01T07:30:00+08:00",
    "duration_s": 1800,
    "distance_m": 5000,
    "avg_hr": 148,
    "max_hr": 172,
    "title": "晨跑 5K",
}


def _create(client, **overrides):
    payload = {**PAYLOAD, **overrides}
    response = client.post("/api/v1/activities", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def test_quality_empty(client, seeded_user):
    response = client.get("/api/v1/data/quality")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 0
    assert body["by_type"] == []
    assert body["first_started_at"] is None


def test_quality_counts_gaps(client, seeded_user):
    _create(client)
    _create(client, avg_hr=None, max_hr=None, started_at="2026-11-02T07:00:00+08:00")
    _create(client, avg_hr=None, max_hr=180, started_at="2026-11-03T07:00:00+08:00")
    _create(client, avg_hr=235, started_at="2026-11-04T07:00:00+08:00")
    _create(client, distance_m=0, activity_type="walking", started_at="2026-11-05T07:00:00+08:00")

    body = client.get("/api/v1/data/quality").json()
    assert body["total"] == 5
    assert body["missing_avg_hr"] == 2
    # 缺均心率但给了最大心率的那条，不算“有均心率却缺最大心率”
    assert body["missing_max_hr"] == 0
    assert body["invalid_hr"] == 1
    assert body["zero_distance"] == 1
    assert body["by_type"] == [
        {"activity_type": "running", "count": 4},
        {"activity_type": "walking", "count": 1},
    ]
    assert body["first_started_at"].startswith("2026-10-31T23:30:00")
    assert body["last_started_at"].startswith("2026-11-04T23:00:00")


def test_quality_excludes_simulated_by_default(client, seeded_user):
    _create(client)
    _create(client, is_simulated=True, started_at="2026-11-02T07:00:00+08:00", distance_m=0)

    assert client.get("/api/v1/data/quality").json()["total"] == 1
    with_sim = client.get("/api/v1/data/quality", params={"include_simulated": True}).json()
    assert with_sim["total"] == 2
    assert with_sim["zero_distance"] == 1
