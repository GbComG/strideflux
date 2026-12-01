"""训练记录仓储：所有方法首参 user_id，禁止无作用域查询。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models.activity import Activity, ActivityLap, ActivitySource, ActivityStream
from app.schemas.activity import ActivityCreate, ActivityPatch, ActivityQuery


def _utc_naive(value: datetime) -> datetime:
    """库里统一存 UTC naive（DATETIME 列），入参带时区先换算。"""
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def list_activities(user_id: int, db: Session, query: ActivityQuery) -> tuple[list[Activity], int]:
    stmt = select(Activity).where(Activity.user_id == user_id, Activity.deleted_at.is_(None))
    if query.start:
        stmt = stmt.where(Activity.started_at >= _utc_naive(query.start))
    if query.end:
        bound = _utc_naive(query.end)
        stmt = stmt.where(Activity.started_at < bound if query.end_exclusive else Activity.started_at <= bound)
    if query.activity_type:
        stmt = stmt.where(Activity.activity_type == query.activity_type)
    if query.distance_min is not None:
        stmt = stmt.where(Activity.distance_m >= query.distance_min)
    if query.distance_max is not None:
        stmt = stmt.where(Activity.distance_m <= query.distance_max)
    if query.pace_min is not None:
        stmt = stmt.where(Activity.avg_pace_s_per_km >= query.pace_min)
    if query.pace_max is not None:
        stmt = stmt.where(Activity.avg_pace_s_per_km <= query.pace_max)
    if query.hr_min is not None:
        stmt = stmt.where(Activity.avg_hr >= query.hr_min)
    if query.hr_max is not None:
        stmt = stmt.where(Activity.avg_hr <= query.hr_max)
    if query.q:
        like = f"%{query.q}%"
        stmt = stmt.where(or_(Activity.title.like(like), Activity.note.like(like)))
    if not query.include_simulated:
        stmt = stmt.where(Activity.is_simulated == 0)

    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    stmt = stmt.order_by(Activity.started_at.desc(), Activity.id.desc())
    stmt = stmt.offset((query.page - 1) * query.page_size).limit(query.page_size)
    return list(db.scalars(stmt).unique()), int(total)


def get_activity(user_id: int, db: Session, activity_id: int) -> Activity | None:
    stmt = select(Activity).where(
        Activity.id == activity_id, Activity.user_id == user_id, Activity.deleted_at.is_(None)
    )
    return db.scalars(stmt).unique().one_or_none()


def create_activity(user_id: int, db: Session, payload: ActivityCreate) -> Activity:
    data: dict[str, Any] = payload.model_dump(exclude_none=True)
    started_at = _utc_naive(data.pop("started_at"))
    is_simulated = 1 if data.pop("is_simulated", False) else 0
    activity = Activity(
        user_id=user_id,
        started_at=started_at,
        is_simulated=is_simulated,
        is_manual_edited=0,
        **data,
    )
    activity.avg_pace_s_per_km = _derive_pace(payload.duration_s, payload.distance_m)
    db.add(activity)
    db.flush()
    return activity


def update_activity(user_id: int, db: Session, activity_id: int, patch: ActivityPatch) -> Activity | None:
    activity = get_activity(user_id, db, activity_id)
    if activity is None:
        return None
    changed = patch.model_dump(exclude_unset=True)
    overrides = set(activity.manual_override_fields or [])
    for key, value in changed.items():
        if key == "is_simulated":
            setattr(activity, key, 1 if value else 0)
        else:
            setattr(activity, key, value)
        overrides.add(key)
    activity.manual_override_fields = sorted(overrides)
    activity.is_manual_edited = 1
    if {"duration_s", "distance_m"} & changed.keys():
        activity.avg_pace_s_per_km = _derive_pace(activity.duration_s, float(activity.distance_m))
    db.flush()
    return activity


def soft_delete_activity(user_id: int, db: Session, activity_id: int) -> bool:
    activity = get_activity(user_id, db, activity_id)
    if activity is None:
        return False
    activity.deleted_at = datetime.now(UTC).replace(tzinfo=None)
    db.flush()
    return True


def list_laps(user_id: int, db: Session, activity_id: int) -> list[ActivityLap] | None:
    if get_activity(user_id, db, activity_id) is None:
        return None
    stmt = select(ActivityLap).where(ActivityLap.activity_id == activity_id).order_by(ActivityLap.lap_index)
    return list(db.scalars(stmt))


def list_sources_of_activity(user_id: int, db: Session, activity_id: int) -> list[ActivitySource]:
    stmt = (
        select(ActivitySource)
        .where(ActivitySource.activity_id == activity_id, ActivitySource.user_id == user_id)
        .order_by(ActivitySource.fetched_at)
    )
    return list(db.scalars(stmt))


def list_streams(
    user_id: int, db: Session, activity_id: int, stream_type: str, max_points: int = 500
) -> list[ActivityStream] | None:
    if get_activity(user_id, db, activity_id) is None:
        return None
    stmt = (
        select(ActivityStream)
        .where(ActivityStream.activity_id == activity_id, ActivityStream.stream_type == stream_type)
        .order_by(ActivityStream.sample_index)
    )
    rows = list(db.scalars(stmt))
    if len(rows) <= max_points or max_points <= 0:
        return rows
    step = max(1, len(rows) // max_points)
    sampled = rows[::step]
    return sampled[:max_points]


def page_stream(
    user_id: int, db: Session, activity_id: int, stream_type: str, *, limit: int, after_index: int | None,
) -> list[ActivityStream]:
    query = select(ActivityStream).join(Activity).where(
        Activity.user_id == user_id, Activity.deleted_at.is_(None),
        ActivityStream.activity_id == activity_id, ActivityStream.stream_type == stream_type,
    )
    if after_index is not None:
        query = query.where(ActivityStream.sample_index > after_index)
    return list(db.scalars(query.order_by(ActivityStream.sample_index).limit(limit)))



def _derive_pace(duration_s: int, distance_m: float) -> float | None:
    if not distance_m or distance_m <= 0:
        return None
    return round(duration_s / (distance_m / 1000.0), 2)


def get_recorded_activities(user_id: int, db: Session, ids: set[int]) -> dict[int, Activity]:
    if not ids:
        return {}
    query = select(Activity).where(
        Activity.user_id == user_id, Activity.id.in_(ids),
        Activity.deleted_at.is_(None), Activity.is_simulated == 0,
    )
    return {row.id: row for row in db.scalars(query).unique()}


def stream_summaries(
    user_id: int, db: Session, activity_id: int, stream_type: str | None = None,
) -> list[dict]:
    """每个采样流的聚合摘要（次数/最小/最大/均值/时间跨度）。

    为什么需要：逐点读取一次只能取一种流，模型为了看 4 种流要调 4 次以上
    （实测某回合调了 41 次 `activity_stream`）。摘要模式让"先看一眼形状"变成 1 次调用。
    """
    from sqlalchemy import func

    query = (
        select(
            ActivityStream.stream_type,
            func.count(ActivityStream.id),
            func.min(ActivityStream.value),
            func.max(ActivityStream.value),
            func.avg(ActivityStream.value),
            func.min(ActivityStream.t_offset_s),
            func.max(ActivityStream.t_offset_s),
        )
        .join(Activity, Activity.id == ActivityStream.activity_id)
        .where(
            Activity.user_id == user_id,
            Activity.deleted_at.is_(None),
            ActivityStream.activity_id == activity_id,
        )
        .group_by(ActivityStream.stream_type)
        .order_by(ActivityStream.stream_type)
    )
    if stream_type is not None:
        query = query.where(ActivityStream.stream_type == stream_type)
    return [
        {
            "stream_type": row[0],
            "samples": int(row[1]),
            "min": float(row[2]) if row[2] is not None else None,
            "max": float(row[3]) if row[3] is not None else None,
            "avg": round(float(row[4]), 3) if row[4] is not None else None,
            "t_start_s": row[5],
            "t_end_s": row[6],
        }
        for row in db.execute(query)
    ]
