"""工作台后端接口：会话重命名/删除/搜索、预算摘要、run 与会话绑定。"""

from __future__ import annotations

import pytest

from app.repository import agent as agent_repo


def _conversation(db, user_id, title):
    from app.models.agent import AgentConversation

    row = AgentConversation(user_id=user_id, title=title)
    db.add(row)
    db.commit()
    return row


def test_rename_delete_and_search_conversations(client, seeded_user, db):
    first = _conversation(db, seeded_user.id, "晨跑")
    second = _conversation(db, seeded_user.id, "间歇跑")

    renamed = client.patch(f"/api/v1/agent/conversations/{first.id}", json={"title": "晨跑复盘"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["title"] == "晨跑复盘"

    searched = client.get("/api/v1/agent/conversations?q=间歇")
    assert searched.status_code == 200
    ids = [item["id"] for item in searched.json()["items"]]
    assert ids == [second.id]

    deleted = client.delete(f"/api/v1/agent/conversations/{first.id}")
    assert deleted.status_code == 204
    assert agent_repo.conversation(seeded_user.id, db, first.id) is None

    missing = client.patch("/api/v1/agent/conversations/999", json={"title": "x"})
    assert missing.status_code == 404


def test_budget_summary_reads_counters(client, seeded_user):
    response = client.get("/api/v1/agent/budget")
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) >= {"day_used", "day_limit", "month_used", "month_limit", "currency", "recent_requests"}
    assert body["currency"] in {"CNY", "USD"}


def test_run_list_filters_by_conversation(client, seeded_user, tmp_path, monkeypatch):
    from app.services import agent_facade as facade_module
    from app.services.agent_run_store import AgentRunStore

    store = AgentRunStore(tmp_path / "runs")
    store.save({"run_id": "a", "session_id": "conv-1", "conversation_id": 1, "status": "completed",
                "finish_reason": "completed", "final_text": "x", "error": None, "events": []})
    store.save({"run_id": "b", "session_id": "conv-2", "conversation_id": 2, "status": "completed",
                "finish_reason": "completed", "final_text": "y", "error": None, "events": []})
    facade = facade_module.AgentFacade()
    facade.attach_store(store)
    monkeypatch.setattr(facade_module, "_facade", facade)

    filtered = client.get("/api/v1/agent/runs?conversation_id=1")
    assert filtered.status_code == 200
    assert [item["run_id"] for item in filtered.json()["items"]] == ["a"]
