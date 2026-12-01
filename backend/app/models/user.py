"""用户、身体指标档案、用户设置（schema.sql §用户与画像）。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, String, text, func
from sqlalchemy.dialects.mysql import BIGINT, DATETIME, DECIMAL, INTEGER, JSON, SMALLINT, VARBINARY, VARCHAR

from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.types import BIGINT_U, TINY01, TINY_PLAIN, enum_type

_TS_CREATED = text("CURRENT_TIMESTAMP")
_TS_UPDATED = text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")


class User(Base):
    __tablename__ = "users"
    __table_args__ = {"comment": "用户主体；MVP 单用户但全链路带 user_id"}

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(VARCHAR(64), nullable=False, unique=True)
    email: Mapped[str | None] = mapped_column(VARCHAR(128), nullable=True, unique=True)
    password_hash: Mapped[str | None] = mapped_column(
        VARCHAR(255), nullable=True, comment="MVP 单用户可为空；多用户启用时必填"
    )
    is_active: Mapped[int] = mapped_column(TINY01, nullable=False, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_CREATED)
    updated_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_UPDATED, onupdate=func.now())

    profile: Mapped["UserProfile"] = relationship(back_populates="user", uselist=False, lazy="selectin")
    settings: Mapped["UserSettings"] = relationship(back_populates="user", uselist=False, lazy="selectin")


class UserProfile(Base):
    __tablename__ = "user_profiles"
    __table_args__ = {"comment": "生理基线：心率分析的前置条件"}

    user_id: Mapped[int] = mapped_column(
        BIGINT_U, ForeignKey("users.id", ondelete="CASCADE", name="fk_profiles_user"), primary_key=True
    )
    display_name: Mapped[str | None] = mapped_column(VARCHAR(64), nullable=True)
    weight_kg: Mapped[float | None] = mapped_column(DECIMAL(5, 2), nullable=True)
    height_cm: Mapped[int | None] = mapped_column(SMALLINT, nullable=True)
    birth_year: Mapped[int | None] = mapped_column(SMALLINT, nullable=True)
    hr_max: Mapped[int | None] = mapped_column(SMALLINT, nullable=True, comment="最大心率，用于区间计算")
    hr_rest: Mapped[int | None] = mapped_column(SMALLINT, nullable=True, comment="静息心率")
    hr_lthr: Mapped[int | None] = mapped_column(
        SMALLINT, nullable=True, comment="乳酸阈心率；hr_zone_model=lthr 时必需"
    )
    timezone: Mapped[str] = mapped_column(
        VARCHAR(64), nullable=False, server_default=text("'Asia/Shanghai'"), comment="IANA 时区标识"
    )
    hr_zone_model: Mapped[str] = mapped_column(
        enum_type("percent_max", "karvonen", "lthr", "manual"), nullable=False,
        default="karvonen", server_default=text("'percent_max'"),
    )
    hr_zones_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="五区上下界")
    preferred_units: Mapped[str] = mapped_column(
        enum_type("metric", "imperial"), nullable=False, server_default=text("'metric'")
    )
    week_start: Mapped[int] = mapped_column(TINY_PLAIN, nullable=False, server_default=text("1"), comment="1=周一")
    exclude_simulated: Mapped[int] = mapped_column(
        TINY01, nullable=False, server_default=text("1"), comment="统计默认排除模拟数据"
    )
    custom_activity_types: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_CREATED)
    updated_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_UPDATED, onupdate=func.now())

    user: Mapped[User] = relationship(back_populates="profile")


class UserSettings(Base):
    __tablename__ = "user_settings"
    __table_args__ = {"comment": "用户界面、分析与大模型设置"}

    user_id: Mapped[int] = mapped_column(
        BIGINT_U, ForeignKey("users.id", ondelete="CASCADE", name="fk_settings_user"), primary_key=True
    )
    preferences_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    agent_currency_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    llm_base_url: Mapped[str | None] = mapped_column(VARCHAR(512), nullable=True)
    llm_model: Mapped[str | None] = mapped_column(VARCHAR(128), nullable=True)
    llm_api_key_enc: Mapped[bytes | None] = mapped_column(
        VARBINARY(2048), nullable=True, comment="LLM API Key 加密存储，禁止明文"
    )
    llm_temperature: Mapped[float | None] = mapped_column(DECIMAL(3, 2), nullable=True)
    llm_max_tokens: Mapped[int | None] = mapped_column(INTEGER, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_CREATED)
    updated_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_UPDATED, onupdate=func.now())

    user: Mapped[User] = relationship(back_populates="settings")


__all__ = ["User", "UserProfile", "UserSettings"]
