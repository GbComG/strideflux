"""Commit the budget hold before dispatch and finalize it independently of chat persistence."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.core.errors import AppError, ErrorCode
from app.repository import agent as agent_repo
from app.models.agent_budget import AgentBudgetCounter as Counter, AgentUsage
from app.repository.training_memory import lock_owner
from app.repository.users import get_settings
from app.services.agent_budget_policy import BudgetPolicy, from_units, to_units
from app.services.agent_cost import PriceSnapshot, PricingUnavailable

_STALE_AFTER = timedelta(minutes=15)
_RETENTION = timedelta(days=365)
_UNCERTAIN = ("reserved", "timeout", "unknown")
_BATCH_SIZE = 200


class BudgetExceeded(AppError):
    status_code = 429
    code = ErrorCode.LLM_BUDGET_EXCEEDED


class BudgetUnavailable(AppError):
    status_code = 503
    code = ErrorCode.LLM_BUDGET_UNAVAILABLE


class AttemptAlreadyRecorded(AppError):
    status_code = 409
    code = ErrorCode.LLM_ATTEMPT_EXISTS


@dataclass(frozen=True)
class ModelAttempt:
    user_id: int
    run_id: str
    number: int
    conversation_id: int | None = None
    message_id: int | None = None
    model_profile_id: int | None = None
    provider_key: str | None = None
    agent_key: str | None = None
    task_key: str | None = None
    route_scope: str | None = None
    required_capabilities: tuple[str, ...] = ()


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def _periods(day: date) -> tuple[tuple[str, str], tuple[str, str]]:
    return ("day", day.isoformat()), ("month", day.isoformat()[:7])


def _counter(user_id: int, period: tuple[str, str]):
    return (
        Counter.user_id == user_id,
        Counter.period_type == period[0],
        Counter.period_key == period[1],
    )


def _locked_owner(db: Session, user_id: int) -> None:
    # First statement writes in SQLite; MySQL serializes all budget writers on the same user row.
    if not lock_owner(user_id, db):
        raise BudgetUnavailable("模型预算的用户记录不可用")


def _check_links(db: Session, attempt: ModelAttempt) -> None:
    if attempt.conversation_id is None and attempt.message_id is None:
        return
    if attempt.conversation_id is None or attempt.message_id is None or agent_repo.assistant(
        attempt.user_id, db, attempt.message_id, conversation_id=attempt.conversation_id,
    ) is None:
        raise BudgetUnavailable("模型台账的会话关联不可用")


def _release(db: Session, usage: AgentUsage, charged: int, now: datetime) -> None:
    previous_charge = usage.cost_units
    delta = charged - previous_charge
    for period in _periods(usage.budget_day):
        result = db.execute(update(Counter).where(
            *_counter(usage.user_id, period), Counter.budget_currency == usage.budget_currency,
            Counter.reserved_units >= usage.reserved_units,
            Counter.spent_units + delta >= 0,
        ).values(
            reserved_units=Counter.reserved_units - usage.reserved_units,
            spent_units=Counter.spent_units + delta,
            updated_at=now,
        ))
        if result.rowcount != 1:
            raise BudgetUnavailable("模型预算预留记录不一致")
    usage.reserved_units = 0
    usage.cost_units = charged
    usage.settled_at = now


def _maintain_owner(db: Session, user_id: int, now: datetime) -> None:
    abandoned = db.scalars(select(AgentUsage).where(
        AgentUsage.user_id == user_id,
        AgentUsage.status.in_(_UNCERTAIN),
        AgentUsage.settled_at.is_(None),
        AgentUsage.created_at <= now - _STALE_AFTER,
    ).order_by(AgentUsage.created_at, AgentUsage.id).limit(_BATCH_SIZE))
    for usage in abandoned:
        reserved = usage.reserved_units
        _release(db, usage, reserved, now)
        usage.status = "abandoned"
        usage.estimated = True
        usage.error_code = usage.error_code or "LLM_OUTCOME_UNKNOWN"
        _record_estimate(usage)
    # Retain counters as aggregates. Keep unresolved records, even when a backlog takes multiple passes.
    expired = list(db.scalars(select(AgentUsage.id).where(
        AgentUsage.user_id == user_id, AgentUsage.settled_at.is_not(None),
        AgentUsage.created_at < now - _RETENTION,
    ).order_by(AgentUsage.created_at, AgentUsage.id).limit(_BATCH_SIZE)))
    if expired:
        db.execute(delete(AgentUsage).where(AgentUsage.user_id == user_id, AgentUsage.id.in_(expired)))


def maintain_agent_budgets() -> None:
    """Run bounded recovery on startup. Active users also get a pass before each call."""
    now = _now()
    with SessionLocal() as db:
        owners = list(db.scalars(select(AgentUsage.user_id).where(
            (
                AgentUsage.status.in_(_UNCERTAIN) & AgentUsage.settled_at.is_(None)
                & (AgentUsage.created_at <= now - _STALE_AFTER)
            ) | (AgentUsage.created_at < now - _RETENTION),
        ).distinct().order_by(AgentUsage.user_id).limit(_BATCH_SIZE)))
    for user_id in owners:
        with SessionLocal.begin() as db:
            _locked_owner(db, user_id)
            _maintain_owner(db, user_id, now)


def _hold(db: Session, user_id: int, day: date, policy: BudgetPolicy, estimate: int, now: datetime) -> bool:
    for period, limit in zip(_periods(day), (policy.day_limit, policy.month_limit), strict=True):
        currency = policy.pricing.budget_currency
        existing = db.scalar(select(Counter).where(*_counter(user_id, period)))
        if existing and existing.budget_currency != currency:
            return False
        if existing is None:
            db.add(Counter(
                user_id=user_id, period_type=period[0], period_key=period[1],
                limit_units=limit, reserved_units=0, spent_units=0, updated_at=now, budget_currency=currency,
            ))
            db.flush()
        updated = db.execute(update(Counter).where(
            *_counter(user_id, period),
            Counter.spent_units + Counter.reserved_units < limit,
            Counter.spent_units + Counter.reserved_units + estimate <= limit,
        ).values(limit_units=limit, reserved_units=Counter.reserved_units + estimate, updated_at=now))
        if updated.rowcount != 1:
            # Some MySQL configurations report changed rows only. A free call still requires a
            # positive remainder, but doesn't need the update to count as a changed row.
            same = estimate == 0 and db.scalar(select(Counter.id).where(
                *_counter(user_id, period), Counter.spent_units + Counter.reserved_units < limit,
            )) is not None
            if not same:
                return False
    return True


def reserve(
    attempt: ModelAttempt, model: str, completion_bound: int, policy: BudgetPolicy | None,
) -> int:
    estimate = 0
    if policy is not None:
        try:
            estimate = to_units(policy.pricing.reserve_budget(policy.prompt_bound, completion_bound).budget)
        except (PricingUnavailable, ValueError):
            policy = None
    try:
        with SessionLocal.begin() as db:
            _locked_owner(db, attempt.user_id)
            now = _now()
            day = now.replace(tzinfo=UTC).astimezone(ZoneInfo("Asia/Shanghai")).date()
            _check_links(db, attempt)
            if db.scalar(select(AgentUsage.id).where(
                AgentUsage.user_id == attempt.user_id, AgentUsage.run_id == attempt.run_id,
                AgentUsage.attempt_no == attempt.number,
            )) is not None:
                raise AttemptAlreadyRecorded("该次模型请求已有台账，请查询原请求")
            _maintain_owner(db, attempt.user_id, now)
            if policy is not None and policy.check_settings:
                settings = get_settings(attempt.user_id, db)
                current = settings.agent_currency_json if settings else None
                if current != policy.stored_settings:
                    policy = None
            anomaly = db.scalar(select(AgentUsage.id).where(
                AgentUsage.user_id == attempt.user_id,
                AgentUsage.error_code == "LLM_USAGE_BOUND_EXCEEDED",
                AgentUsage.estimated.is_(True) | AgentUsage.settled_at.is_(None),
            ).limit(1))
            usage = AgentUsage(
                user_id=attempt.user_id, run_id=attempt.run_id, attempt_no=attempt.number,
                conversation_id=attempt.conversation_id, message_id=attempt.message_id,
                purpose="chat" if attempt.number == 1 else "tool_loop", provider=attempt.provider_key or "unpriced",
                model_profile_id=attempt.model_profile_id, agent_key=attempt.agent_key,
                task_key=attempt.task_key, route_scope=attempt.route_scope,
                model=model[:128], budget_day=day, created_at=now,
                reserved_units=0, cost_units=0, cost_original_units=0, estimated=False,
            )
            if policy is None or anomaly is not None:
                usage.status = usage.error_code = "price_unavailable"
            else:
                _snapshot(usage, policy, completion_bound)
                # Roll back both counters if the second period refuses the hold; keep the rejection row.
                savepoint = db.begin_nested()
                if _hold(db, attempt.user_id, day, policy, estimate, now):
                    savepoint.commit()
                    usage.reserved_units = estimate
                    usage.status = "reserved"
                else:
                    savepoint.rollback()
                    usage.status = usage.error_code = "budget_rejected"
            if usage.status != "reserved":
                usage.settled_at = now
            db.add(usage)
            db.flush()
            record_id, status = usage.id, usage.status
    except SQLAlchemyError:
        raise BudgetUnavailable("无法保存模型预算预留") from None

    if status == "price_unavailable":
        raise BudgetUnavailable("模型缺少有效价目或日月限额，调用已阻止")
    if status == "budget_rejected":
        raise BudgetExceeded("已达到日预算或月预算，调用已阻止")
    return record_id


def _snapshot(usage: AgentUsage, policy: BudgetPolicy, completion_bound: int) -> None:
    pricing = policy.pricing
    usage.provider = policy.provider
    usage.price_version = policy.version
    usage.pricing_snapshot_json = policy.price_metadata()
    usage.currency = pricing.currency
    usage.budget_currency = pricing.budget_currency
    usage.display_currency = pricing.display_currency
    usage.prompt_bound = policy.prompt_bound
    usage.completion_bound = completion_bound
    usage.prompt_price_units = to_units(pricing.prompt_price)
    usage.completion_price_units = to_units(pricing.completion_price)
    usage.cached_price_units = to_units(pricing.cached_price) if pricing.cached_price is not None else None
    if pricing.fx_rate is not None and policy.budget_fx is None:
        usage.fx_rate_units = to_units(pricing.fx_rate)


def _price(usage: AgentUsage) -> PriceSnapshot:
    from decimal import Decimal

    from app.services.agent_cost import OffPeakTier

    metadata = usage.pricing_snapshot_json or {}
    budget_fx = metadata.get("budget_fx")
    display_fx = metadata.get("display_fx")
    rate = from_units(usage.fx_rate_units) if usage.fx_rate_units is not None else None
    if budget_fx and usage.currency != usage.budget_currency:
        rate = Decimal(budget_fx["rate"])
    return PriceSnapshot(
        from_units(usage.prompt_price_units), from_units(usage.completion_price_units), usage.currency,
        from_units(usage.cached_price_units) if usage.cached_price_units is not None else None,
        rate, usage.budget_currency, usage.display_currency,
        Decimal(display_fx["rate"]) if display_fx else None,
        off_peak=_off_peak_tier(metadata, OffPeakTier, Decimal),
    )


def _off_peak_tier(metadata: dict, tier_type, decimal_type):
    """Rebuild the captured time-of-day tariff, or None when the row predates it."""
    tier = metadata.get("off_peak")
    windows = metadata.get("peak_windows")
    if not isinstance(tier, dict) or not isinstance(windows, list) or not windows:
        return None
    try:
        cached = tier.get("cached_input")
        return tier_type(
            decimal_type(tier["input"]), decimal_type(tier["output"]),
            decimal_type(cached) if cached is not None else None,
            tuple((str(window[0]), str(window[1])) for window in windows),
            str(metadata.get("billing_timezone") or "Asia/Shanghai"),
            metadata.get("peak_weekdays_only") is not False,
        )
    except (KeyError, IndexError, TypeError, ValueError, ArithmeticError):
        # A corrupt snapshot must not block settlement: fall back to the captured peak tariff.
        return None


def _utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _record_estimate(usage: AgentUsage) -> None:
    estimate = _price(usage).reserve_budget(usage.prompt_bound, usage.completion_bound)
    usage.cost_original_units = to_units(estimate.original)
    usage.cost_display_units = to_units(estimate.display) if estimate.display is not None else None


def _reported_cost(row: AgentUsage, usage: dict[str, Any]):
    prompt, completion = usage["prompt_tokens"], usage["completion_tokens"]
    prompt_details = usage.get("prompt_tokens_details") or {}
    completion_details = usage.get("completion_tokens_details") or {}
    cached = prompt_details.get("cached_tokens", usage.get("prompt_cache_hit_tokens", 0))
    reasoning = completion_details.get("reasoning_tokens")
    # 分时价目按请求发起时刻（预留行 created_at）选择档位：先预留后结算，档位在调用前就已固定。
    cost = _price(row).settle(prompt, completion, cached, at=_utc(row.created_at))
    if reasoning is not None and (type(reasoning) is not int or not 0 <= reasoning <= completion):
        reasoning = None
    return cost, prompt, completion, cached, reasoning


def finish(
    attempt: ModelAttempt, record_id: int, *, status: str, usage: dict[str, Any] | None = None,
    response_model: str | None = None, error_code: str | None = None, latency_ms: int,
) -> None:
    now = _now()
    overrun = False
    unpriced_overrun = False
    try:
        with SessionLocal.begin() as db:
            _locked_owner(db, attempt.user_id)
            row = db.scalar(select(AgentUsage).where(
                AgentUsage.user_id == attempt.user_id, AgentUsage.id == record_id,
                AgentUsage.run_id == attempt.run_id, AgentUsage.attempt_no == attempt.number,
            ))
            if row is None:
                raise BudgetUnavailable("模型调用台账不存在")
            late = row.status == "abandoned" and row.estimated
            if row.settled_at is not None and (not late or status not in {"success", "failed"}):
                return
            try:
                reported = _reported_cost(row, usage or {}) if status in {"success", "failed"} else None
            except (KeyError, AttributeError, TypeError, ValueError, ArithmeticError):
                reported = None
            tokens = usage or {}
            prompt, completion = tokens.get("prompt_tokens"), tokens.get("completion_tokens")
            unpriced_overrun = reported is None and (
                type(prompt) is int and prompt > row.prompt_bound
                or type(completion) is int and completion > row.completion_bound
            )
            if unpriced_overrun:
                # Keep the conservative hold until recovery and prevent further spend even if a
                # provider broke its declared bounds and the returned amount cannot be priced.
                if not late:
                    row.status = "unknown"
                row.error_code = "LLM_USAGE_BOUND_EXCEEDED"
            elif late and reported is None:
                return
            row.response_model = response_model[:128] if response_model is not None else None
            row.latency_ms = latency_ms
            if not unpriced_overrun:
                row.error_code = error_code
                row.status = status
            if unpriced_overrun:
                pass
            elif status in {"timeout", "unknown"}:
                return
            elif status == "cancelled":
                _release(db, row, 0, now)
                return
            elif reported is None:
                row.estimated = True
                _record_estimate(row)
                _release(db, row, row.reserved_units, now)
            else:
                cost, prompt, completion, cached, reasoning = reported
                row.estimated = False
                row.prompt_tokens, row.completion_tokens, row.cached_tokens = prompt, completion, cached
                row.reasoning_tokens, row.total_tokens = reasoning, prompt + completion
                actual = to_units(cost.budget)
                ceiling = row.cost_units if late else row.reserved_units
                overrun = actual > ceiling or prompt > row.prompt_bound or completion > row.completion_bound
                if overrun:
                    row.error_code = "LLM_USAGE_BOUND_EXCEEDED"
                row.cost_original_units = to_units(cost.original)
                row.cost_display_units = to_units(cost.display) if cost.display is not None else None
                _release(db, row, actual, now)
    except SQLAlchemyError:
        raise BudgetUnavailable("模型请求额度仍已预留，结算暂不可用") from None
    if unpriced_overrun:
        raise BudgetUnavailable("模型用量超出可信上限且无法核算，已停止后续调用")
    if overrun:
        raise BudgetUnavailable("模型实际用量超过可信上限，调用已记账")
