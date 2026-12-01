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


def last_success_until(
    user_id: int, db: Session, data_source_id: int, *, limit: int = 20,
) -> datetime | None:
    """该数据源已确认覆盖的时间上界（= 所有完整成功任务的 ``requested_until`` 最大值）。

    只认 ``succeeded``：``partial`` / ``failed`` 的窗口里还有没落库的数据，
    用它当水位会把那批数据永久跳过（任务书 §7.2/§7.3）。``cancelled`` 同理不认。

    必须按 **窗口右端** 而不是"任务创建时间"取最大值（2026-12-01 修正）：
    补历史时创建的是很早的窗口，按创建时间取会把水位**拉回半年前**，
    日常增量于是每天重跑整段历史——实测补录 2024-12/2025-09 之后，
    按创建时间取值会把水位退回 2026-04。
    """
    stmt = (
        select(SyncJob.requested_until, SyncJob.status, SyncJob.checkpoint)
        .where(
            SyncJob.user_id == user_id,
            SyncJob.data_source_id == data_source_id,
            SyncJob.status.in_(("succeeded", "partial")),
            SyncJob.requested_until.is_not(None),
        )
        .order_by(SyncJob.requested_until.desc(), SyncJob.id.desc())
        .limit(limit)
    )
    for until, status, checkpoint in db.execute(stmt):
        if not isinstance(until, datetime):
            continue
        if status == "succeeded":
            return until
        # partial 只在「活动阶段已覆盖完整」时才可作为水位：
        # 训练指标等下游阶段失败不代表活动数据缺失，卡住水位会让每次同步重跑整个回看窗口。
        payload = checkpoint if isinstance(checkpoint, dict) else {}
        coverage = payload.get("coverage")
        if isinstance(coverage, dict) and coverage.get("truncated"):
            # 命中来源条数上限的任务：取数**不完整**，绝不能用它的窗口当水位，
            # 否则被截断掉的活动再也不会被取回（静默丢数据）。
            continue
        stages = payload.get("stages")
        if isinstance(stages, dict) and stages.get("activities") == "complete":
            return until
    return None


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
