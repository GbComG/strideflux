"""每日健康投影只读查询（HRV / 睡眠 / 恢复相关）。"""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.metric import DailyHealth


def list_daily_health(
    user_id: int, db: Session, *, start_date: date, end_date: date
) -> list[DailyHealth]:
    """按本地日期升序返回本人每日健康投影；多来源并列，不合并。"""
    return list(
        db.scalars(
            select(DailyHealth)
            .where(
                DailyHealth.user_id == user_id,
                DailyHealth.local_date >= start_date,
                DailyHealth.local_date <= end_date,
            )
            .order_by(DailyHealth.local_date, DailyHealth.source_type)
        )
    )


__all__ = ["list_daily_health"]
