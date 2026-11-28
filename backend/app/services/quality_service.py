"""数据质量报告（P2-T10）：只统计"能不能用来算"，不做清洗、不改数据。

口径（刻意保守，只输出可以直接由字段事实推导的计数）：
- `missing_avg_hr`：没有平均心率，无法进入心率区间/强度分析；
- `missing_max_hr`：有均心率却缺最大心率；
- `invalid_hr`：平均心率落在 40–230 bpm 之外（明显脏数据）；
- `zero_distance`：距离 ≤ 0，无法参与配速与跑量；
- `by_type`：各运动类型的记录数，便于判断数据是否单一。
重复记录不在此处猜测：导入链路的幂等去重已经负责这件事。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.models.activity import Activity
from app.schemas.quality import QualityReportOut, QualityTypeCount

_HR_MIN = 40
_HR_MAX = 230


def _utc(value: datetime | None) -> datetime | None:
    """库里存的是 naive UTC；对外统一带 +00:00，避免前端把 naive 当本地时间。"""
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def quality_report(
    user_id: int, db: Session, *, include_simulated: bool = False
) -> QualityReportOut:
    filters = [Activity.user_id == user_id]
    if not include_simulated:
        filters.append(Activity.is_simulated == 0)

    invalid_hr = (Activity.avg_hr < _HR_MIN) | (Activity.avg_hr > _HR_MAX)

    totals = db.execute(
        select(
            func.count(Activity.id),
            func.coalesce(func.sum(case((Activity.avg_hr.is_(None), 1), else_=0)), 0),
            func.coalesce(
                func.sum(
                    case(
                        (
                            Activity.max_hr.is_(None) & Activity.avg_hr.is_not(None),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(func.sum(case((invalid_hr, 1), else_=0)), 0),
            func.coalesce(func.sum(case((Activity.distance_m <= 0, 1), else_=0)), 0),
            func.min(Activity.started_at),
            func.max(Activity.started_at),
        ).where(*filters)
    ).one()

    by_type_rows = db.execute(
        select(Activity.activity_type, func.count(Activity.id))
        .where(*filters)
        .group_by(Activity.activity_type)
        .order_by(func.count(Activity.id).desc())
    ).all()

    total = int(totals[0] or 0)
    return QualityReportOut(
        total=total,
        missing_avg_hr=int(totals[1] or 0),
        missing_max_hr=int(totals[2] or 0),
        invalid_hr=int(totals[3] or 0),
        zero_distance=int(totals[4] or 0),
        first_started_at=_utc(totals[5]),
        last_started_at=_utc(totals[6]),
        by_type=[
            QualityTypeCount(activity_type=str(row[0]), count=int(row[1])) for row in by_type_rows
        ],
    )


__all__ = ["quality_report"]
