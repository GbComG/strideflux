from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

import json

import httpx
import pytest
from sqlalchemy import delete, select

from app.agent.llm import LlmConfig, LlmGateway, LlmUpstreamError
from app.core.db import SessionLocal
from app.models.agent_budget import AgentBudgetCounter, AgentUsage
from app.services import agent_budget as budget
from app.services.agent_budget_policy import BudgetPolicy, to_units
from app.services.agent_cost import PriceSnapshot

_BASE = "https://synthetic.invalid"
_CONFIG = LlmConfig(base_url=_BASE, model="synthetic", api_key="synthetic-only", max_tokens=10)
_NOW = datetime(2026, 11, 25, 15, 59)
_REPORTED = {"prompt_tokens": 4, "completion_tokens": 6, "prompt_tokens_details": {"cached_tokens": 2}}


def _policy(*, day="20", month="20"):
    return BudgetPolicy(
        "stub", "test-v1", PriceSnapshot(Decimal("1000000"), Decimal("1000000"), "CNY", Decimal("500000")),
        10, to_units(Decimal(day)), to_units(Decimal(month)), 65536,
    )


def _attempt(owner):
    return budget.ModelAttempt(owner, str(uuid4()), 1)


def _rows(model):
    with SessionLocal() as db:
        return db.scalars(select(model).order_by(model.id)).all()


def _call(attempt):
    return LlmGateway().chat(config=_CONFIG, attempt=attempt, messages=[{"role": "user", "content": "stub"}])


def _reply(status=200, usage=_REPORTED):
    return httpx.Response(status, json={
        "model": "synthetic-upstream", "usage": usage,
        "choices": [{"message": {"content": "已完成"}, "finish_reason": "stop"}],
    })


@pytest.fixture(autouse=True)
def frozen(monkeypatch):
    monkeypatch.setattr(budget, "_now", lambda: _NOW)


@pytest.mark.parametrize(("day", "month", "next_day"), [("20", "100", False), ("100", "20", True)])
def test_hard_limits_and_replay_never_dispatch_over_budget(
    seeded_user, second_user, monkeypatch, day, month, next_day,
):
    calls = []
    monkeypatch.setattr("app.agent.llm.load_budget_policy", lambda *_: _policy(day=day, month=month))

    def post(*args, **kwargs):
        calls.append(json.loads(kwargs["content"])["max_tokens"])
        assert sum(row.status == "reserved" for row in _rows(AgentUsage)) == 1
        return _reply()

    monkeypatch.setattr("app.agent.llm.httpx.post", post)
    attempt = _attempt(seeded_user.id)
    assert _call(attempt).content == "已完成"
    with pytest.raises(budget.AttemptAlreadyRecorded):
        _call(attempt)
    if next_day:
        monkeypatch.setattr(budget, "_now", lambda: _NOW + timedelta(minutes=2))
    with pytest.raises(budget.BudgetExceeded):
        _call(_attempt(seeded_user.id))
    second = budget.ModelAttempt(second_user.id, attempt.run_id, attempt.number)
    assert _call(second).model == "synthetic-upstream"
    assert calls == [10, 10]
    rows = _rows(AgentUsage)
    assert [row.status for row in rows] == ["success", "budget_rejected", "success"]
    assert rows[0].cost_units == to_units(Decimal("9"))
    assert (rows[0].prompt_tokens, rows[0].cached_tokens, rows[0].total_tokens) == (4, 2, 10)
    assert {c.period_key for c in _rows(AgentBudgetCounter) if c.user_id == seeded_user.id} == {
        "2026-11", "2026-11-25",
    }


def test_two_transactions_race_for_one_reservation_and_settlement_is_idempotent(seeded_user):
    attempts = [_attempt(seeded_user.id), _attempt(seeded_user.id)]
    gate = Barrier(2)

    def reserve(attempt):
        gate.wait(10)
        try:
            return budget.reserve(attempt, "synthetic", 10, _policy())
        except budget.BudgetExceeded:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        reservations = list(pool.map(reserve, attempts))
    pairs = [(attempt, row_id) for attempt, row_id in zip(attempts, reservations) if row_id is not None]
    [(winner, row_id)] = pairs
    assert {row.reserved_units for row in _rows(AgentBudgetCounter)} == {2_000_000_000}
    for _ in range(2):
        budget.finish(winner, row_id, status="success", usage=_REPORTED, latency_ms=5)
    assert {(row.reserved_units, row.spent_units) for row in _rows(AgentBudgetCounter)} == {(0, 900_000_000)}
    assert len(_rows(AgentUsage)) == 2


@pytest.mark.parametrize(
    ("failure", "state", "reserved", "spent"),
    [
        ("server", "failed", 0, 900_000_000),
        ("missing_usage", "failed", 0, 2_000_000_000),
        ("timeout", "timeout", 2_000_000_000, 0),
        ("network", "unknown", 2_000_000_000, 0),
        ("connect", "cancelled", 0, 0),
    ],
)
def test_transport_failures_are_accounted_and_never_retried(
    seeded_user, monkeypatch, failure, state, reserved, spent,
):
    monkeypatch.setattr("app.agent.llm.load_budget_policy", lambda *_: _policy())
    calls = 0

    def post(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if failure == "timeout":
            raise httpx.ReadTimeout("stub")
        if failure == "network":
            raise httpx.ReadError("stub")
        if failure == "connect":
            raise httpx.ConnectTimeout("stub")
        return _reply(503, None if failure == "missing_usage" else _REPORTED)

    monkeypatch.setattr("app.agent.llm.httpx.post", post)
    attempt = _attempt(seeded_user.id)
    with pytest.raises(LlmUpstreamError):
        _call(attempt)
    with pytest.raises(budget.AttemptAlreadyRecorded):
        _call(attempt)
    [row] = _rows(AgentUsage)
    assert calls == 1 and row.status == state
    assert row.estimated is (failure == "missing_usage")
    assert {(c.reserved_units, c.spent_units) for c in _rows(AgentBudgetCounter)} == {(reserved, spent)}
    if reserved:
        monkeypatch.setattr(budget, "_now", lambda: _NOW + timedelta(minutes=16))
        budget.maintain_agent_budgets()
        [row] = _rows(AgentUsage)
        assert row.status == "abandoned" and row.estimated
        assert row.reserved_units == 0 and row.cost_units == reserved
        for _ in range(2):
            budget.finish(attempt, row.id, status="success", usage=_REPORTED, latency_ms=5)
        [late] = _rows(AgentUsage)
        assert not late.estimated and late.cost_units == 900_000_000
        assert {c.spent_units for c in _rows(AgentBudgetCounter)} == {900_000_000}


def test_refusal_without_price_or_when_preflight_write_fails(seeded_user, monkeypatch):
    def unexpected(*_args, **_kwargs):
        pytest.fail("HTTP dispatch without a committed reservation")

    monkeypatch.setattr("app.agent.llm.httpx.post", unexpected)
    monkeypatch.setenv("RUNNERDATA_AGENT_PRICE_CATALOG", "[]")
    with pytest.raises(budget.BudgetUnavailable):
        _call(_attempt(seeded_user.id))
    [refusal] = _rows(AgentUsage)
    assert refusal.status == "price_unavailable"
    with SessionLocal.begin() as db:
        db.execute(delete(AgentUsage))

    def refuse(*_args):
        from sqlalchemy.exc import OperationalError
        raise OperationalError(None, None, RuntimeError("stub database failure"))

    monkeypatch.setattr("app.agent.llm.load_budget_policy", lambda *_: _policy())
    monkeypatch.setattr(budget, "_hold", refuse)
    with pytest.raises(budget.BudgetUnavailable):
        _call(_attempt(seeded_user.id))
    assert not _rows(AgentUsage) and not _rows(AgentBudgetCounter)


def test_usage_retention_keeps_daily_monthly_aggregate(seeded_user, monkeypatch):
    attempt = _attempt(seeded_user.id)
    row_id = budget.reserve(attempt, "synthetic", 10, _policy())
    budget.finish(attempt, row_id, status="success", usage=_REPORTED, latency_ms=5)
    monkeypatch.setattr(budget, "_now", lambda: _NOW + timedelta(days=366))
    budget.maintain_agent_budgets()
    assert not _rows(AgentUsage)
    assert {row.spent_units for row in _rows(AgentBudgetCounter)} == {900_000_000}


def test_both_api_paths_use_one_budget_with_conversation_association(client, seeded_user, monkeypatch):
    monkeypatch.setenv("RUNNERDATA_LLM_API_KEY", _CONFIG.api_key)
    monkeypatch.setenv("RUNNERDATA_LLM_BASE_URL", _BASE)
    monkeypatch.setenv("RUNNERDATA_LLM_MODEL", _CONFIG.model)
    monkeypatch.setenv("RUNNERDATA_AGENT_DAILY_LIMIT_CNY", "1219")
    monkeypatch.setenv("RUNNERDATA_AGENT_MONTHLY_LIMIT_CNY", "5000")
    monkeypatch.setenv("RUNNERDATA_AGENT_PRICE_CATALOG", (
        '[{"endpoint":"https://synthetic.invalid/chat/completions","model":"synthetic","provider":"stub",'
        '"version":"test-v1","currency":"CNY","provider_prompt_token_ceiling":10,"max_request_bytes":65536,"billed_output_capped_by_max_tokens":true,"prompt_price":"1000000",'
        '"completion_price":"1000000","cached_price":"500000","capabilities":{"tool_calling":true}}]'
    ))
    calls = []
    def post(*_args, **_kwargs):
        calls.append(True)
        return _reply()

    monkeypatch.setattr("app.agent.llm.httpx.post", post)
    lone = {"message": "训练记录"}
    key = {"Idempotency-Key": str(uuid4())}
    assert client.post("/api/v1/agent/chat", json=lone, headers=key).status_code == 200
    duplicate = client.post("/api/v1/agent/chat", json=lone, headers=key)
    assert duplicate.status_code == 409 and duplicate.json()["code"] == "LLM_ATTEMPT_EXISTS"

    conversation = client.post("/api/v1/agent/conversations", json={}).json()
    path = f"/api/v1/agent/conversations/{conversation['id']}/messages"
    first = {"request_key": str(uuid4()), "content": "训练记录"}
    completed = client.post(path, json=first).json()["assistant"]
    assert completed["state"] == "completed"
    assert client.post(path, json=first).json()["assistant"]["id"] == completed["id"]
    second = client.post(path, json={**first, "request_key": str(uuid4())}).json()["assistant"]
    assert (second["state"], second["error_code"]) == ("failed", "LLM_BUDGET_EXCEEDED")
    assert len(calls) == 2
    rows = _rows(AgentUsage)
    assert [(row.status, row.conversation_id, row.message_id) for row in rows] == [
        ("success", None, None), ("success", conversation["id"], completed["id"]),
        ("budget_rejected", conversation["id"], second["id"]),
    ]


def test_request_size_and_unpriced_overrun_stop_dispatch(seeded_user, monkeypatch):
    from dataclasses import replace

    calls = []
    def post(*args, **kwargs):
        calls.append(True)
        return _reply(usage={"prompt_tokens": 2**40, "completion_tokens": 0})

    monkeypatch.setattr("app.agent.llm.httpx.post", post)
    monkeypatch.setattr("app.agent.llm.load_budget_policy", lambda *_: replace(_policy(), max_request_bytes=1))
    with pytest.raises(budget.BudgetUnavailable):
        _call(_attempt(seeded_user.id))
    assert not calls
    monkeypatch.setattr("app.agent.llm.load_budget_policy", lambda *_: _policy(day="100", month="100"))
    with pytest.raises(budget.BudgetUnavailable):
        _call(_attempt(seeded_user.id))
    with pytest.raises(budget.BudgetUnavailable):
        _call(_attempt(seeded_user.id))
    assert calls == [True]
    assert [row.status for row in _rows(AgentUsage)] == ["price_unavailable", "unknown", "price_unavailable"]
    assert {row.reserved_units for row in _rows(AgentBudgetCounter)} == {2_000_000_000}
