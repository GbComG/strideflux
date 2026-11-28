"""Currency and cost ledger API, scoped to the authenticated user."""

from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query
from sqlalchemy import select

from app.api.v1.deps import CurrentUser, DbSession
from app.core.errors import ConflictError, ValidationAppError
from app.models.agent_budget import AgentBudgetCounter, AgentUsage
from app.repository import users
from app.repository.training_memory import lock_owner
from app.schemas.agent_currency import CurrencySettings, UsageCost
from app.services.agent_budget_policy import from_units, to_units
from app.services.agent_cost import PricingUnavailable

router = APIRouter(tags=["settings", "agent"])


@router.get("/settings/agent-currency", response_model=CurrencySettings)
def load_currency(user: CurrentUser, db: DbSession) -> CurrencySettings:
    setting = users.get_settings(user.user_id, db)
    return CurrencySettings(**(setting.agent_currency_json or {})) if setting else CurrencySettings()


@router.put("/settings/agent-currency", response_model=CurrencySettings)
def change_currency(user: CurrentUser, db: DbSession, request: CurrencySettings) -> CurrencySettings:
    if request.daily_limit is None or request.monthly_limit is None:
        raise ValidationAppError("请填写日预算和月预算")
    try:
        daily, monthly = [to_units(Decimal(value)) for value in (request.daily_limit, request.monthly_limit)]
    except PricingUnavailable:
        raise ValidationAppError("预算金额超出支持范围") from None
    if not 0 < daily <= monthly:
        raise ValidationAppError("日预算和月预算必须为正，日预算不能超过月预算")
    if not lock_owner(user.user_id, db):
        raise ConflictError("预算账户不可用")
    month = datetime.now(timezone.utc).astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m")
    counter = db.scalar(select(AgentBudgetCounter).where(
        AgentBudgetCounter.user_id == user.user_id,
        AgentBudgetCounter.period_type == "month",
        AgentBudgetCounter.period_key == month,
    ))
    if counter and counter.budget_currency != request.budget_currency:
        raise ConflictError("本月已有预算记录，预算币种可在下一预算周期更换")
    users.upsert_settings(user.user_id, db, {"agent_currency_json": request.model_dump()})
    return request


def _amount(value: int | None) -> str | None:
    return format(from_units(value), "f") if value is not None else None


@router.get("/agent/usage-costs", response_model=list[UsageCost])
def usage_costs(user: CurrentUser, db: DbSession, limit: int = Query(30, ge=1, le=100)) -> list[UsageCost]:
    rows = db.scalars(select(AgentUsage).where(AgentUsage.user_id == user.user_id)
                      .order_by(AgentUsage.id.desc()).limit(limit))
    return [
        UsageCost(
            id=row.id, model=row.model, status=row.status,
            created_at=row.created_at.replace(tzinfo=timezone.utc).isoformat(),
            original_amount=_amount(row.cost_original_units) if row.settled_at and row.currency else None,
            original_currency=row.currency,
            budget_amount=_amount(row.cost_units) if row.settled_at and row.currency else None,
            budget_currency=row.budget_currency,
            display_amount=_amount(row.cost_display_units), display_currency=row.display_currency,
            estimated=row.estimated, prompt_tokens=row.prompt_tokens, completion_tokens=row.completion_tokens,
            pricing_snapshot=row.pricing_snapshot_json,
        )
        for row in rows
    ]
