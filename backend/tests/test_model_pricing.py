import json
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models.agent_budget import AgentBudgetCounter, AgentUsage
from app.services import model_catalog
from app.services.agent_budget_policy import QuoteUnavailable, load_budget_policy
from tests.test_model_profiles_api import PATH, _create
from tests.test_model_routing import ROUTES, _assign


def _caps(monkeypatch, daily="1"):
    monkeypatch.setenv("RUNNERDATA_AGENT_DAILY_LIMIT_CNY", daily)
    monkeypatch.setenv("RUNNERDATA_AGENT_MONTHLY_LIMIT_CNY", "5")


def _chat(client):
    return client.post("/api/v1/agent/chat", json={"message": "你好"}, headers={"Idempotency-Key": str(uuid4())})


def test_exact_endpoint_alias_ambiguity_and_currency(monkeypatch):
    _caps(monkeypatch)
    item = model_catalog.OFFICIAL_MODELS[0]
    alias = "synthetic-official-alias"
    unverified = replace(item, model="synthetic-unverified-model", billing_verified=False)
    entry = replace(item, aliases=(alias,))
    monkeypatch.setattr(model_catalog, "OFFICIAL_MODELS", (*model_catalog.OFFICIAL_MODELS[1:], entry, unverified))
    exact = load_budget_policy(model_catalog.DASHSCOPE, item.model, "dashscope")
    matched = load_budget_policy(model_catalog.DASHSCOPE, alias, "dashscope")
    assert matched.pricing == exact.pricing
    assert (matched.provider, matched.version, matched.official_model) == (exact.provider, exact.version, exact.official_model)
    assert matched.budget_fx.source == exact.budget_fx.source == "identity"
    for endpoint, model, provider, reason in (
        ("https://example.invalid/compatible-mode/v1/chat/completions", item.model, "dashscope", "unknown"),
        (model_catalog.DASHSCOPE, item.model, "openai", "provider_mismatch"),
        (model_catalog.DASHSCOPE, item.model.removesuffix("-25"), "dashscope", "unknown"),
        (model_catalog.OPENAI, "gpt-4.1-mini", "openai", "fx_missing"),
        (model_catalog.DASHSCOPE, unverified.model, "dashscope", "billing_unverified"),
    ):
        with pytest.raises(QuoteUnavailable) as declined:
            load_budget_policy(endpoint, model, provider)
        assert declined.value.status == reason
    monkeypatch.setattr(model_catalog, "OFFICIAL_MODELS", (entry, replace(entry, model="ambiguous")))
    with pytest.raises(QuoteUnavailable) as declined:
        load_budget_policy(model_catalog.DASHSCOPE, alias, "dashscope")
    assert declined.value.status == "ambiguous"


def test_deepseek_time_of_day_tariff_is_verifiable(monkeypatch):
    """deepseek-flash 的峰谷价目与高峰窗口都已核对，因此计费时间可确认。"""
    _caps(monkeypatch)
    policy = load_budget_policy(model_catalog.DEEPSEEK[0], "deepseek-flash", "deepseek")
    assert policy.provider == "deepseek" and policy.official_model.model == "deepseek-flash"
    assert (policy.pricing.prompt_price, policy.pricing.completion_price) == (Decimal("2"), Decimal("8"))
    assert policy.pricing.cached_price == Decimal("0.04")
    tier = policy.pricing.off_peak
    assert (tier.prompt_price, tier.completion_price, tier.cached_price) == (
        Decimal("1"), Decimal("4"), Decimal("0.02"),
    )
    assert tier.peak_windows == (("09:00", "12:00"), ("14:00", "18:00"))
    assert tier.timezone == "Asia/Shanghai" and tier.weekdays_only is True
    metadata = policy.price_metadata()
    assert metadata["off_peak"] == {"input": "1", "output": "4", "cached_input": "0.02"}
    assert metadata["peak_windows"] == [["09:00", "12:00"], ["14:00", "18:00"]]
    assert metadata["billing_timezone"] == "Asia/Shanghai"


def test_deepseek_without_peak_windows_is_still_unverified(monkeypatch):
    """只有空闲价目、没有高峰窗口时，计费时间依旧无法确认，必须失败关闭。"""
    _caps(monkeypatch)
    entry = next(item for item in model_catalog.OFFICIAL_MODELS if item.model == "deepseek-flash")
    monkeypatch.setattr(model_catalog, "OFFICIAL_MODELS", (replace(entry, peak_windows=()),))
    with pytest.raises(QuoteUnavailable) as declined:
        load_budget_policy(model_catalog.DEEPSEEK[0], "deepseek-flash", "deepseek")
    assert declined.value.status == "billing_unverified"


def test_official_gateway_budget_and_independent_history(client, seeded_user, monkeypatch):
    item = model_catalog.OFFICIAL_MODELS[0]
    profile = _create(client, "official", provider=item.provider, model=item.model,
                      base_url=model_catalog.DASHSCOPE.removesuffix("/chat/completions"))
    assert _assign(client, profile).status_code == 204
    seen = []
    def post(endpoint, **kwargs):
        assert endpoint == model_catalog.DASHSCOPE
        seen.append(json.loads(kwargs["content"]))
        with SessionLocal() as db:
            reserved = db.scalar(select(AgentUsage).where(
                AgentUsage.user_id == seeded_user.id, AgentUsage.status == "reserved",
            ))
            assert reserved.model_profile_id == profile
            assert reserved.reserved_units > 640
        return httpx.Response(200, json={
            "model": item.model, "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            "choices": [{"message": {"content": "你好"}, "finish_reason": "stop"}],
        })
    monkeypatch.setattr("app.agent.llm.httpx.post", post)
    _caps(monkeypatch, "0.01")
    assert _chat(client).status_code == 429
    assert seen == []
    _caps(monkeypatch)
    assert _chat(client).status_code == 200
    assert [payload["model"] for payload in seen] == [item.model]
    assert client.patch(f"{PATH}/{profile}", json={"model": "synthetic-replaced-model"}).status_code == 200
    assert client.delete(ROUTES, params={"scope": "system"}).status_code == 204
    assert client.delete(f"{PATH}/{profile}").status_code == 204
    new_profile = _create(client, "new")
    assert new_profile != profile
    with SessionLocal() as db:
        rows = db.scalars(select(AgentUsage).where(AgentUsage.user_id == seeded_user.id).order_by(AgentUsage.id)).all()
        assert [row.status for row in rows] == ["budget_rejected", "success"]
        row = rows[-1]
        assert (row.model_profile_id, row.provider, row.model, row.agent_key, row.task_key) == (
            profile, item.provider, item.model, "runnerdata", "chat",
        )
        assert (row.prompt_tokens, row.completion_tokens, row.total_tokens) == (3, 2, 5)
        assert row.price_version == model_catalog.VERSION
        assert row.pricing_snapshot_json["source_url"] == item.source
        assert row.pricing_snapshot_json["basis"] == "official_reference"
        assert row.pricing_snapshot_json["input"] == item.input_price
        assert row.cost_units == row.cost_original_units == 640
        assert row.currency == "CNY" and row.reserved_units == 0 and row.latency_ms is not None
        counters = db.scalars(select(AgentBudgetCounter).where(AgentBudgetCounter.user_id == seeded_user.id)).all()
        assert [(counter.spent_units, counter.reserved_units) for counter in counters] == [(640, 0), (640, 0)]


def test_unverified_currency_fails_before_provider(client, seeded_user, monkeypatch):
    _caps(monkeypatch)
    profile = _create(client, "usd", provider="openai", model="gpt-4.1-mini",
                      base_url=model_catalog.OPENAI.removesuffix("/chat/completions"))
    assert _assign(client, profile).status_code == 204
    calls = []
    monkeypatch.setattr("app.agent.llm.httpx.post", lambda *a, **k: calls.append(a))
    response = _chat(client)
    assert response.status_code == 503
    assert response.json()["code"] == "LLM_BUDGET_UNAVAILABLE"
    assert "汇率" in response.json()["message"]
    assert calls == []
    with SessionLocal() as db:
        row = db.scalar(select(AgentUsage).where(AgentUsage.user_id == seeded_user.id))
        assert row.status == "price_unavailable" and row.model_profile_id == profile
        assert row.cost_units == 0 and row.pricing_snapshot_json is None
