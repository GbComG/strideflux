"""数据源、同步任务与同步日志仓储（所有方法首参 user_id）。"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.source import DataSource, SyncEvent, SyncJob


def get_data_source(user_id: int, db: Session, data_source_id: int) -> DataSource | None:
    stmt = select(DataSource).where(DataSource.id == data_source_id, DataSource.user_id == user_id)
    return db.scalars(stmt).one_or_none()


def list_data_sources(user_id: int, db: Session) -> list[DataSource]:
    stmt = select(DataSource).where(DataSource.user_id == user_id).order_by(DataSource.id)
    return list(db.scalars(stmt))


def create_data_source(user_id: int, db: Session, **fields) -> DataSource:
    source = DataSource(user_id=user_id, **fields)
    db.add(source)
    db.flush()
    return source


def create_sync_job(
    user_id: int,
    db: Session,
    *,
    data_source_id: int,
    trigger_type: str,
    requested_since: datetime | None = None,
    requested_until: datetime | None = None,
) -> SyncJob:
    job = SyncJob(
        user_id=user_id,
        data_source_id=data_source_id,
        trigger_type=trigger_type,
        status="pending",
        requested_since=requested_since,
        requested_until=requested_until,
    )
    db.add(job)
    db.flush()
    return job


def get_sync_job(user_id: int, db: Session, sync_job_id: int) -> SyncJob | None:
    stmt = select(SyncJob).where(SyncJob.id == sync_job_id, SyncJob.user_id == user_id)
    return db.scalars(stmt).one_or_none()


def list_sync_jobs(user_id: int, db: Session, data_source_id: int | None = None, limit: int = 20) -> list[SyncJob]:
    stmt = select(SyncJob).where(SyncJob.user_id == user_id)
    if data_source_id is not None:
        stmt = stmt.where(SyncJob.data_source_id == data_source_id)
    stmt = stmt.order_by(SyncJob.created_at.desc(), SyncJob.id.desc()).limit(limit)
    return list(db.scalars(stmt))


def mark_job_running(user_id: int, db: Session, job: SyncJob) -> SyncJob:
    job.status = "running"
    job.started_at = datetime.now(UTC).replace(tzinfo=None)
    db.flush()
    return job


def mark_job_finished(
    user_id: int, db: Session, job: SyncJob, *, status: str, error_code: str | None = None,
    error_message: str | None = None,
) -> SyncJob:
    now = datetime.now(UTC).replace(tzinfo=None)
    job.status = status
    job.finished_at = now
    if job.started_at is not None:
        job.duration_ms = int((now - job.started_at).total_seconds() * 1000)
    job.error_code = error_code
    job.error_message = error_message
    db.flush()
    return job


def add_sync_event(
    user_id: int,
    db: Session,
    *,
    sync_job_id: int,
    event_type: str,
    message: str,
    level: str = "info",
    code: str | None = None,
    record_ref: str | None = None,
    payload: dict | None = None,
) -> SyncEvent:
    """写同步日志；先校验任务归属，避免跨用户写日志。"""
    job = get_sync_job(user_id, db, sync_job_id)
    if job is None:
        raise PermissionError(f"sync_job {sync_job_id} 不属于 user {user_id}")
    event = SyncEvent(
        sync_job_id=sync_job_id,
        level=level,
        event_type=event_type,
        code=code,
        message=message[:512],
        record_ref=record_ref,
        payload=payload,
    )
    db.add(event)
    db.flush()
    return event


def list_sync_events(user_id: int, db: Session, sync_job_id: int, limit: int = 200) -> list[SyncEvent] | None:
    if get_sync_job(user_id, db, sync_job_id) is None:
        return None
    stmt = (
        select(SyncEvent)
        .where(SyncEvent.sync_job_id == sync_job_id)
        .order_by(SyncEvent.created_at, SyncEvent.id)
        .limit(limit)
    )
    return list(db.scalars(stmt))
