import json
from uuid import uuid4

from app.agent.llm import LlmConfig, LlmResponse, LlmToolCall
from app.agent.orchestrator import AgentOrchestrator, get_agent_orchestrator
from app.core.context import UserContext
from app.tools.registry import get_tool_registry
from tests.test_training_plan_workflow import _apply, _issue, _save_intent


def test_corrected_and_deleted_memory_applies_to_new_professional_turn(client, seeded_user, monkeypatch):
    path = "/api/v1/agent/memory"
    def draft(value):
        return {"fact_key": "training_background", "value": value}

    current = client.post(path, json={"kind": "fact", "draft": draft("旧训练背景")}).json()
    captured = []

    class Gateway:
        def chat(self, *, messages, **kwargs):
            captured.append(messages[0]["content"])
            answer = {"segments": [{"type": "text", "text": "需要查询训练数据。"}], "figures": []}
            if len(captured) == 1:
                answer["memory_suggestions"] = [draft("旧建议不能复活")]
            return LlmResponse(json.dumps(answer), [], "stop", {}, "stub")

    monkeypatch.setattr("app.agent.orchestrator.load_llm_config", lambda *_: LlmConfig("unused", "stub"))
    monkeypatch.setitem(client.app.dependency_overrides, get_agent_orchestrator,
                        lambda: AgentOrchestrator(gateway=Gateway()))
    def ask():
        conv = client.post("/api/v1/agent/conversations", json={}).json()["id"]
        result = client.post(f"/api/v1/agent/conversations/{conv}/messages", json={
            "request_key": str(uuid4()), "content": "基于我的背景查近期负荷",
        })
        assert result.json()["assistant"]["state"] == "completed", result.text

    ask()
    proposal = next(row for row in client.get(path, params={"kind": "fact"}).json()["items"] if row["state"] == "proposed")
    updated = client.post(f"{path}/fact/{current['id']}/decision", json={"action": "edit", "draft": draft("已更正背景")})
    assert updated.status_code == 200
    ask()
    assert "已更正背景" in captured[-1] and "旧训练背景" not in captured[-1]
    result = client.post(f"{path}/fact/{updated.json()['id']}/decision", json={"action": "delete"})
    assert result.status_code == 200
    assert client.post(f"{path}/fact/{proposal['id']}/decision", json={"action": "confirm"}).status_code == 409
    ask()
    assert "已更正背景" not in captured[-1] and "旧建议不能复活" not in captured[-1]


def test_plan_feedback_tool_matches_existing_progress_and_rejects_other_users(
    client, seeded_user, second_user, monkeypatch,
):
    from datetime import datetime
    monkeypatch.setattr("app.services.training_plans._now", lambda: datetime(2026, 11, 25, 8, 0))
    base = "/api/v1/agent/plans"
    intent = _save_intent()
    plan_id = _apply(client, intent, _issue(client, intent)).json()["id"]
    for action in ("confirm", "activate"):
        intent = {"action": action, "plan_id": plan_id}
        assert _apply(client, intent, _issue(client, intent)).status_code == 200
    report = client.get(f"{base}/{plan_id}/weeks/1/progress").json()
    registry = get_tool_registry()
    actual = registry.execute("plan_progress", UserContext(seeded_user.id), plan_id=plan_id, week_index=1)
    assert actual.ok and actual.data == {key: value for key, value in report.items() if key != "sessions"}
    foreign = registry.execute("plan_progress", UserContext(second_user.id), plan_id=plan_id, week_index=1)
    assert not foreign.ok and foreign.error_code == "NOT_FOUND"

def test_plan_proposal_persists_preview_and_requires_explicit_plan_actions(client, seeded_user, monkeypatch):
    from datetime import datetime
    monkeypatch.setattr("app.services.training_plans._now", lambda: datetime(2026, 11, 25, 8, 0))
    monkeypatch.setattr("app.agent.orchestrator.load_llm_config", lambda *_: LlmConfig("unused", "stub"))
    goal = client.post("/api/v1/agent/memory", json={
        "kind": "goal", "draft": {"title": "训练目标", "goal_type": "habit"},
    }).json()
    draft = {**_save_intent()["draft"], "goal_id": goal["id"]}

    class Gateway:
        def chat(self, *, messages, **kwargs):
            if messages[-1]["role"] == "user":
                assert f'"goal_id":{goal["id"]}' in messages[0]["content"]
                tool = LlmToolCall("stub", "performance", "{}", {
                    "type": "function", "id": "stub",
                    "function": {"name": "performance", "arguments": "{}"},
                })
                return LlmResponse("", [tool], "tool_calls", {}, "stub")
            payload = json.loads(messages[-1]["content"])
            assert payload["ok"]
            return LlmResponse(json.dumps({
                "segments": [{"type": "text", "text": "请确认草案。"}], "figures": [], "plan_draft": draft,
            }), [], "stop", {}, "stub")

    monkeypatch.setitem(client.app.dependency_overrides, get_agent_orchestrator,
                        lambda: AgentOrchestrator(gateway=Gateway()))
    conv = client.post("/api/v1/agent/conversations", json={}).json()["id"]
    key = str(uuid4())
    path = f"/api/v1/agent/conversations/{conv}/messages"
    assistant = client.post(path, json={"request_key": key, "content": "生成计划草案"}).json()["assistant"]
    preview = assistant["plan_preview"]
    assert preview["draft"]["goal_id"] == goal["id"]
    assert client.get(path, params={"request_key": key}).json()["items"][-1]["plan_preview"] == preview
    assert client.get("/api/v1/agent/plans").json()["items"] == []
    intent = {"action": "save", "request_key": key, "draft": preview["draft"]}
    saved = _apply(client, intent, _issue(client, intent)).json()
    assert saved["status"] == "draft"
    assert client.get(f"/api/v1/agent/plans/by-request/{key}").json() == saved
