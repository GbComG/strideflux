"""端到端：设置页保存的配置必须真的被 Agent 使用（Fake Provider，无真实请求）。

覆盖「只让设置页显示成功、实际仍用旧模型」这一类缺陷。
"""

from __future__ import annotations

import json
from uuid import uuid4

import httpx

SYNTHETIC_KEY = "sk-synthetic-e2e-0003"
BASE = "https://api.example.com/v1"
CATALOG = json.dumps([{
    "endpoint": f"{BASE}/chat/completions", "model": "demo-model", "provider": "stub",
    "version": "test-v1", "currency": "CNY", "provider_prompt_token_ceiling": 1000,
    "max_request_bytes": 65536, "billed_output_capped_by_max_tokens": True,
    "prompt_price": "1000", "completion_price": "1000",
    "capabilities": {"tool_calling": True},
}])


def _chat(client):
    return client.post(
        "/api/v1/agent/chat",
        json={"message": "你好"},
        headers={"Idempotency-Key": str(uuid4())},
    )


def test_saved_configuration_drives_the_agent_request(client, seeded_user, monkeypatch):
    monkeypatch.setenv("RUNNERDATA_AGENT_DAILY_LIMIT_CNY", "1000")
    monkeypatch.setenv("RUNNERDATA_AGENT_MONTHLY_LIMIT_CNY", "5000")
    monkeypatch.setenv("RUNNERDATA_AGENT_PRICE_CATALOG", CATALOG)
    for name in ("RUNNERDATA_LLM_BASE_URL", "RUNNERDATA_LLM_MODEL", "RUNNERDATA_LLM_API_KEY",
                 "LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    assert client.put("/api/v1/settings/llm", json={
        "base_url": BASE, "model": "demo-model", "api_key": SYNTHETIC_KEY,
    }).status_code == 200

    seen = {}

    def post(url, **kwargs):
        seen["url"] = url
        seen["headers"] = kwargs["headers"]
        seen["payload"] = json.loads(kwargs["content"])
        return httpx.Response(200, json={
            "model": "demo-model", "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            "choices": [{"message": {"content": "你好，我是 RunnerData Agent。"}, "finish_reason": "stop"}],
        })

    monkeypatch.setattr("app.agent.llm.httpx.post", post)
    response = _chat(client)

    assert response.status_code == 200
    assert seen["url"] == f"{BASE}/chat/completions"
    assert seen["payload"]["model"] == "demo-model"
    assert seen["headers"]["Authorization"] == f"Bearer {SYNTHETIC_KEY}"
    assert SYNTHETIC_KEY not in response.text


def test_after_delete_the_agent_reports_missing_config_and_makes_no_request(client, seeded_user, monkeypatch):
    monkeypatch.setenv("RUNNERDATA_LLM_BASE_URL", BASE)
    monkeypatch.setenv("RUNNERDATA_LLM_MODEL", "demo-model")
    monkeypatch.setenv("RUNNERDATA_LLM_API_KEY", SYNTHETIC_KEY)
    assert client.delete("/api/v1/settings/llm").status_code == 200

    # 删除后环境变量兜底仍生效，这里显式清掉，验证纯粹的「未配置」路径。
    for name in ("RUNNERDATA_LLM_BASE_URL", "RUNNERDATA_LLM_MODEL", "RUNNERDATA_LLM_API_KEY",
                 "LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    calls = []
    monkeypatch.setattr("app.agent.llm.httpx.post", lambda *a, **k: calls.append(1))
    response = _chat(client)

    assert response.status_code == 409
    assert response.json()["code"] == "LLM_NOT_CONFIGURED"
    assert calls == []
