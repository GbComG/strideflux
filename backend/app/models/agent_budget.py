"""Per-attempt ledger and exact daily/monthly budget amounts."""

from datetime import date, datetime

from sqlalchemy import JSON, BigInteger, Boolean, CheckConstraint, Date, ForeignKey, Index, Integer, String, text
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.types import BIGINT_U


class AgentBudgetCounter(Base):
    __tablename__ = "agent_budget_counters"
    __table_args__ = (
        Index("uk_budget_counter", "user_id", "period_type", "period_key", unique=True),
        CheckConstraint("period_type IN ('day', 'month')", name="period"),
        CheckConstraint("limit_units > 0 AND reserved_units >= 0 AND spent_units >= 0", name="amounts"),
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BIGINT_U, ForeignKey("users.id", ondelete="CASCADE"))
    period_type: Mapped[str] = mapped_column(String(8))
    period_key: Mapped[str] = mapped_column(String(10))
    limit_units: Mapped[int] = mapped_column(BigInteger)
    reserved_units: Mapped[int] = mapped_column(BigInteger)
    spent_units: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(DATETIME)
    budget_currency: Mapped[str] = mapped_column(String(3), server_default=text("'CNY'"))


class AgentUsage(Base):
    __tablename__ = "agent_usage"
    __table_args__ = (
        Index("ix_usage_profile_day", "user_id", "model_profile_id", "budget_day"),
        Index("ix_usage_task_day", "user_id", "agent_key", "task_key", "budget_day"),
        Index("uk_usage_attempt", "user_id", "run_id", "attempt_no", unique=True),
        Index("ix_usage_user_day", "user_id", "budget_day"),
        Index("ix_usage_user_created", "user_id", "created_at"),
        Index("ix_usage_model", "user_id", "provider", "model", "budget_day"),
        Index("ix_usage_recovery", "status", "created_at", "id"),
        Index("ix_usage_retention", "created_at", "id"),
        CheckConstraint(
            "status IN ('reserved','success','failed','timeout','cancelled','unknown',"
            "'budget_rejected','price_unavailable','abandoned')",
            name="status",
        ),
        CheckConstraint("reserved_units >= 0 AND cost_units >= 0 AND cost_original_units >= 0", name="amounts"),
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BIGINT_U, ForeignKey("users.id", ondelete="CASCADE"))
    run_id: Mapped[str] = mapped_column(String(36))
    attempt_no: Mapped[int] = mapped_column(Integer)
    conversation_id: Mapped[int | None] = mapped_column(
        BIGINT_U, ForeignKey("agent_conversations.id", ondelete="SET NULL")
    )
    message_id: Mapped[int | None] = mapped_column(BIGINT_U, ForeignKey("agent_messages.id", ondelete="SET NULL"))
    purpose: Mapped[str] = mapped_column(String(16))
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(128))
    response_model: Mapped[str | None] = mapped_column(String(128))
    price_version: Mapped[str | None] = mapped_column(String(32))
    currency: Mapped[str | None] = mapped_column(String(3))
    prompt_price_units: Mapped[int | None] = mapped_column(BigInteger)
    completion_price_units: Mapped[int | None] = mapped_column(BigInteger)
    cached_price_units: Mapped[int | None] = mapped_column(BigInteger)
    fx_rate_units: Mapped[int | None] = mapped_column(BigInteger)
    prompt_bound: Mapped[int | None] = mapped_column(Integer)
    completion_bound: Mapped[int | None] = mapped_column(Integer)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    cached_tokens: Mapped[int | None] = mapped_column(Integer)
    reasoning_tokens: Mapped[int | None] = mapped_column(Integer)
    total_tokens: Mapped[int | None] = mapped_column(Integer)
    reserved_units: Mapped[int] = mapped_column(BigInteger)
    cost_units: Mapped[int] = mapped_column(BigInteger)
    cost_original_units: Mapped[int] = mapped_column(BigInteger)
    estimated: Mapped[bool] = mapped_column(Boolean)
    status: Mapped[str] = mapped_column(String(24))
    error_code: Mapped[str | None] = mapped_column(String(32))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    budget_day: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DATETIME)
    settled_at: Mapped[datetime | None] = mapped_column(DATETIME)
    model_profile_id: Mapped[int | None] = mapped_column(BIGINT_U)
    agent_key: Mapped[str | None] = mapped_column(String(32))
    task_key: Mapped[str | None] = mapped_column(String(32))
    route_scope: Mapped[str | None] = mapped_column(String(8))
    pricing_snapshot_json: Mapped[dict | None] = mapped_column(JSON)
    budget_currency: Mapped[str] = mapped_column(String(3), server_default=text("'CNY'"))
    display_currency: Mapped[str | None] = mapped_column(String(3))
    cost_display_units: Mapped[int | None] = mapped_column(BigInteger)
