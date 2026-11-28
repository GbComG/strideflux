from datetime import datetime

from app.models.activity import Activity
from app.models.user import UserProfile


def test_frequency_calendar_and_activity_detail_share_civil_day_boundary(client, db, seeded_user, second_user):
    db.add(UserProfile(user_id=seeded_user.id, timezone="America/Los_Angeles"))
    def activity(utc, kind="running", *, owner=seeded_user.id, simulated=False, deleted_at=None):
        return Activity(
            user_id=owner, started_at=datetime.fromisoformat(utc), activity_type=kind,
            distance_m=0, duration_s=0, avg_hr=None, is_simulated=simulated, deleted_at=deleted_at,
        )
    first = activity("2026-11-01T08:30:00")
    second = activity("2026-11-01T09:30:00", "cycling")
    boundary = activity("2026-11-02T08:00:00")
    db.add_all([
        first, second, boundary,
        activity("2026-11-01T06:59:59"),
        activity("2026-11-01T18:00:00", owner=second_user.id),
        activity("2026-11-01T18:00:00", simulated=True),
        activity("2026-11-01T18:00:00", deleted_at=datetime(2026, 11, 4)),
    ])
    db.commit()
    path = "/api/v1/analysis/frequency"
    query = {"range": "custom", "start": "2026-11-01T00:00:00-07:00", "end": "2026-11-04T00:00:00-08:00"}
    response = client.get(path, params=query)
    assert response.status_code == 200, response.text
    result = response.json()
    assert (result["timezone"], result["activity_count"], result["active_days"]) == ("America/Los_Angeles", 3, 2)
    day, following, empty = result["days"]
    assert day == {"date": "2026-11-01", "start": "2026-11-01T07:00:00+00:00", "end": "2026-11-02T08:00:00+00:00",
                   "activity_count": 2, "activity_types": {"cycling": 1, "running": 1}}
    assert (following["activity_count"], empty["activity_count"], empty["activity_types"]) == (1, 0, {})
    assert result["buckets"] == [
        {"bucket": "2026-W44", "activity_count": 2, "active_days": 1},
        {"bucket": "2026-W45", "activity_count": 1, "active_days": 1},
    ]
    monthly = client.get(path, params={**query, "group_by": "month", "activity_type": "cycling"}).json()
    assert monthly["buckets"] == [{"bucket": "2026-11", "activity_count": 1, "active_days": 1}]
    assert monthly["days"][0]["activity_types"] == {"cycling": 1}
    listing = "/api/v1/activities"
    bounds = {"start": day["start"], "end": day["end"]}
    assert client.get(listing, params=bounds).json()["total"] == 3
    result_page = client.get(listing, params={**bounds, "end_exclusive": True}).json()
    assert result_page["total"] == day["activity_count"]
    assert [item["id"] for item in result_page["items"]] == [second.id, first.id]
    assert client.get(f"{listing}/{second.id}").json()["activity_type"] == "cycling"


def test_frequency_clips_day_bounds_for_partial_and_empty_periods(client, seeded_user):
    query = {"range": "custom", "start": "2026-10-01T23:00:00+08:00", "end": "2026-10-02T02:00:00+08:00"}
    path = "/api/v1/analysis/frequency"
    result = client.get(path, params=query).json()
    assert result["activity_count"] == result["active_days"] == 0 and result["buckets"] == []
    a, b = result["days"]
    assert (a["date"], b["date"]) == ("2026-10-01", "2026-10-02")
    assert a["start"] == result["range_start"] and b["end"] == result["range_end"] and a["end"] == b["start"]
    assert client.get(path, params={**query, "group_by": "day"}).status_code == 422
