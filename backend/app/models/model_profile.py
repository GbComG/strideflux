"""User-owned LLM connections and their explicit route assignments."""

from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, ForeignKeyConstraint, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.dialects.mysql import DATETIME, DECIMAL, VARBINARY
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.types import BIGINT_U


class ModelProfile(Base):
    __tablename__ = "model_profiles"
    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uk_model_profile_name"),
        UniqueConstraint("user_id", "id", name="uk_model_profile_owner_id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BIGINT_U, ForeignKey("users.id", name="fk_model_profile_user", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(64))
    provider_key: Mapped[str] = mapped_column(String(32))
    base_url: Mapped[str | None] = mapped_column(String(512))
    model: Mapped[str | None] = mapped_column(String(128))
    api_key_enc: Mapped[bytes | None] = mapped_column(VARBINARY(2048))
    temperature: Mapped[float | None] = mapped_column(DECIMAL(3, 2))
    max_tokens: Mapped[int | None] = mapped_column(Integer)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("1"))
    legacy_imported: Mapped[bool] = mapped_column(Boolean, server_default=text("0"))
    revision: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    connection_status: Mapped[str | None] = mapped_column(String(32))
    tested_at: Mapped[datetime | None] = mapped_column(DATETIME)
    created_at: Mapped[datetime] = mapped_column(DATETIME, server_default=text("CURRENT_TIMESTAMP"))
    updated_at: Mapped[datetime] = mapped_column(DATETIME, server_default=text("CURRENT_TIMESTAMP"))


class ModelRouteAssignment(Base):
    __tablename__ = "model_routes"
    __table_args__ = (
        UniqueConstraint("user_id", "scope", "agent_key", "task_key", name="uk_model_route_scope"),
        Index("fk_model_route_profile_owner", "user_id", "profile_id"),
        ForeignKeyConstraint(
            ("user_id", "profile_id"), ("model_profiles.user_id", "model_profiles.id"),
            name="fk_model_route_profile_owner", ondelete="RESTRICT",
        ),
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BIGINT_U)
    scope: Mapped[str] = mapped_column(String(8))
    agent_key: Mapped[str] = mapped_column(String(32))
    task_key: Mapped[str] = mapped_column(String(32))
    profile_id: Mapped[int] = mapped_column(BIGINT_U)
