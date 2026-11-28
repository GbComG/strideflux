"""Exercise persisted budget/display currency with fake rates and no provider traffic."""
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models.agent_budget import AgentBudgetCounter
from app.services import agent_budget, fx_rates
from app.services.agent_budget_policy import QuoteUnavailable, load_budget_policy
from app.services.model_catalog import OPENAI

SETTINGS = "/api/v1/settings/agent-currency"


def test_usd_quote_cny_budget_jpy_display_snapshot(client, seeded_user, monkeypatch):
    class FakeFX:
        def quote(self, base, target, now):
            rates = {("USD", "CNY"): "7.123456789012", ("USD", "JPY"): "150.75"}
            rate = rates.get((base, target))
            return fx_rates.FxQuote(base, target, Decimal(rate), "synthetic-test", now, now) if rate else None

    monkeypatch.setattr(fx_rates, "get_fx_provider", FakeFX)
    selection = {"budget_currency": "CNY", "display_currency": "JPY", "daily_limit": "100", "monthly_limit": "200"}
    assert client.put(SETTINGS, json=selection).status_code == 200
    policy = load_budget_policy(OPENAI, "gpt-4.1-mini", "openai", seeded_user.id)
    attempt = agent_budget.ModelAttempt(seeded_user.id, str(uuid4()), 1)
    ident = agent_budget.reserve(attempt, "gpt-4.1-mini", 10, policy)

    # A provider change after dispatch must not affect settlement.
    monkeypatch.setattr(fx_rates, "get_fx_provider", fx_rates.UnapprovedFxProvider)
    agent_budget.finish(attempt, ident, status="success", latency_ms=1,
                        usage={"prompt_tokens": 1200, "completion_tokens": 10})
    agent_budget.finish(attempt, ident, status="success", latency_ms=1,
                        usage={"prompt_tokens": 1200, "completion_tokens": 10})
    ledger = client.get("/api/v1/agent/usage-costs").json()[0]
    assert ledger["original_amount"] == "0.00049600"
    assert ledger["budget_amount"] == "0.00353323"
    assert ledger["display_amount"] == "0.07477200"
    assert ledger["pricing_snapshot"]["budget_fx"]["rate"] == "7.123456789012"
    assert ledger["pricing_snapshot"]["display_fx"]["source"] == "synthetic-test"
    assert client.put(SETTINGS, json={**selection, "budget_currency": "EUR"}).status_code == 409
    assert client.put(SETTINGS, json={**selection, "display_currency": "EUR"}).status_code == 200
    assert client.get("/api/v1/agent/usage-costs").json()[0] == ledger
    with SessionLocal() as db:
        counters = list(db.scalars(select(AgentBudgetCounter).where(
            AgentBudgetCounter.user_id == seeded_user.id)))
        assert [(row.spent_units, row.reserved_units, row.budget_currency) for row in counters] == [
            (353323, 0, "CNY"), (353323, 0, "CNY"),
        ]


def test_unknown_rate_and_stale_settings_block(client, seeded_user, monkeypatch):
    data = {"budget_currency": "JPY", "display_currency": "KRW", "daily_limit": "100", "monthly_limit": "200"}
    assert client.put(SETTINGS, json={**data, "budget_currency": "CHF"}).status_code == 422
    assert client.put(SETTINGS, json=data).status_code == 200
    with pytest.raises(QuoteUnavailable) as missing:
        load_budget_policy(OPENAI, "gpt-4.1-mini", "openai", seeded_user.id)
    assert missing.value.status == "fx_missing"
    assert client.put(SETTINGS, json={**data, "budget_currency": "USD"}).status_code == 200
    old_policy = load_budget_policy(OPENAI, "gpt-4.1-mini", "openai", seeded_user.id)
    assert old_policy.pricing.display_rate is None
    assert client.put(SETTINGS, json={**data, "budget_currency": "USD", "daily_limit": "1"}).status_code == 200
    with pytest.raises(agent_budget.BudgetUnavailable):
        agent_budget.reserve(agent_budget.ModelAttempt(seeded_user.id, str(uuid4()), 1),
                             "gpt-4.1-mini", 8, old_policy)
