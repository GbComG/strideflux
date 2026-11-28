"""user_id 隔离：接口层拒绝指定他人身份，仓储层查询天然受作用域约束（D-21 / D-16）。"""

from __future__ import annotations

from app.repository import activities as repo
from app.schemas.activity import ActivityQuery


def _create_activity(user_id: int, db, title: str = "private"):
    from app.models.activity import Activity
    from datetime import datetime

    activity = Activity(
        user_id=user_id,
        activity_type="running",
        started_at=datetime(2026, 11, 1, 0, 0, 0),
        duration_s=1800,
        distance_m=5000,
        title=title,
        is_simulated=0,
        is_manual_edited=0,
    )
    db.add(activity)
    db.commit()
    return activity


def test_repository_scopes_by_user(db, seeded_user, second_user):
    own = _create_activity(1, db, "user1-run")
    assert repo.get_activity(1, db, own.id) is not None
    assert repo.get_activity(2, db, own.id) is None

    rows, total = repo.list_activities(2, db, ActivityQuery())
    assert total == 0 and rows == []

    rows, total = repo.list_activities(1, db, ActivityQuery())
    assert total == 1 and rows[0].title == "user1-run"


def test_api_rejects_foreign_user_header(client, seeded_user):
    response = client.get("/api/v1/activities", headers={"X-User-Id": "2"})
    assert response.status_code == 401
    body = response.json()
    assert body["code"] == "UNAUTHORIZED"


def test_api_accepts_own_user_header(client, seeded_user):
    response = client.get("/api/v1/activities", headers={"X-User-Id": "1"})
    assert response.status_code == 200


def test_soft_delete_is_scoped(db, seeded_user, second_user):
    own = _create_activity(1, db, "user1-run")
    assert repo.soft_delete_activity(2, db, own.id) is False
    assert repo.get_activity(1, db, own.id) is not None
