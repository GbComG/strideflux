from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier

import pytest

from app.agent.training_memory import parse_memory_draft
from app.core.context import UserContext, get_user_context
from app.core.db import SessionLocal
from app.core.errors import ConflictError, NotFoundError
from app.models.agent import AgentConversation, AgentMessage
from app.schemas.training_memory import MemoryDecisionRequest
from app.services import training_memory as service

_URL = "/api/v1/agent/memory"


def _fact(value, fact_key="constraint_terrain"):
    return {"kind": "fact", "draft": {"fact_key": fact_key, "value": value}}


def _decide(client, row, action, draft=None):
    payload = {"action": action}
    if draft is not None:
        payload["draft"] = draft
    return client.post(f"{_URL}/{row['kind']}/{row['id']}/decision", json=payload)


def _assistant(db, user_id):
    now = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
    conversation = AgentConversation(user_id=user_id, created_at=now, updated_at=now)
    db.add(conversation)
    db.flush()
    result = AgentMessage(
        conversation_id=conversation.id, role="assistant", state="completed",
        content="已核验回答", created_at=now,
    )
    db.add(result)
    db.flush()
    return conversation.id, result.id


def _propose(db, user_id, value):
    conversation_id, assistant_id = _assistant(db, user_id)
    draft = parse_memory_draft(_fact(value)["draft"])
    versions = service.accepted_fact_versions(user_id, db)
    assert service.store_model_suggestions(user_id, db, conversation_id, assistant_id, [draft], versions) == 1
    db.commit()
    return conversation_id, assistant_id


def test_fact_edits_create_history_and_deleted_memory_leaves_context(client, db, seeded_user):
    response = client.post(_URL, json=_fact("平路"))
    assert response.status_code == 201
    original = response.json()
    assert (original["state"], original["version"], original["source"]) == ("confirmed", 1, "user")
    assert original["source_message_id"] is None
    assert client.post(_URL, json=_fact("丘陵")).json()["code"] == "AGENT_MEMORY_CONFLICT"

    response = _decide(client, original, "edit", _fact("  丘陵  ")["draft"])
    assert response.status_code == 200
    edited = response.json()
    assert (edited["id"] != original["id"], edited["version"], edited["draft"]["value"]) == (True, 2, "丘陵")
    assert _decide(client, original, "edit", _fact("跑道")["draft"]).status_code == 409

    listing = client.get(_URL, params={"kind": "fact", "limit": 1}).json()
    assert [row["id"] for row in listing["items"]] == [edited["id"]]
    prior = client.get(_URL, params={"kind": "fact", "before_id": listing["next_before_id"]}).json()
    assert [(row["state"], row["draft"]) for row in prior["items"]] == [("superseded", original["draft"])]

    assert _decide(client, edited, "delete").json()["state"] == "deleted"
    assert _decide(client, edited, "delete").json()["state"] == "deleted"
    assert service.confirmed_context(seeded_user.id, db) == []


def test_goal_and_review_validate_edit_and_read_through_api(client, db, seeded_user):
    goal = {"kind": "goal", "draft": {"title": "首场十公里", "goal_type": "race", "target_distance_m": 10000}}
    review = {"kind": "review", "draft": {
        "period_type": "week", "period_start": "2026-11-02", "period_end": "2026-11-08", "summary": "保留两天恢复",
    }}

    assert client.post(_URL, json={**goal, "user_id": 99}).status_code == 422
    assert client.post(_URL, json={
        **goal, "draft": {**goal["draft"], "source_message_id": 1},
    }).status_code == 422
    assert client.post(_URL, json={
        **review, "draft": {**review["draft"], "period_end": "2026-11-01"},
    }).status_code == 422

    goal_row = client.post(_URL, json=goal).json()
    review_row = client.post(_URL, json=review).json()
    assert goal_row["draft"]["priority"] == 3
    assert review_row["draft"] == review["draft"]
    assert client.post(_URL, json=review).status_code == 409
    assert _decide(client, review_row, "edit", goal["draft"]).status_code == 422
    assert _decide(client, review_row, "edit", {
        **review["draft"], "period_end": "2026-11-10",
    }).status_code == 422
    assert _decide(client, review_row, "edit", {
        **review["draft"], "summary": "保留一天恢复",
    }).json()["version"] == 2
    assert {item["kind"] for item in service.confirmed_context(seeded_user.id, db)} == {"goal", "review"}


def test_model_proposal_requires_confirmation_and_includes_source_provenance(client, db, seeded_user):
    conversation_id, assistant_id = _propose(db, seeded_user.id, "平路")
    second_conversation, second_assistant = _assistant(db, seeded_user.id)
    draft = parse_memory_draft(_fact("平路")["draft"])
    assert service.store_model_suggestions(
        seeded_user.id, db, second_conversation, second_assistant, [draft], {},
    ) == 0
    db.commit()

    [row] = client.get(_URL, params={"kind": "fact"}).json()["items"]
    assert (row["state"], row["source"], row["source_conversation_id"], row["source_message_id"]) == (
        "proposed", "agent_inferred", conversation_id, assistant_id,
    )
    assert service.confirmed_context(seeded_user.id, db) == []
    db.rollback()

    accepted = _decide(client, row, "confirm").json()
    assert accepted["id"] == row["id"] and accepted["state"] == "confirmed"
    assert accepted["decided_at"]
    assert _decide(client, row, "confirm").json() == accepted
    assert service.confirmed_context(seeded_user.id, db) == [
        {"kind": "fact", "key": "constraint_terrain", "draft": _fact("平路")["draft"]},
    ]


def test_intervening_create_and_delete_cannot_restore_a_stale_proposal(client, db, seeded_user):
    _propose(db, seeded_user.id, "平路")
    [proposal] = client.get(_URL, params={"kind": "fact"}).json()["items"]
    new = client.post(_URL, json=_fact("跑道")).json()
    assert _decide(client, new, "delete").status_code == 200
    assert _decide(client, proposal, "confirm").json()["code"] == "AGENT_MEMORY_STALE"
    assert _decide(client, proposal, "edit", _fact("丘陵")["draft"]).status_code == 409
    assert _decide(client, proposal, "reject").json()["state"] == "rejected"


def test_cross_user_list_decision_context_and_source_are_isolated(client, db, seeded_user, second_user, monkeypatch):
    conversation_id, assistant_id = _propose(db, seeded_user.id, "平路")
    [proposal] = client.get(_URL, params={"kind": "fact"}).json()["items"]

    monkeypatch.setitem(client.app.dependency_overrides, get_user_context, lambda: UserContext(second_user.id))
    assert client.get(_URL, params={"kind": "fact"}).json()["items"] == []
    assert _decide(client, proposal, "confirm").status_code == 404
    assert service.confirmed_context(second_user.id, db) == []
    with pytest.raises(NotFoundError):
        service.store_model_suggestions(
            second_user.id, db, conversation_id, assistant_id, [parse_memory_draft(_fact("平路")["draft"])], {},
        )


def test_concurrent_confirmations_for_same_base_allow_only_one(db, seeded_user, client):
    user_id = seeded_user.id
    _propose(db, user_id, "平路")
    _propose(db, user_id, "跑道")
    proposals = client.get(_URL, params={"kind": "fact"}).json()["items"]
    gate = Barrier(2)

    def confirm(row_id):
        gate.wait(timeout=5)
        try:
            with SessionLocal.begin() as transaction:
                service.decide_memory(user_id, transaction, "fact", row_id, MemoryDecisionRequest(action="confirm"))
        except ConflictError as error:
            return error.code
        return "confirmed"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(confirm, [row["id"] for row in proposals])) == ["AGENT_MEMORY_STALE", "confirmed"]
    assert len(service.confirmed_context(user_id, db)) == 1


def test_editing_conflicting_proposal_keeps_both_old_versions(client, db, seeded_user):
    original = client.post(_URL, json=_fact("跑道")).json()
    _propose(db, seeded_user.id, "丘陵")
    [proposal, listed_original] = client.get(_URL, params={"kind": "fact"}).json()["items"]
    assert proposal["state"] == "proposed" and original["id"] == listed_original["id"]

    response = _decide(client, proposal, "edit", _fact("平路与跑道")["draft"])
    assert response.status_code == 200
    updated = response.json()
    assert (updated["version"], updated["state"], updated["source"]) == (3, "confirmed", "user")
    versions = client.get(_URL, params={"kind": "fact"}).json()["items"]
    assert [(row["version"], row["state"]) for row in versions] == [
        (3, "confirmed"), (2, "rejected"), (1, "superseded"),
    ]
    assert [item["draft"]["value"] for item in service.confirmed_context(seeded_user.id, db)] == ["平路与跑道"]


def test_removing_a_confirmed_fact_invalidates_previous_proposals(client, db, seeded_user):
    original = client.post(_URL, json=_fact("跑道")).json()
    _propose(db, seeded_user.id, "丘陵")
    proposal = client.get(_URL, params={"kind": "fact"}).json()["items"][0]

    deletion = _decide(client, original, "delete").json()
    assert deletion["version"] > proposal["version"]
    assert deletion["state"] == "deleted"
    assert _decide(client, original, "delete").json() == deletion
    assert _decide(client, proposal, "confirm").json()["code"] == "AGENT_MEMORY_STALE"
    assert _decide(client, proposal, "edit", _fact("平路")["draft"]).status_code == 409
    assert service.confirmed_context(seeded_user.id, db) == []
