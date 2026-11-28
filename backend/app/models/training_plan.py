"""Versioned training plans and persistent user approvals."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import CheckConstraint, Date, ForeignKey, ForeignKeyConstraint, Index, text
from sqlalchemy.dialects.mysql import DATETIME, INTEGER, JSON, VARCHAR
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.types import BIGINT_U


class TrainingPlan(Base):
    __tablename__ = "training_plans"
    __table_args__ = (
        Index("ux_tp_owner_id", "user_id", "id", unique=True),
        Index("ux_tp_version", "user_id", "plan_group_key", "version", unique=True),
        Index("ux_tp_request", "user_id", "request_key", unique=True),
        CheckConstraint("status IN ('draft','confirmed','active','completed','archived','superseded')", name="status"),
        CheckConstraint("start_date <= end_date AND version > 0", name="range"),
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BIGINT_U, ForeignKey("users.id", name="fk_tp_user", ondelete="CASCADE"))
    goal_id: Mapped[int | None] = mapped_column(BIGINT_U, ForeignKey("training_goals.id", name="fk_tp_goal", ondelete="SET NULL"))
    goal_version: Mapped[int | None] = mapped_column(INTEGER)
    plan_group_key: Mapped[str] = mapped_column(VARCHAR(36))
    version: Mapped[int] = mapped_column(INTEGER)
    request_key: Mapped[str] = mapped_column(VARCHAR(36))
    request_sha256: Mapped[str] = mapped_column(VARCHAR(64))
    title: Mapped[str] = mapped_column(VARCHAR(128))
    cycle_phase: Mapped[str | None] = mapped_column(VARCHAR(16))
    status: Mapped[str] = mapped_column(VARCHAR(16))
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DATETIME)
    confirmed_at: Mapped[datetime | None] = mapped_column(DATETIME)
    activated_at: Mapped[datetime | None] = mapped_column(DATETIME)


class TrainingPlanWeek(Base):
    __tablename__ = "training_plan_weeks"
    __table_args__ = (
        ForeignKeyConstraint(["user_id", "plan_id"], ["training_plans.user_id", "training_plans.id"],
                             name="fk_tpw_plan", ondelete="CASCADE"),
        Index("ux_tpw_owner_id", "user_id", "id", unique=True),
        Index("ux_tpw_index", "user_id", "plan_id", "week_index", unique=True),
        CheckConstraint("week_start <= week_end AND week_index > 0", name="range"),
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BIGINT_U)
    plan_id: Mapped[int] = mapped_column(BIGINT_U)
    week_index: Mapped[int] = mapped_column(INTEGER)
    week_start: Mapped[date] = mapped_column(Date)
    week_end: Mapped[date] = mapped_column(Date)
    volume_target_m: Mapped[int | None] = mapped_column(INTEGER)
    focus: Mapped[str | None] = mapped_column(VARCHAR(128))


class TrainingPlanSession(Base):
    __tablename__ = "training_plan_sessions"
    __table_args__ = (
        ForeignKeyConstraint(["user_id", "week_id"], ["training_plan_weeks.user_id", "training_plan_weeks.id"],
                             name="fk_tps_week", ondelete="CASCADE"),
        Index("ux_tps_index", "user_id", "week_id", "session_index", unique=True),
        Index("ux_tps_activity", "matched_activity_id", unique=True),
        CheckConstraint("session_index > 0", name="index"),
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BIGINT_U)
    week_id: Mapped[int] = mapped_column(BIGINT_U)
    session_index: Mapped[int] = mapped_column(INTEGER)
    session_date: Mapped[date] = mapped_column(Date)
    session_type: Mapped[str] = mapped_column(VARCHAR(32))
    target_distance_m: Mapped[int | None] = mapped_column(INTEGER)
    target_duration_s: Mapped[int | None] = mapped_column(INTEGER)
    target_pace_s_per_km: Mapped[int | None] = mapped_column(INTEGER)
    target_hr_zone: Mapped[str | None] = mapped_column(VARCHAR(8))
    content: Mapped[str | None] = mapped_column(VARCHAR(512))
    matched_activity_id: Mapped[int | None] = mapped_column(
        BIGINT_U, ForeignKey("activities.id", name="fk_tps_matched_activity", ondelete="SET NULL"),
    )
    match_evidence: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    match_revision: Mapped[int] = mapped_column(INTEGER, server_default=text("0"))


class AgentActionConfirmation(Base):
    __tablename__ = "agent_action_confirmations"
    __table_args__ = (
        Index("ux_aac_digest", "user_id", "token_sha256", unique=True),
        Index("idx_aac_expiry", "expires_at"),
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BIGINT_U, ForeignKey("users.id", name="fk_aac_user", ondelete="CASCADE"))
    token_sha256: Mapped[str] = mapped_column(VARCHAR(64))
    action: Mapped[str] = mapped_column(VARCHAR(16))
    payload_sha256: Mapped[str] = mapped_column(VARCHAR(64))
    expected_version: Mapped[int | None] = mapped_column(INTEGER)
    expires_at: Mapped[datetime] = mapped_column(DATETIME)
    consumed_at: Mapped[datetime | None] = mapped_column(DATETIME)
    result_plan_id: Mapped[int | None] = mapped_column(BIGINT_U, ForeignKey("training_plans.id", name="fk_aac_result", ondelete="SET NULL"))


class AgentActionEvent(Base):
    __tablename__ = "agent_action_events"
    __table_args__ = (Index("ux_aae_confirmation", "confirmation_id", unique=True),)

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BIGINT_U, ForeignKey("users.id", name="fk_aae_user", ondelete="CASCADE"))
    plan_id: Mapped[int] = mapped_column(BIGINT_U, ForeignKey("training_plans.id", name="fk_aae_plan", ondelete="CASCADE"))
    confirmation_id: Mapped[int] = mapped_column(
        BIGINT_U, ForeignKey("agent_action_confirmations.id", name="fk_aae_confirmation", ondelete="CASCADE"),
    )
    action: Mapped[str] = mapped_column(VARCHAR(16))
    from_status: Mapped[str | None] = mapped_column(VARCHAR(16))
    to_status: Mapped[str] = mapped_column(VARCHAR(16))
    details_json: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DATETIME)

