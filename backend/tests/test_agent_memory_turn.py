"""Model draft and confirmed-context behavior through the durable turn."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest

from app.agent.llm import LlmConfig, LlmResponse
from app.agent.orchestrator import AgentOrchestrator, get_agent_orchestrator
from app.core.context import UserContext, get_user_context


def test_suggestion_confirmation_and_cross_conversation_context(client, seeded_user, second_user, monkeypatch):
    requests = []
    suggestions = [
        {"fact_key": "training_background", "value": "跑步背景标记"},
        {"fact_key": "constraint_terrain", "value": "无权限", "status": "confirmed"},
    ]

    class Gateway:
        def chat(self, *, messages, **_):
            requests.append(messages[0]["content"])
            output = {
                "segments": [{"type": "text", "text": "我已理解你的训练背景。"}],
                "figures": [],
                "memory_suggestions": suggestions if len(requests) == 1 else [],
            }
            return LlmResponse(json.dumps(output), [], "stop", {}, "stub")

    monkeypatch.setattr("app.agent.orchestrator.load_llm_config", lambda *_: LlmConfig("unused", "stub"))
    agent = AgentOrchestrator(gateway=Gateway())
    identity = [seeded_user.id]
    client.app.dependency_overrides[get_agent_orchestrator] = lambda: agent
    client.app.dependency_overrides[get_user_context] = lambda: UserContext(identity[0])

    def ask():
        conv = client.post("/api/v1/agent/conversations").json()["id"]
        response = client.post(f"/api/v1/agent/conversations/{conv}/messages", json={
            "content": "我一直在跑步", "request_key": str(uuid4()),
        })
        assert response.status_code == 200, response.text
        return conv, response.json()["assistant"]["id"]

    try:
        conv, assistant = ask()
        items = client.get("/api/v1/agent/memory?kind=fact").json()["items"]
        assert len(items) == 1
        item = items[0]
        assert item["state"] == "proposed"
        assert item["source"] == "agent_inferred"
        assert item["source_conversation_id"] == conv and item["source_message_id"] == assistant
        ask()
        assert "跑步背景标记" not in requests[1]
        confirmed = client.post(f"/api/v1/agent/memory/fact/{item['id']}/decision", json={"action": "confirm"})
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["state"] == "confirmed"
        ask()
        assert "跑步背景标记" in requests[2]
        identity[0] = second_user.id
        ask()
        assert "跑步背景标记" not in requests[3]
        assert client.get("/api/v1/agent/memory?kind=fact").json()["items"] == []
    finally:
        client.app.dependency_overrides.pop(get_agent_orchestrator)
        client.app.dependency_overrides.pop(get_user_context)


@pytest.mark.parametrize("action", ["edit", "delete"])
def test_model_suggestion_is_discarded_when_fact_changes_mid_turn(client, seeded_user, monkeypatch, action):
    path = "/api/v1/agent/memory"
    def fact(value):
        return {"fact_key": "training_background", "value": value}

    original = client.post(path, json={"kind": "fact", "draft": fact("旧版跑步背景")})
    assert original.status_code == 201
    original_id = original.json()["id"]
    model_saw = []

    class Gateway:
        def chat(self, *, messages, **_):
            model_saw.append(messages[0]["content"])
            decision = {"action": action}
            if action == "edit":
                decision["draft"] = fact("用户新版背景")
            response = client.post(f"{path}/fact/{original_id}/decision", json=decision)
            assert response.status_code == 200, response.text
            output = {
                "segments": [{"type": "text", "text": "我了解你的跑步背景。"}],
                "figures": [],
                "memory_suggestions": [fact("模型基于旧背景的建议")],
            }
            return LlmResponse(json.dumps(output), [], "stop", {}, "stub")

    monkeypatch.setattr("app.agent.orchestrator.load_llm_config", lambda *_: LlmConfig("unused", "stub"))
    agent = AgentOrchestrator(gateway=Gateway())
    client.app.dependency_overrides[get_agent_orchestrator] = lambda: agent
    try:
        conversation = client.post("/api/v1/agent/conversations").json()["id"]
        response = client.post(f"/api/v1/agent/conversations/{conversation}/messages", json={
            "content": "分析训练背景", "request_key": str(uuid4()),
        })
        assert response.status_code == 200, response.text
        assert response.json()["assistant"]["state"] == "completed"
        assert "旧版跑步背景" in model_saw[0]
        items = client.get(path, params={"kind": "fact"}).json()["items"]
        assert all(item["state"] != "proposed" for item in items)
        newest = items[0]
        assert newest["version"] == 2
        assert newest["state"] == ("confirmed" if action == "edit" else "deleted")
    finally:
        client.app.dependency_overrides.pop(get_agent_orchestrator)
