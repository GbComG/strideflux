"""数据源、同步任务、同步日志、导入文件（schema.sql §数据源与同步）。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Index, UniqueConstraint, text, func
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME, INTEGER, JSON, VARBINARY, VARCHAR

from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.types import BIGINT_U, TINY01, enum_type

_TS_CREATED = text("CURRENT_TIMESTAMP")
_TS_UPDATED = text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")

SOURCE_TYPES = ("manual", "coros_mcp", "garmin_mcp")
TRIGGER_TYPES = ("manual", "agent", "scheduled", "manual_import")
SYNC_STATUSES = ("pending", "running", "succeeded", "partial", "failed", "cancelled")
SOURCE_STATUSES = (
    "unconfigured",
    "configured",
    "connecting",
    "connected",
    "syncing",
    "sync_failed",
    "reauthorization_required",
    "disabled",
)


class DataSource(Base):
    __tablename__ = "data_sources"
    __table_args__ = (
        UniqueConstraint("user_id", "source_type", "name", name="uk_ds"),
        {"comment": "数据源实例配置"},
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BIGINT_U, ForeignKey("users.id", ondelete="CASCADE", name="fk_ds_user"), nullable=False
    )
    source_type: Mapped[str] = mapped_column(enum_type(*SOURCE_TYPES), nullable=False)
    name: Mapped[str] = mapped_column(VARCHAR(64), nullable=False)
    implementation: Mapped[str | None] = mapped_column(VARCHAR(64), nullable=True, comment="同一平台的不同 MCP 实现标识")
    config_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="地址/协议/非敏感参数")
    credentials_enc: Mapped[bytes | None] = mapped_column(VARBINARY(2048), nullable=True, comment="AES-GCM 密文，禁止明文")
    status: Mapped[str] = mapped_column(enum_type(*SOURCE_STATUSES), nullable=False, server_default=text("'unconfigured'"))
    is_enabled: Mapped[int] = mapped_column(TINY01, nullable=False, server_default=text("0"))
    schedule_enabled: Mapped[int] = mapped_column(
        TINY01, nullable=False, server_default=text("0"), comment="定时同步，默认关闭"
    )
    schedule_cron: Mapped[str | None] = mapped_column(VARCHAR(64), nullable=True)
    incremental_supported: Mapped[int | None] = mapped_column(TINY01, nullable=True)
    last_connected_at: Mapped[datetime | None] = mapped_column(DATETIME, nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DATETIME, nullable=True)
    last_sync_result: Mapped[str | None] = mapped_column(VARCHAR(255), nullable=True)
    watermark_at: Mapped[datetime | None] = mapped_column(DATETIME, nullable=True, comment="增量水位：最后一条记录时间")
    created_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_CREATED)
    updated_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_UPDATED, onupdate=func.now())

    jobs: Mapped[list["SyncJob"]] = relationship(back_populates="data_source", cascade="all, delete-orphan")


class SyncJob(Base):
    __tablename__ = "sync_jobs"
    __table_args__ = (
        Index("idx_job_ds", "data_source_id", "created_at"),
        Index("idx_job_user", "user_id", "created_at"),
        {"comment": "同步任务状态与统计"},
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BIGINT_U, nullable=False)
    data_source_id: Mapped[int] = mapped_column(
        BIGINT_U, ForeignKey("data_sources.id", ondelete="CASCADE", name="fk_job_ds"), nullable=False
    )
    trigger_type: Mapped[str] = mapped_column(enum_type(*TRIGGER_TYPES), nullable=False)
    status: Mapped[str] = mapped_column(enum_type(*SYNC_STATUSES), nullable=False, server_default=text("'pending'"))
    requested_since: Mapped[datetime | None] = mapped_column(DATETIME, nullable=True)
    requested_until: Mapped[datetime | None] = mapped_column(DATETIME, nullable=True)
    checkpoint: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="游标+水位，用于续跑")
    fetched: Mapped[int] = mapped_column(INTEGER, nullable=False, server_default=text("0"))
    created_count: Mapped[int] = mapped_column(INTEGER, nullable=False, server_default=text("0"))
    updated_count: Mapped[int] = mapped_column(INTEGER, nullable=False, server_default=text("0"))
    merged_count: Mapped[int] = mapped_column(INTEGER, nullable=False, server_default=text("0"))
    skipped_duplicate: Mapped[int] = mapped_column(INTEGER, nullable=False, server_default=text("0"))
    skipped_invalid: Mapped[int] = mapped_column(INTEGER, nullable=False, server_default=text("0"))
    failed_records: Mapped[int] = mapped_column(INTEGER, nullable=False, server_default=text("0"))
    pages: Mapped[int] = mapped_column(INTEGER, nullable=False, server_default=text("0"))
    duration_ms: Mapped[int | None] = mapped_column(INTEGER, nullable=True)
    error_code: Mapped[str | None] = mapped_column(VARCHAR(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(VARCHAR(512), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DATETIME, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DATETIME, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_CREATED)

    data_source: Mapped[DataSource] = relationship(back_populates="jobs")
    events: Mapped[list["SyncEvent"]] = relationship(back_populates="job", cascade="all, delete-orphan")


class SyncEvent(Base):
    __tablename__ = "sync_events"
    __table_args__ = (
        Index("idx_evt_job", "sync_job_id", "created_at"),
        {"comment": "同步日志明细（已脱敏）"},
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    sync_job_id: Mapped[int] = mapped_column(
        BIGINT_U, ForeignKey("sync_jobs.id", ondelete="CASCADE", name="fk_evt_job"), nullable=False
    )
    level: Mapped[str] = mapped_column(
        enum_type("info", "warning", "error"), nullable=False, server_default=text("'info'")
    )
    event_type: Mapped[str] = mapped_column(
        VARCHAR(32), nullable=False, comment="connect/discover/page/normalize/dedup/insert/retry/resumed/error"
    )
    code: Mapped[str | None] = mapped_column(VARCHAR(64), nullable=True)
    message: Mapped[str] = mapped_column(VARCHAR(512), nullable=False)
    record_ref: Mapped[str | None] = mapped_column(VARCHAR(191), nullable=True)
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="已脱敏")
    created_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_CREATED)

    job: Mapped[SyncJob] = relationship(back_populates="events")


class ImportedFile(Base):
    __tablename__ = "imported_files"
    __table_args__ = (
        Index("idx_file_user", "user_id", "created_at"),
        {"comment": "导入文件元信息"},
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BIGINT_U, ForeignKey("users.id", ondelete="CASCADE", name="fk_file_user"), nullable=False
    )
    sync_job_id: Mapped[int | None] = mapped_column(BIGINT_U, nullable=True)
    file_name: Mapped[str] = mapped_column(VARCHAR(255), nullable=False)
    file_size: Mapped[int] = mapped_column(BIGINT, nullable=False)
    file_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    file_format: Mapped[str] = mapped_column(enum_type("csv", "json"), nullable=False)
    mapping_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    total_rows: Mapped[int | None] = mapped_column(INTEGER, nullable=True)
    success_rows: Mapped[int | None] = mapped_column(INTEGER, nullable=True)
    failed_rows: Mapped[int | None] = mapped_column(INTEGER, nullable=True)
    skipped_rows: Mapped[int | None] = mapped_column(INTEGER, nullable=True)
    error_summary: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_CREATED)


__all__ = [
    "DataSource",
    "SyncJob",
    "SyncEvent",
    "ImportedFile",
    "SOURCE_TYPES",
    "TRIGGER_TYPES",
    "SYNC_STATUSES",
    "SOURCE_STATUSES",
]
