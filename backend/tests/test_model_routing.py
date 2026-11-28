import json
from uuid import uuid4

import httpx

from app.agent.orchestrator import AgentOrchestrator
from app.agent.registry import AgentDefinition, TaskDefinition, registry
from app.core.context import UserContext, get_user_context
from app.core.db import SessionLocal
from app.models.agent_budget import AgentUsage
from sqlalchemy import select

from tests.test_model_profiles_api import PATH, _create

ROUTES = "/api/v1/settings/model-routes"
ENDPOINT = "https://example.invalid/v1/chat/completions"


def _assign(client, profile_id, scope="system", agent_key="", task_key=""):
    return client.put(ROUTES, json={
        "scope": scope, "profile_id": profile_id, "agent_key": agent_key, "task_key": task_key,
    })


def _catalog(monkeypatch, models, tool_calling=True):
    monkeypatch.setenv("RUNNERDATA_AGENT_DAILY_LIMIT_CNY", "100")
    monkeypatch.setenv("RUNNERDATA_AGENT_MONTHLY_LIMIT_CNY", "200")
    monkeypatch.setenv("RUNNERDATA_AGENT_PRICE_CATALOG", json.dumps([
        {
            "endpoint": ENDPOINT, "model": model, "provider": "fake", "version": "test",
            "currency": "CNY", "prompt_price": "1", "completion_price": "2",
            "provider_prompt_token_ceiling": 4096, "billed_output_capped_by_max_tokens": True,
            "max_request_bytes": 65536, "capabilities": {"tool_calling": tool_calling},
        }
        for model in models
    ]))


def test_dynamic_catalog_priority_and_user_isolation(client, seeded_user, second_user, monkeypatch):
    monkeypatch.setattr(registry, "_agents", registry._agents.copy())
    registry.register(AgentDefinition("synthetic_agent", "合成 Agent", (
        TaskDefinition("read", "读取"), TaskDefinition("summarize", "总结"),
    )))
    catalog = client.get("/api/v1/settings/model-routing/catalog").json()
    assert [[task["key"] for task in agent["tasks"]] for agent in catalog["agents"] if agent["key"] == "synthetic_agent"] == [
        ["read", "summarize"]
    ]
    system = _create(client, "system", model="system-model")
    agent = _create(client, "agent", model="agent-model")
    task = _create(client, "task", model="task-model")
    _catalog(monkeypatch, ["system-model", "agent-model", "task-model"])
    assert _assign(client, system).status_code == 204
    assert _assign(client, agent, "agent", "synthetic_agent").status_code == 204
    assert _assign(client, task, "task", "synthetic_agent", "summarize").status_code == 204
    assert _assign(client, task, "task", "synthetic_agent", "imaginary").status_code == 422

    requested = []
    def post(endpoint, **kwargs):
        assert endpoint == ENDPOINT
        model = json.loads(kwargs["content"])["model"]
        requested.append(model)
        return httpx.Response(200, json={
            "model": model, "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            "choices": [{"message": {"content": "完成"}, "finish_reason": "stop"}],
        })
    monkeypatch.setattr("app.agent.llm.httpx.post", post)
    runtime = AgentOrchestrator()
    for a, t in (("runnerdata", "chat"), ("synthetic_agent", "read"), ("synthetic_agent", "summarize")):
        with SessionLocal() as db:
            runtime.chat(user_ctx=UserContext(seeded_user.id), db=db, message="你好", agent_key=a, task_key=t)
    assert requested == ["system-model", "agent-model", "task-model"]
    with SessionLocal() as db:
        rows = db.scalars(select(AgentUsage).where(AgentUsage.user_id == seeded_user.id).order_by(AgentUsage.id)).all()
        assert [(row.model_profile_id, row.agent_key, row.task_key, row.route_scope) for row in rows] == [
            (system, "runnerdata", "chat", "system"),
            (agent, "synthetic_agent", "read", "agent"),
            (task, "synthetic_agent", "summarize", "task"),
        ]
    assert client.patch(f"{PATH}/{task}", json={"enabled": False}).status_code == 200
    effective = client.get("/api/v1/settings/model-routing/effective", params={
        "agent_key": "synthetic_agent", "task_key": "summarize",
    }).json()
    assert effective["error_code"] == "LLM_PROFILE_DISABLED"
    assert client.delete(f"{PATH}/{task}").status_code == 409

    client.app.dependency_overrides[get_user_context] = lambda: UserContext(second_user.id)
    try:
        assert _assign(client, system).status_code == 404
        assert client.get(f"{PATH}/{task}").status_code == 404
        assert client.get(ROUTES).json() == []
    finally:
        client.app.dependency_overrides.pop(get_user_context, None)


def test_unknown_required_ability_blocks_before_http(client, seeded_user, monkeypatch):
    profile = _create(client, "unverified")
    assert _assign(client, profile).status_code == 204
    _catalog(monkeypatch, ["model-test"], tool_calling=None)
    seen = []
    monkeypatch.setattr("app.agent.llm.httpx.post", lambda *args, **kwargs: seen.append(args))
    result = client.post("/api/v1/agent/chat", json={"message": "测试"}, headers={"Idempotency-Key": str(uuid4())})
    assert result.status_code == 409
    assert result.json()["code"] == "LLM_CAPABILITY_UNSUPPORTED"
    assert seen == []
    with SessionLocal() as db:
        assert db.scalar(select(AgentUsage.id).where(AgentUsage.user_id == seeded_user.id)) is None
