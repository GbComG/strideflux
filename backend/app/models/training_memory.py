"""SQLAlchemy mappings for reviewable, versioned training memories."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, text
from sqlalchemy.dialects.mysql import DATETIME, INTEGER, JSON, SMALLINT, VARCHAR
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from app.models.base import Base
from app.models.types import BIGINT_U


class _TrainingMemory:
    _name_prefix: str

    @declared_attr.directive
    def __table_args__(cls):
        prefix = cls._name_prefix
        return (
            CheckConstraint(
                "status IN ('proposed', 'confirmed', 'rejected', 'superseded', 'deleted')",
                name="status",
            ),
            CheckConstraint(
                "source IN ('user', 'device', 'computed', 'agent_inferred')",
                name="source",
            ),
            CheckConstraint(
                "version >= 1 AND (base_version IS NULL OR (base_version >= 1 AND base_version < version))",
                name="versions",
            ),
            CheckConstraint(
                "(status = 'confirmed' AND active_slot IS NOT NULL AND active_slot = 1) "
                "OR (status <> 'confirmed' AND active_slot IS NULL)",
                name="active_slot",
            ),
            Index(f"ux_{prefix}_version", "user_id", "memory_key", "version", unique=True),
            Index(f"ux_{prefix}_active", "user_id", "memory_key", "active_slot", unique=True),
            Index(f"idx_{prefix}_status", "user_id", "status", "id"),
        )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    memory_key: Mapped[str] = mapped_column(VARCHAR(64))
    version: Mapped[int] = mapped_column(INTEGER)
    status: Mapped[str] = mapped_column(VARCHAR(16))
    source: Mapped[str] = mapped_column(VARCHAR(16))
    value_json: Mapped[Any] = mapped_column(JSON(none_as_null=True), nullable=False)
    active_slot: Mapped[int | None] = mapped_column(SMALLINT)
    base_version: Mapped[int | None] = mapped_column(INTEGER)
    created_at: Mapped[datetime] = mapped_column(DATETIME, server_default=text("CURRENT_TIMESTAMP"))
    decided_at: Mapped[datetime | None] = mapped_column(DATETIME)

    @declared_attr
    def user_id(cls) -> Mapped[int]:
        reference = ForeignKey("users.id", ondelete="CASCADE", name=f"fk_{cls._name_prefix}_user")
        return mapped_column(BIGINT_U, reference)

    @declared_attr
    def source_conversation_id(cls) -> Mapped[int | None]:
        reference = ForeignKey(
            "agent_conversations.id", ondelete="SET NULL", name=f"fk_{cls._name_prefix}_conversation",
        )
        return mapped_column(BIGINT_U, reference)

    @declared_attr
    def source_message_id(cls) -> Mapped[int | None]:
        reference = ForeignKey(
            "agent_messages.id", ondelete="SET NULL", name=f"fk_{cls._name_prefix}_message",
        )
        return mapped_column(BIGINT_U, reference)


class TrainingProfileFact(_TrainingMemory, Base):
    __tablename__ = "training_profile_facts"
    _name_prefix = "tpf"


class TrainingGoal(_TrainingMemory, Base):
    __tablename__ = "training_goals"
    _name_prefix = "tg"


class TrainingReview(_TrainingMemory, Base):
    __tablename__ = "training_reviews"
    _name_prefix = "tr"


__all__ = ["TrainingGoal", "TrainingProfileFact", "TrainingReview"]
