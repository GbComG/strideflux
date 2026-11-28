"""连接测试：错误分类、预算前置阻断、密钥不外泄。

全部走 Fake Transport（替换 app.agent.llm.httpx.post），不发起任何真实供应商请求。
"""

from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models.agent_budget import AgentUsage

SYNTHETIC_KEY = "sk-synthetic-connection-test-0002"
BASE = "https://api.example.com/v1"

CATALOG = json.dumps([{
    "endpoint": f"{BASE}/chat/completions", "model": "demo-model", "provider": "stub",
    "version": "test-v1", "currency": "CNY", "provider_prompt_token_ceiling": 1000,
    "max_request_bytes": 65536, "billed_output_capped_by_max_tokens": True,
    "prompt_price": "1000", "completion_price": "1000",
}])


@pytest.fixture()
def configured(client, seeded_user):
    response = client.put("/api/v1/settings/llm", json={
        "base_url": BASE, "model": "demo-model", "api_key": SYNTHETIC_KEY,
    })
    assert response.status_code == 200
    return response


@pytest.fixture()
def priced(monkeypatch):
    monkeypatch.setenv("RUNNERDATA_AGENT_DAILY_LIMIT_CNY", "1000")
    monkeypatch.setenv("RUNNERDATA_AGENT_MONTHLY_LIMIT_CNY", "5000")
    monkeypatch.setenv("RUNNERDATA_AGENT_PRICE_CATALOG", CATALOG)


def _ok_reply():
    return httpx.Response(200, json={
        "model": "demo-model", "usage": {"prompt_tokens": 2, "completion_tokens": 1},
        "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
    })


def _test(client):
    response = client.post("/api/v1/settings/llm/test")
    assert response.status_code == 200
    assert SYNTHETIC_KEY not in response.text
    return response.json()


def test_success_reports_model_and_goes_through_budget(client, configured, priced, monkeypatch):
    calls = []

    def post(*_args, **kwargs):
        calls.append(kwargs["content"])
        return _ok_reply()

    monkeypatch.setattr("app.agent.llm.httpx.post", post)
    body = _test(client)

    assert (body["status"], body["model"]) == ("ok", "demo-model")
    assert body["error_type"] is None
    assert len(calls) == 1
    payload = json.loads(calls[0])
    # 连接测试只申请很小的完成上限，不允许撑大真实额度
    assert payload["max_tokens"] == 8
    assert SYNTHETIC_KEY.encode() not in calls[0]

    with SessionLocal() as db:
        rows = db.scalars(select(AgentUsage)).all()
    assert len(rows) == 1
    assert rows[0].run_id.startswith("ct-")
    # 台账 run_id 列是 String(36)：MySQL 严格模式超出会 1406，SQLite 不会。
    assert len(rows[0].run_id) <= 36
    assert rows[0].status == "success"


@pytest.mark.parametrize(("status_code", "expected", "http_status"), [
    (401, "auth_failed", 401),
    (403, "auth_failed", 403),
    (404, "model_not_found", 404),
    (429, "rate_limited", 429),
    (500, "provider_error", 500),
    (400, "provider_error", 400),
])
def test_upstream_status_maps_to_stable_error_type(
    client, configured, priced, monkeypatch, status_code, expected, http_status,
):
    monkeypatch.setattr(
        "app.agent.llm.httpx.post",
        lambda *a, **k: httpx.Response(status_code, json={"error": {"message": "upstream"}}),
    )
    body = _test(client)
    assert body["status"] == expected
    assert body["http_status"] == http_status
    assert SYNTHETIC_KEY not in body["message"]


def test_connect_and_timeout_are_distinguished(client, configured, priced, monkeypatch):
    def boom(*_a, **_k):
        raise httpx.ConnectError("no route")

    monkeypatch.setattr("app.agent.llm.httpx.post", boom)
    assert _test(client)["status"] == "network_unreachable"

    def slow(*_a, **_k):
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr("app.agent.llm.httpx.post", slow)
    assert _test(client)["status"] == "timeout"


def test_reachable_but_incompatible_response_is_bad_response(client, configured, priced, monkeypatch):
    monkeypatch.setattr(
        "app.agent.llm.httpx.post",
        lambda *a, **k: httpx.Response(200, json={"model": "demo-model"}),
    )
    body = _test(client)
    assert body["status"] == "bad_response"


def test_unpriced_route_is_blocked_before_any_http(client, configured, monkeypatch):
    calls = []
    monkeypatch.setattr("app.agent.llm.httpx.post", lambda *a, **k: calls.append(1))
    monkeypatch.delenv("RUNNERDATA_AGENT_PRICE_CATALOG", raising=False)

    body = _test(client)
    assert body["status"] == "budget_unavailable"
    assert body["error_type"] == "LLM_BUDGET_UNAVAILABLE"
    assert calls == []


def test_exhausted_budget_blocks_before_any_http(client, configured, monkeypatch):
    calls = []
    monkeypatch.setattr("app.agent.llm.httpx.post", lambda *a, **k: calls.append(1))
    monkeypatch.setenv("RUNNERDATA_AGENT_PRICE_CATALOG", CATALOG)
    monkeypatch.setenv("RUNNERDATA_AGENT_DAILY_LIMIT_CNY", "0.00000001")
    monkeypatch.setenv("RUNNERDATA_AGENT_MONTHLY_LIMIT_CNY", "0.00000001")

    body = _test(client)
    assert body["status"] == "budget_exceeded"
    assert calls == []


def test_missing_configuration_is_reported_without_network(client, seeded_user, monkeypatch):
    for name in ("RUNNERDATA_LLM_BASE_URL", "RUNNERDATA_LLM_MODEL", "RUNNERDATA_LLM_API_KEY",
                 "LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    calls = []
    monkeypatch.setattr("app.agent.llm.httpx.post", lambda *a, **k: calls.append(1))
    body = _test(client)
    assert body["status"] == "config_missing"
    assert calls == []
