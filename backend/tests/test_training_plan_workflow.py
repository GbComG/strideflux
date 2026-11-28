from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.core.context import UserContext, get_user_context
from app.core.db import SessionLocal
from app.core.errors import ConflictError
from app.models.training_plan import AgentActionConfirmation, AgentActionEvent, TrainingPlan
from app.schemas.training_plans import ApplyPlanAction
from app.services import training_plans as service


_URL = "/api/v1/agent/plans"


@pytest.fixture(autouse=True)
def fixed_time(monkeypatch):
    monkeypatch.setattr(service, "_now", lambda: datetime(2026, 11, 25, 8, 0))


def _draft():
    return {"title": "预览后保存", "weeks": [
        {"week_start": "2026-11-23", "week_end": "2026-11-29", "sessions": [
            {"session_date": "2026-11-26", "session_type": "running", "target_distance_m": 5000},
            {"session_date": "2026-11-27", "session_type": "rest"},
        ]},
        {"week_start": "2026-11-30", "week_end": "2026-12-06", "sessions": []},
    ]}


def _issue(client, intent):
    result = client.post(f"{_URL}/approvals", json=intent)
    assert result.status_code == 201, result.text
    assert result.headers["cache-control"] == "no-store"
    return result.json()["approval_token"]


def _apply(client, intent, token):
    return client.post(f"{_URL}/actions", json={"intent": intent, "approval_token": token})


def _save_intent():
    return {"action": "save", "request_key": str(uuid4()), "draft": _draft()}


def test_preview_save_confirm_activate_and_reopen(client, seeded_user):
    goal = client.post("/api/v1/agent/memory", json={
        "kind": "goal", "draft": {"title": "完成比赛", "goal_type": "race"},
    }).json()
    intent = _save_intent()
    intent["draft"]["goal_id"] = goal["id"]
    preview = client.post(f"{_URL}/preview", json=intent["draft"])
    assert preview.status_code == 200 and preview.json()["goal_version"] == 1
    assert client.get(_URL).json()["items"] == []

    save = _issue(client, intent)
    created = _apply(client, intent, save)
    assert created.status_code == 200, created.text
    item = created.json()
    plan_id = item["id"]
    assert item["status"] == "draft"
    assert (item["goal_id"], item["goal_version"]) == (goal["id"], 1)
    assert [len(week["sessions"]) for week in item["weeks"]] == [2, 0]
    assert item["weeks"][0]["sessions"][0]["target_distance_m"] == 5000
    assert _apply(client, intent, save).json() == item
    assert _apply(client, intent, _issue(client, intent)).json() == item
    assert client.post(f"{_URL}/approvals", json={"action": "activate", "plan_id": plan_id}).status_code == 409

    confirm = {"action": "confirm", "plan_id": plan_id}
    token, competing = _issue(client, confirm), _issue(client, confirm)
    assert _apply(client, confirm, token).json()["status"] == "confirmed"
    assert _apply(client, confirm, token).json()["status"] == "confirmed"
    assert _apply(client, confirm, competing).status_code == 409

    activate = {"action": "activate", "plan_id": plan_id}
    activation = _issue(client, activate)
    active = _apply(client, activate, activation)
    assert active.status_code == 200 and active.json()["status"] == "active"
    assert active.json()["confirmed_at"] and active.json()["activated_at"]
    assert _apply(client, activate, activation).json() == active.json()
    assert active.json() == client.get(f"{_URL}/{plan_id}").json()
    assert [(row["id"], row["status"]) for row in client.get(_URL).json()["items"]] == [(plan_id, "active")]
    with SessionLocal() as db:
        events = db.scalars(select(AgentActionEvent).order_by(AgentActionEvent.id)).all()
        assert [(event.action, event.from_status, event.to_status) for event in events] == [
            ("save", None, "draft"), ("confirm", "draft", "confirmed"), ("activate", "confirmed", "active"),
        ]
        assert all(row.token_sha256 not in {save, token, activation}
                   and len(row.token_sha256) == 64 for row in db.scalars(select(AgentActionConfirmation)))


def test_approval_expiry_body_scope_and_repeat_key_conflict(client, seeded_user, second_user, monkeypatch):
    intent = _save_intent()
    token = _issue(client, intent)
    changed = {**intent, "draft": {**intent["draft"], "title": "改写预览"}}
    assert _apply(client, changed, token).json()["code"] == "PLAN_APPROVAL_MISMATCH"
    with monkeypatch.context() as local:
        local.setitem(client.app.dependency_overrides, get_user_context, lambda: UserContext(second_user.id))
        assert _apply(client, intent, token).status_code == 404
    with monkeypatch.context() as local:
        local.setattr(service, "_now", lambda: datetime(2026, 11, 25, 8, 2))
        assert _apply(client, intent, token).json()["code"] == "PLAN_APPROVAL_EXPIRED"
    assert client.get(_URL).json()["items"] == []
    saved = _apply(client, intent, _issue(client, intent)).json()
    assert _apply(client, changed, _issue(client, changed)).json()["code"] == "PLAN_REQUEST_CONFLICT"
    with monkeypatch.context() as local:
        local.setitem(client.app.dependency_overrides, get_user_context, lambda: UserContext(second_user.id))
        assert client.get(_URL).json()["items"] == []
        assert client.get(f"{_URL}/{saved['id']}").status_code == 404
        assert client.post(f"{_URL}/approvals", json={"action": "confirm", "plan_id": saved["id"]}).status_code == 404


def test_activation_revalidates_end_date_after_approval(client, seeded_user, monkeypatch):
    intent = _save_intent()
    saved = _apply(client, intent, _issue(client, intent)).json()
    confirm = {"action": "confirm", "plan_id": saved["id"]}
    assert _apply(client, confirm, _issue(client, confirm)).json()["status"] == "confirmed"
    monkeypatch.setattr(service, "_now", lambda: datetime(2026, 12, 6, 15, 59))
    activate = {"action": "activate", "plan_id": saved["id"]}
    token = _issue(client, activate)
    monkeypatch.setattr(service, "_now", lambda: datetime(2026, 12, 6, 16, 0))
    assert _apply(client, activate, token).json()["code"] == "PLAN_EXPIRED"
    assert client.get(f"{_URL}/{saved['id']}").json()["status"] == "confirmed"


def test_single_token_racing_transactions_create_one_plan(client, seeded_user):
    user_id = seeded_user.id
    intent = _save_intent()
    request = ApplyPlanAction.model_validate({"intent": intent, "approval_token": _issue(client, intent)})
    gate = Barrier(2)

    def apply(_):
        gate.wait(timeout=5)
        with SessionLocal.begin() as db:
            return service.apply_plan_action(user_id, db, request.intent, request.approval_token.get_secret_value()).id

    with ThreadPoolExecutor(max_workers=2) as threads:
        ids = list(threads.map(apply, range(2)))

    assert ids[0] == ids[1]
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(TrainingPlan)) == 1
        assert db.scalar(select(func.count()).select_from(AgentActionEvent)) == 1



def test_goal_change_invalidates_approval_without_losing_saved_draft(client, seeded_user):
    memory = "/api/v1/agent/memory"
    goal = client.post(memory, json={"kind": "goal", "draft": {
        "title": "原目标", "goal_type": "race",
    }}).json()
    intent = _save_intent()
    intent["draft"]["goal_id"] = goal["id"]
    unused = _save_intent()
    unused["draft"]["goal_id"] = goal["id"]
    ticket = _issue(client, unused)
    plan = _apply(client, intent, _issue(client, intent)).json()
    confirm = {"action": "confirm", "plan_id": plan["id"]}
    confirmation = _issue(client, confirm)
    changed = client.post(f"{memory}/goal/{goal['id']}/decision", json={
        "action": "edit", "draft": {"title": "新目标", "goal_type": "race"},
    })
    assert changed.status_code == 200
    assert _apply(client, unused, ticket).json()["code"] == "PLAN_GOAL_CHANGED"
    assert _apply(client, confirm, confirmation).json()["code"] == "PLAN_GOAL_CHANGED"
    assert client.get(f"{_URL}/{plan['id']}").json() == plan


def test_match_preview_ranks_local_activity_and_keeps_ambiguity_read_only(
    client, seeded_user, second_user, monkeypatch,
):
    from app.models.activity import Activity

    intent = _save_intent()
    saved = _apply(client, intent, _issue(client, intent)).json()
    plan_id = saved["id"]
    match = f"{_URL}/{plan_id}/weeks/1/match-preview"
    assert client.get(match).json()["code"] == "PLAN_STATE_CONFLICT"
    for action in ("confirm", "activate"):
        decision = {"action": action, "plan_id": plan_id}
        assert _apply(client, decision, _issue(client, decision)).status_code == 200

    stamp = datetime(2026, 11, 25, 16, 30)  # 26 November in the default Asia/Shanghai timezone.
    with SessionLocal.begin() as db:
        genuine = Activity(user_id=seeded_user.id, activity_type="running", started_at=stamp,
                           duration_s=1800, distance_m=5000, is_simulated=0)
        db.add_all([
            genuine,
            Activity(user_id=seeded_user.id, activity_type="running", started_at=stamp,
                     duration_s=1800, distance_m=5000, is_simulated=1),
            Activity(user_id=second_user.id, activity_type="running", started_at=stamp,
                     duration_s=1800, distance_m=5000, is_simulated=0),
        ])
        db.flush()
        genuine_id = genuine.id

    result = client.get(match)
    assert result.status_code == 200, result.text
    [session] = result.json()["sessions"]
    assert session["status"] == "candidate"
    [candidate] = session["candidates"]
    assert (candidate["activity_id"], candidate["local_date"], candidate["score"]) == (genuine_id, "2026-11-26", 80)
    with SessionLocal.begin() as db:
        db.add(Activity(user_id=seeded_user.id, activity_type="running", started_at=stamp,
                        duration_s=1800, distance_m=5000, is_simulated=0))
    assert client.get(match).json()["sessions"][0]["status"] == "ambiguous"
    assert client.get(f"{_URL}/{plan_id}/weeks/2/match-preview").json()["sessions"] == []
    assert client.get(f"{_URL}/{plan_id}").json()["status"] == "active"

    monkeypatch.setitem(client.app.dependency_overrides, get_user_context, lambda: UserContext(second_user.id))
    assert client.get(match).status_code == 404



def test_user_matching_and_week_progress_follow_confirmed_records(client, seeded_user, second_user, monkeypatch):
    from datetime import date

    from app.models.activity import Activity
    from app.services import training_plan_progress

    monkeypatch.setattr(training_plan_progress, "_today", lambda *_: date(2026, 11, 28))
    intent = _save_intent()
    week = intent["draft"]["weeks"][0]
    week["volume_target_m"] = 10000
    week["sessions"].append({
        "session_date": "2026-11-26", "session_type": "running", "target_distance_m": 5000,
    })
    saved = _apply(client, intent, _issue(client, intent)).json()
    plan_id = saved["id"]
    first, rest, last = [row["id"] for row in saved["weeks"][0]["sessions"]]
    for action in ("confirm", "activate"):
        change = {"action": action, "plan_id": plan_id}
        assert _apply(client, change, _issue(client, change)).status_code == 200

    stamp = datetime(2026, 11, 25, 16, 30)
    with SessionLocal.begin() as db:
        records = [
            Activity(user_id=owner, activity_type="running", started_at=stamp, duration_s=1800,
                     distance_m=distance, is_simulated=simulated)
            for owner, distance, simulated in [
                (seeded_user.id, 5000, 0), (seeded_user.id, 6500, 0),
                (second_user.id, 5000, 0), (seeded_user.id, 5000, 1),
            ]
        ]
        db.add_all(records)
        db.flush()
        chosen, alternate, foreign, simulated = [row.id for row in records]

    url = f"{_URL}/{plan_id}/weeks/1"
    assert client.get(f"{url}/match-preview").json()["sessions"][0]["status"] == "ambiguous"
    before = client.get(f"{url}/progress").json()
    assert (before["completed_sessions"], before["missed_sessions"], before["confirmed_running_distance_m"]) == (0, 2, 0)
    assert before["sessions"][1]["status"] == "rest"

    match = {"action": "match", "plan_id": plan_id, "session_id": first, "match_revision": 0, "activity_id": chosen}
    for bad_id in (foreign, simulated):
        assert client.post(f"{_URL}/approvals", json={**match, "activity_id": bad_id}).status_code == 404
    assert client.post(f"{_URL}/approvals", json={**match, "session_id": rest}).status_code == 409
    token, stale = _issue(client, match), _issue(client, match)
    gate = Barrier(2)

    def apply_match(approval):
        request = ApplyPlanAction.model_validate({"intent": match, "approval_token": approval})
        gate.wait(timeout=5)
        try:
            with SessionLocal.begin() as db:
                service.apply_plan_action(
                    seeded_user.id, db, request.intent, request.approval_token.get_secret_value()
                )
        except ConflictError as exc:
            return exc.code
        return "applied"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(apply_match, (token, stale)))
    assert sorted(results) == ["PLAN_MATCH_STALE", "applied"]
    winning_token = (token, stale)[results.index("applied")]
    assert _apply(client, match, winning_token).json() == client.get(f"{_URL}/{plan_id}").json()
    progress = client.get(f"{url}/progress").json()
    assert (progress["completed_sessions"], progress["missed_sessions"], progress["completion_rate"]) == (1, 1, 0.5)
    assert progress["volume_attainment_rate"] == 0.5
    assert progress["sessions"][0]["match_evidence"]["candidate"]["score"] == 80
    occupied = client.post(f"{_URL}/approvals", json={**match, "session_id": last})
    assert occupied.json()["code"] == "PLAN_ACTIVITY_ALREADY_MATCHED"

    replacement = {**match, "activity_id": alternate, "match_revision": 1}
    assert _apply(client, replacement, _issue(client, replacement)).status_code == 200
    progress = client.get(f"{url}/progress").json()
    assert (progress["completed_sessions"], progress["adjusted_sessions"], progress["confirmed_running_distance_m"]) == (0, 1, 6500)

    cancellation = {"action": "unmatch", "plan_id": plan_id, "session_id": first, "match_revision": 2}
    with monkeypatch.context() as local:
        local.setitem(client.app.dependency_overrides, get_user_context, lambda: UserContext(second_user.id))
        assert client.get(f"{url}/progress").status_code == 404
        assert client.post(f"{_URL}/approvals", json=cancellation).status_code == 404

    with SessionLocal.begin() as db:
        activity = db.get(Activity, alternate)
        activity.deleted_at = datetime(2026, 11, 28)
    assert client.get(f"{url}/progress").json()["confirmed_running_distance_m"] == 0
    undo = _issue(client, cancellation)
    assert _apply(client, cancellation, undo).json() == _apply(client, cancellation, undo).json()
    assert client.get(f"{url}/progress").json()["sessions"][0]["match_revision"] == 3
    with SessionLocal() as db:
        changes = db.scalars(select(AgentActionEvent).where(
            AgentActionEvent.user_id == seeded_user.id, AgentActionEvent.action.in_(("match", "unmatch")),
        ).order_by(AgentActionEvent.id)).all()
        assert [row.action for row in changes] == ["match", "match", "unmatch"]
        assert changes[-1].details_json["before"]["candidate"]["activity_id"] == alternate
        assert changes[-1].details_json["after"] is None

