"""负责人 DeepSeek 配置（大肥鱼 / deepseek-flash）的隔离复现与预算安全回归。

复现的用户场景（正式库不参与，全部使用临时 SQLite + Mock Provider）：
1. 模型配置已保存并启用，但从未分配为全局默认模型 → Agent 只报「尚未配置可用模型」。
2. 分配为默认后 → 当前端点账单币种/计费时间无法确认 → budget_unavailable。
3. 修复后：日/月预算上限已配置时，模型通过可用性检查、预算预留、Mock 调用、结算与台账写入。

所有断言都以「Mock Provider 实际请求次数」为准：任何预算失败都必须为零次。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models.agent_budget import AgentUsage
from app.services import agent_budget, model_catalog
from app.services.agent_budget_policy import load_budget_policy

from tests.test_model_profiles_api import PATH, _create
from tests.test_model_routing import ROUTES, _assign

DEEPSEEK_BASE = "https://api.deepseek.com"
SETTINGS = "/api/v1/settings/agent-currency"
EFFECTIVE = "/api/v1/settings/model-routing/effective"


def _profile(client, name="大肥鱼"):
    return _create(
        client, name, provider="deepseek", model="deepseek-flash", base_url=DEEPSEEK_BASE,
    )


def _limits(client, daily="5", monthly="30"):
    response = client.put(SETTINGS, json={
        "budget_currency": "CNY", "display_currency": "CNY",
        "daily_limit": daily, "monthly_limit": monthly,
    })
    assert response.status_code == 200, response.text


def _chat(client):
    return client.post(
        "/api/v1/agent/chat", json={"message": "你好"},
        headers={"Idempotency-Key": str(uuid4())},
    )


def _reply(content="你好，我是模拟回答"):
    return httpx.Response(200, json={
        "model": "deepseek-flash",
        "usage": {"prompt_tokens": 1200, "completion_tokens": 800, "total_tokens": 2000},
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
    })


@pytest.fixture()
def provider(monkeypatch):
    calls: list[bytes] = []

    def post(endpoint, **kwargs):
        calls.append(kwargs["content"])
        return _reply()

    monkeypatch.setattr("app.agent.llm.httpx.post", post)
    return calls


def test_enabled_but_unassigned_profile_is_reported_precisely(client, seeded_user, provider):
    """已启用但路由被清空 → 明确报路由缺失，而不是笼统的「尚未配置可用模型」。"""
    created = _profile(client)
    assert client.delete(ROUTES, params={"scope": "system"}).status_code == 204
    body = client.get(EFFECTIVE, params={"agent_key": "runnerdata", "task_key": "chat"}).json()
    assert body["profile_id"] is None
    assert body["error_code"] == "LLM_ROUTE_MISSING"
    assert "全局默认模型" in body["message"]
    assert created is not None

    response = _chat(client)
    assert response.status_code == 409
    assert response.json()["code"] == "LLM_ROUTE_MISSING"
    assert provider == []


def test_first_profile_becomes_the_global_default(client, seeded_user):
    created = _profile(client)
    library = client.get(PATH).json()
    assert library["default_profile_id"] == created
    assert client.get(EFFECTIVE, params={"agent_key": "runnerdata", "task_key": "chat"}).json()["error_code"] is None


def test_deepseek_route_is_priced_and_callable(client, seeded_user, provider, monkeypatch):
    """deepseek-flash 的峰谷价目可确认：可用性检查通过、预留、调用、结算、台账完整。"""
    _profile(client)
    _limits(client)
    effective = client.get(EFFECTIVE, params={"agent_key": "runnerdata", "task_key": "chat"}).json()
    assert effective["price_status"] == "available", effective
    assert effective["price_message"] is None

    peak = datetime(2026, 11, 30, 2, 0, tzinfo=UTC)  # 周一 10:00 北京时间，高峰
    monkeypatch.setattr(agent_budget, "_now", lambda: peak.replace(tzinfo=None, microsecond=0))
    response = _chat(client)
    assert response.status_code == 200, response.text
    assert len(provider) == 1

    with SessionLocal() as db:
        row = db.scalar(select(AgentUsage).where(AgentUsage.user_id == seeded_user.id))
        # 高峰：输入 2 元/M、输出 8 元/M → (1200*2 + 800*8) / 1e6 = 0.0088 元 = 880000 units
        assert row.status == "success"
        assert (row.prompt_tokens, row.completion_tokens) == (1200, 800)
        assert row.cost_units == 880000
        assert row.pricing_snapshot_json["off_peak"]["input"] == "1"
        assert row.pricing_snapshot_json["peak_windows"] == [["09:00", "12:00"], ["14:00", "18:00"]]


def test_off_peak_weekend_is_charged_at_half_price(client, seeded_user, provider, monkeypatch):
    _profile(client)
    _limits(client)
    weekend = datetime(2026, 11, 29, 4, 0, tzinfo=UTC)  # 周日 12:00 北京时间 → 空闲时段
    monkeypatch.setattr(agent_budget, "_now", lambda: weekend.replace(tzinfo=None, microsecond=0))
    assert _chat(client).status_code == 200
    with SessionLocal() as db:
        row = db.scalar(select(AgentUsage).where(AgentUsage.user_id == seeded_user.id))
        # 空闲：输入 1 元/M、输出 4 元/M → (1200*1 + 800*4) / 1e6 = 0.0044 元 = 440000 units
        assert row.cost_units == 440000
        # 预留按高峰上限提交，结算后释放差额
        assert row.reserved_units == 0


def test_missing_budget_limits_fail_closed_before_provider(client, seeded_user, provider):
    _profile(client)
    response = _chat(client)
    assert response.status_code == 503
    assert response.json()["code"] == "LLM_BUDGET_UNAVAILABLE"
    assert "预算" in response.json()["message"]
    assert provider == []
    with SessionLocal() as db:
        row = db.scalar(select(AgentUsage).where(AgentUsage.user_id == seeded_user.id))
        assert row.status == "price_unavailable" and row.cost_units == 0


def test_exhausted_limit_blocks_deepseek_before_provider(client, seeded_user, provider):
    _profile(client)
    _limits(client, daily="0.00000001", monthly="0.00000001")
    response = _chat(client)
    assert response.status_code == 429
    assert response.json()["code"] == "LLM_BUDGET_EXCEEDED"
    assert provider == []


def test_unverified_endpoint_still_fails_closed(monkeypatch):
    """没有可信计费依据的端点仍必须失败关闭（不得因为支持峰谷价就放宽验证）。"""
    entry = next(item for item in model_catalog.OFFICIAL_MODELS if item.model == "deepseek-flash")
    unverified = model_catalog.OfficialModel(**{
        **_as_kwargs(entry), "billing_verified": False,
    })
    monkeypatch.setattr(model_catalog, "OFFICIAL_MODELS", (unverified,))
    from app.services.agent_budget_policy import QuoteUnavailable

    with pytest.raises(QuoteUnavailable) as declined:
        load_budget_policy(model_catalog.DEEPSEEK[0], "deepseek-flash", "deepseek")
    assert declined.value.status == "billing_unverified"


def _as_kwargs(entry):
    from dataclasses import fields

    return {field.name: getattr(entry, field.name) for field in fields(entry)}
