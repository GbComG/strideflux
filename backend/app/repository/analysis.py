"""分析查询的投影仓储。

只读取活动摘要列，不加载 Activity.sources/laps/streams 关系，也不读取逐秒数据
（个人最佳的分段读取是唯一的按需例外，见 ``list_pb_laps``）。
统计边界由服务层转换为 UTC 半开区间 [start, end)，本层不再做 <= 兼容。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from app.models.activity import Activity, ActivityLap, ActivitySource, ActivityStream

MAX_ACTIVITY_SCAN = 100_000
MAX_LAP_SCAN = 200_000
MAX_HR_STREAM_SCAN = 500_000
_LAP_QUERY_CHUNK = 500


@dataclass(frozen=True, slots=True)
class ActivityProjection:
    id: int
    started_at: datetime  # UTC naive（库内约定）
    duration_s: int
    moving_duration_s: int | None
    distance_m: Decimal
    avg_hr: object  # SQLite can return legacy REAL or TEXT values from SMALLINT.
    activity_type: str = "running"


def _utc_naive(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def list_activity_projections(
    user_id: int,
    db: Session,
    *,
    start: datetime,
    end: datetime,
    activity_types: tuple[str, ...] | None,
    include_simulated: bool,
) -> list[ActivityProjection]:
    """返回用户范围内的活动摘要投影，超上限明确拒绝而不是静默截断。"""
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("统计边界必须带时区")
    if end <= start:
        raise ValueError("统计结束时间必须晚于开始时间")
    if activity_types == ():
        raise ValueError("至少需要一个运动类型")

    stmt = (
        select(
            Activity.id,
            Activity.started_at,
            Activity.duration_s,
            Activity.moving_duration_s,
            Activity.distance_m,
            Activity.avg_hr,
            Activity.activity_type,
        )
        .where(
            Activity.user_id == user_id,
            Activity.deleted_at.is_(None),
            Activity.started_at >= _utc_naive(start),
            Activity.started_at < _utc_naive(end),
        )
        .order_by(Activity.started_at, Activity.id)
        .limit(MAX_ACTIVITY_SCAN + 1)
    )
    if activity_types is not None:
        stmt = stmt.where(Activity.activity_type.in_(activity_types))
    if not include_simulated:
        stmt = stmt.where(Activity.is_simulated == 0)

    rows = db.execute(stmt).all()
    if len(rows) > MAX_ACTIVITY_SCAN:
        raise ValueError(f"统计范围内活动数超过安全上限 {MAX_ACTIVITY_SCAN}")

    return [
        ActivityProjection(
            id=row.id,
            started_at=row.started_at,
            duration_s=int(row.duration_s),
            moving_duration_s=(
                int(row.moving_duration_s) if row.moving_duration_s is not None else None
            ),
            distance_m=Decimal(str(row.distance_m)),
            avg_hr=row.avg_hr,
            activity_type=row.activity_type,
        )
        for row in rows
    ]


def activity_window_sources(
    user_id: int, db: Session, *, start: datetime, end: datetime, activity_types: tuple[str, ...],
) -> list[str]:
    in_window = (Activity.user_id == user_id, Activity.deleted_at.is_(None),
                 Activity.is_simulated == 0, Activity.activity_type.in_(activity_types),
                 Activity.started_at >= _utc_naive(start), Activity.started_at < _utc_naive(end))
    query = (select(ActivitySource.source_type).join(Activity)
             .where(*in_window, ActivitySource.user_id == user_id).distinct().order_by(ActivitySource.source_type))
    sources = set(db.scalars(query))
    linked = exists().where(ActivitySource.activity_id == Activity.id, ActivitySource.user_id == user_id)
    if db.scalar(select(exists().where(*in_window, ~linked))):
        sources.add("unattributed")
    return sorted(sources)


@dataclass(frozen=True, slots=True)
class PbActivityProjection:
    """个人最佳只需的摘要列；不包含心率、来源等无关字段。"""

    id: int
    started_at: datetime  # UTC naive（库内约定）
    duration_s: int
    distance_m: Decimal
    activity_type: str


@dataclass(frozen=True, slots=True)
class PbLapProjection:
    activity_id: int
    lap_index: int
    distance_m: Decimal
    duration_s: int


def _apply_activity_filters(
    stmt,
    *,
    user_id: int,
    start: datetime | None,
    end: datetime | None,
    activity_types: tuple[str, ...],
    include_simulated: bool,
):
    stmt = stmt.where(Activity.user_id == user_id, Activity.deleted_at.is_(None))
    if start is not None:
        stmt = stmt.where(Activity.started_at >= _utc_naive(start))
    if end is not None:
        stmt = stmt.where(Activity.started_at < _utc_naive(end))
    if activity_types:
        stmt = stmt.where(Activity.activity_type.in_(activity_types))
    if not include_simulated:
        stmt = stmt.where(Activity.is_simulated == 0)
    return stmt


def list_pb_activities(
    user_id: int,
    db: Session,
    *,
    start: datetime | None,
    end: datetime | None,
    activity_types: tuple[str, ...],
    include_simulated: bool,
) -> list[PbActivityProjection]:
    """全历史（start/end 可为 None）或指定半开区间的跑步活动摘要。

    超过扫描上限时明确拒绝，不静默截断，避免个人最佳在不知情的情况下漏算。
    """
    if start is not None and end is not None and end <= start:
        raise ValueError("统计结束时间必须晚于开始时间")
    if not activity_types:
        raise ValueError("至少需要一个运动类型")

    stmt = _apply_activity_filters(
        select(
            Activity.id,
            Activity.started_at,
            Activity.duration_s,
            Activity.distance_m,
            Activity.activity_type,
        ),
        user_id=user_id,
        start=start,
        end=end,
        activity_types=activity_types,
        include_simulated=include_simulated,
    ).order_by(Activity.started_at, Activity.id).limit(MAX_ACTIVITY_SCAN + 1)

    rows = db.execute(stmt).all()
    if len(rows) > MAX_ACTIVITY_SCAN:
        raise ValueError(f"个人最佳扫描范围超过安全上限 {MAX_ACTIVITY_SCAN}")
    return [
        PbActivityProjection(
            id=row.id,
            started_at=row.started_at,
            duration_s=int(row.duration_s),
            distance_m=Decimal(str(row.distance_m)),
            activity_type=row.activity_type,
        )
        for row in rows
    ]


def list_pb_laps(
    user_id: int, db: Session, activity_ids: list[int]
) -> dict[int, list[PbLapProjection]]:
    """按活动批量读取本人类分段，返回 activity_id → 按 lap_index 升序的分段列表。

    分段表没有 user_id；除调用方先筛本人活动外，查询再按 Activity.user_id 约束一次。
    分块查询避免超长 IN 列表。
    """
    result: dict[int, list[PbLapProjection]] = {}
    if not activity_ids:
        return result
    total = 0
    for offset in range(0, len(activity_ids), _LAP_QUERY_CHUNK):
        chunk = activity_ids[offset : offset + _LAP_QUERY_CHUNK]
        stmt = (
            select(
                ActivityLap.activity_id,
                ActivityLap.lap_index,
                ActivityLap.distance_m,
                ActivityLap.duration_s,
            )
            .join(Activity, Activity.id == ActivityLap.activity_id)
            .where(Activity.user_id == user_id, ActivityLap.activity_id.in_(chunk))
            .order_by(ActivityLap.activity_id, ActivityLap.lap_index)
        )
        for row in db.execute(stmt).all():
            total += 1
            if total > MAX_LAP_SCAN:
                raise ValueError(f"个人最佳分段读取超过安全上限 {MAX_LAP_SCAN}")
            result.setdefault(row.activity_id, []).append(
                PbLapProjection(
                    activity_id=row.activity_id,
                    lap_index=int(row.lap_index),
                    distance_m=Decimal(str(row.distance_m)),
                    duration_s=int(row.duration_s),
                )
            )
    return result


@dataclass(frozen=True, slots=True)
class HrStreamPoint:
    t_offset_s: int
    value: float


def earliest_activity_started_at(
    user_id: int,
    db: Session,
    *,
    include_simulated: bool,
    activity_types: tuple[str, ...] | None = None,
) -> datetime | None:
    """用户最早的非软删活动时间，用于判断负荷历史是否完整。

    返回 UTC naive；没有任何活动时返回 None。模拟数据默认不计入真实历史。
    """
    stmt = select(func.min(Activity.started_at)).where(
        Activity.user_id == user_id, Activity.deleted_at.is_(None)
    )
    if not include_simulated:
        stmt = stmt.where(Activity.is_simulated == 0)
    if activity_types is not None:
        if not activity_types:
            raise ValueError("至少需要一个运动类型")
        stmt = stmt.where(Activity.activity_type.in_(activity_types))
    value = db.execute(stmt).scalar_one_or_none()
    return value


def list_hr_streams(
    user_id: int, db: Session, activity_ids: list[int]
) -> dict[int, list[HrStreamPoint]]:
    """批量读取本人活动的心率采样（只读 t_offset_s / value），按 sample_index 升序。

    除调用方的活动过滤外，查询本身再按 Activity.user_id 约束一次，避免跨用户读取。
    超过扫描上限时明确报错，不做静默截断。
    """
    result: dict[int, list[HrStreamPoint]] = {}
    if not activity_ids:
        return result
    total = 0
    for offset in range(0, len(activity_ids), _LAP_QUERY_CHUNK):
        chunk = activity_ids[offset : offset + _LAP_QUERY_CHUNK]
        stmt = (
            select(ActivityStream.activity_id, ActivityStream.t_offset_s, ActivityStream.value)
            .join(Activity, Activity.id == ActivityStream.activity_id)
            .where(
                Activity.user_id == user_id,
                ActivityStream.activity_id.in_(chunk),
                ActivityStream.stream_type == "hr",
                ActivityStream.t_offset_s.is_not(None),
                ActivityStream.value.is_not(None),
            )
            .order_by(ActivityStream.activity_id, ActivityStream.sample_index)
        )
        for row in db.execute(stmt).all():
            total += 1
            if total > MAX_HR_STREAM_SCAN:
                raise ValueError(f"心率采样读取超过安全上限 {MAX_HR_STREAM_SCAN}")
            result.setdefault(row.activity_id, []).append(
                HrStreamPoint(t_offset_s=int(row.t_offset_s), value=float(row.value))
            )
    return result


__all__ = [
    "ActivityProjection",
    "HrStreamPoint",
    "MAX_ACTIVITY_SCAN",
    "MAX_HR_STREAM_SCAN",
    "MAX_LAP_SCAN",
    "PbActivityProjection",
    "PbLapProjection",
    "earliest_activity_started_at",
    "list_activity_projections",
    "list_hr_streams",
    "list_pb_activities",
    "list_pb_laps",
]
