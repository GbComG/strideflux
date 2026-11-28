"""训练记录、来源、分段、采样流（schema.sql §训练记录）。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Index, Text, UniqueConstraint, text, func
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME, DECIMAL, INTEGER, JSON, SMALLINT, VARCHAR

from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.types import BIGINT_U, TINY01, enum_type

_TS_CREATED = text("CURRENT_TIMESTAMP")
_TS_UPDATED = text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")


class Activity(Base):
    __tablename__ = "activities"
    __table_args__ = (
        Index("idx_act_user_time", "user_id", "started_at"),
        Index("idx_act_user_type_time", "user_id", "activity_type", "started_at"),
        Index("idx_act_user_sim", "user_id", "is_simulated", "started_at"),
        {"comment": "统一训练记录（去重合并后）"},
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BIGINT_U, ForeignKey("users.id", ondelete="CASCADE", name="fk_act_user"), nullable=False
    )
    activity_type: Mapped[str] = mapped_column(VARCHAR(32), nullable=False, comment="内部枚举，来源映射后写入")
    started_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, comment="UTC")
    tz_offset_min: Mapped[int] = mapped_column(SMALLINT, nullable=False, server_default=text("0"))
    duration_s: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    moving_duration_s: Mapped[int | None] = mapped_column(INTEGER(unsigned=True), nullable=True)
    distance_m: Mapped[float] = mapped_column(DECIMAL(12, 2), nullable=False)
    avg_pace_s_per_km: Mapped[float | None] = mapped_column(DECIMAL(8, 2), nullable=True, comment="派生：duration/distance")
    best_pace_s_per_km: Mapped[float | None] = mapped_column(DECIMAL(8, 2), nullable=True)
    avg_hr: Mapped[int | None] = mapped_column(SMALLINT, nullable=True)
    max_hr: Mapped[int | None] = mapped_column(SMALLINT, nullable=True)
    elevation_gain_m: Mapped[float | None] = mapped_column(DECIMAL(8, 2), nullable=True)
    elevation_loss_m: Mapped[float | None] = mapped_column(DECIMAL(8, 2), nullable=True)
    calories: Mapped[int | None] = mapped_column(INTEGER, nullable=True)
    title: Mapped[str | None] = mapped_column(VARCHAR(128), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_simulated: Mapped[int] = mapped_column(TINY01, nullable=False, server_default=text("0"))
    is_manual_edited: Mapped[int] = mapped_column(TINY01, nullable=False, server_default=text("0"))
    manual_override_fields: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="被用户覆盖的字段名数组")
    raw_extras: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="平台独有字段")
    display_source: Mapped[str | None] = mapped_column(
        VARCHAR(16), nullable=True, comment="由主来源派生的展示来源；唯一真相在 activity_sources.is_primary"
    )
    merge_status: Mapped[str] = mapped_column(
        VARCHAR(16), nullable=False, server_default=text("'single'"), comment="single/linked/conflict"
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DATETIME, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_CREATED)
    updated_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_UPDATED, onupdate=func.now())

    sources: Mapped[list["ActivitySource"]] = relationship(
        back_populates="activity", cascade="all, delete-orphan", lazy="selectin"
    )
    laps: Mapped[list["ActivityLap"]] = relationship(back_populates="activity", cascade="all, delete-orphan")
    streams: Mapped[list["ActivityStream"]] = relationship(back_populates="activity", cascade="all, delete-orphan")


class ActivitySource(Base):
    __tablename__ = "activity_sources"
    __table_args__ = (
        UniqueConstraint("user_id", "source_type", "source_record_id", name="uk_src"),
        Index("idx_src_activity", "activity_id"),
        Index("idx_src_ds", "data_source_id"),
        {"comment": "来源记录：一次训练可对多来源"},
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    activity_id: Mapped[int] = mapped_column(
        BIGINT_U, ForeignKey("activities.id", ondelete="CASCADE", name="fk_src_act"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(BIGINT_U, nullable=False)
    data_source_id: Mapped[int | None] = mapped_column(
        BIGINT_U, ForeignKey("data_sources.id", ondelete="SET NULL", name="fk_src_ds"), nullable=True
    )
    source_type: Mapped[str] = mapped_column(enum_type("manual", "coros_mcp", "garmin_mcp"), nullable=False)
    source_record_id: Mapped[str] = mapped_column(VARCHAR(191), nullable=False)
    source_name: Mapped[str | None] = mapped_column(VARCHAR(64), nullable=True)
    raw_payload: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="原始记录，只写不改")
    payload_hash: Mapped[str | None] = mapped_column(CHAR(64), nullable=True)
    match_confidence: Mapped[float | None] = mapped_column(
        DECIMAL(3, 2), nullable=True, comment="跨源匹配置信度（0–1）；同源恒 NULL"
    )
    match_method: Mapped[str | None] = mapped_column(
        VARCHAR(16), nullable=True, comment="fingerprint/time_distance/manual"
    )
    is_primary: Mapped[int] = mapped_column(
        TINY01, nullable=False, server_default=text("0"), comment="每活动至多 1 条主来源；唯一性由部分唯一索引兜底"
    )
    match_status: Mapped[str] = mapped_column(
        VARCHAR(16), nullable=False, server_default=text("'single'"), comment="single/auto/confirmed/rejected/ambiguous"
    )
    started_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_CREATED)
    created_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_CREATED)

    activity: Mapped[Activity] = relationship(back_populates="sources")


class ActivityLap(Base):
    __tablename__ = "activity_laps"
    __table_args__ = (
        UniqueConstraint("activity_id", "lap_index", name="uk_lap"),
        {"comment": "训练分段"},
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    activity_id: Mapped[int] = mapped_column(
        BIGINT_U, ForeignKey("activities.id", ondelete="CASCADE", name="fk_lap_act"), nullable=False
    )
    lap_index: Mapped[int] = mapped_column(SMALLINT, nullable=False)
    distance_m: Mapped[float] = mapped_column(DECIMAL(12, 2), nullable=False)
    duration_s: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    avg_pace_s_per_km: Mapped[float | None] = mapped_column(DECIMAL(8, 2), nullable=True)
    avg_hr: Mapped[int | None] = mapped_column(SMALLINT, nullable=True)
    max_hr: Mapped[int | None] = mapped_column(SMALLINT, nullable=True)
    elevation_gain_m: Mapped[float | None] = mapped_column(DECIMAL(8, 2), nullable=True)

    activity: Mapped[Activity] = relationship(back_populates="laps")


class ActivityStream(Base):
    __tablename__ = "activity_streams"
    __table_args__ = (
        UniqueConstraint("activity_id", "stream_type", "sample_index", name="uk_stream"),
        Index("idx_stream_type", "activity_id", "stream_type"),
        {"comment": "采样序列；返回时按需抽稀"},
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    activity_id: Mapped[int] = mapped_column(
        BIGINT_U, ForeignKey("activities.id", ondelete="CASCADE", name="fk_stream_act"), nullable=False
    )
    stream_type: Mapped[str] = mapped_column(enum_type("gps", "pace", "hr", "elev", "cadence"), nullable=False)
    sample_index: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    t_offset_s: Mapped[int | None] = mapped_column(INTEGER(unsigned=True), nullable=True)
    value: Mapped[float | None] = mapped_column(DECIMAL(10, 3), nullable=True)
    lat: Mapped[float | None] = mapped_column(DECIMAL(9, 6), nullable=True)
    lon: Mapped[float | None] = mapped_column(DECIMAL(9, 6), nullable=True)
    altitude_m: Mapped[float | None] = mapped_column(DECIMAL(8, 2), nullable=True)

    activity: Mapped[Activity] = relationship(back_populates="streams")


__all__ = ["Activity", "ActivitySource", "ActivityLap", "ActivityStream"]
