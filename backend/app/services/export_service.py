"""训练数据导出（GET /data/export）。

设计目标：导出的 CSV 能被本项目的导入链路原样读回（往返一致），
因此表头刻意使用导入别名表认识的写法，距离列带 `(m)` 单位后缀，
时间列带明确时区偏移，时长写成 HH:MM:SS。
"""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ValidationAppError
from app.models.activity import Activity
from app.repository import users as users_repo

EXPORT_MAX_ROWS = 20000
DEFAULT_TIMEZONE = "Asia/Shanghai"

_HEADERS = ["开始时间", "运动类型", "距离(m)", "时长", "平均心率", "最大心率", "标题", "备注"]


def _local_text(started_at: datetime, tz_offset_min: int, tz_name: str) -> str:
    """UTC naive → 带偏移的本地时间文本（导入链路可直接解析）。

    活动自带的 `tz_offset_min` 优先；为 0（未记录偏移的记录）时用用户时区，
    避免把 UTC 时间原样导出、让用户在 Excel 里看到 8 小时偏差。
    """
    target = (
        timezone(timedelta(minutes=tz_offset_min))
        if tz_offset_min
        else ZoneInfo(tz_name)
    )
    local = started_at.replace(tzinfo=UTC).astimezone(target)
    return local.strftime("%Y-%m-%d %H:%M:%S%z")


def _hms(seconds: int) -> str:
    hours, rem = divmod(max(int(seconds), 0), 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _parse_bound(value: datetime | None, field: str) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise ValidationAppError(f"{field} 必须带时区（例如 2026-11-01T00:00:00+08:00）")
    return value.astimezone(UTC).replace(tzinfo=None)


def export_activities(
    user_id: int,
    db: Session,
    *,
    format: Literal["csv", "json"] = "csv",  # noqa: A002 - 与契约字段名一致
    start: datetime | None = None,
    end: datetime | None = None,
    include_simulated: bool = False,
) -> tuple[bytes, str, str]:
    """返回 (文件字节, media_type, 建议文件名)。"""
    if format not in ("csv", "json"):
        raise ValidationAppError(f"不支持的导出格式：{format}（可用 csv / json）")
    if start is not None and end is None:
        raise ValidationAppError("提供 start 时必须同时提供 end")
    if end is not None and start is None:
        raise ValidationAppError("提供 end 时必须同时提供 start")
    start_naive = _parse_bound(start, "start")
    end_naive = _parse_bound(end, "end")
    if start_naive and end_naive and end_naive <= start_naive:
        raise ValidationAppError("end 必须晚于 start")

    stmt = (
        select(Activity)
        .where(Activity.user_id == user_id, Activity.deleted_at.is_(None))
        .order_by(Activity.started_at, Activity.id)
        .limit(EXPORT_MAX_ROWS + 1)
    )
    if start_naive is not None:
        stmt = stmt.where(Activity.started_at >= start_naive)
    if end_naive is not None:
        stmt = stmt.where(Activity.started_at < end_naive)
    if not include_simulated:
        stmt = stmt.where(Activity.is_simulated == 0)

    rows = list(db.scalars(stmt))
    if len(rows) > EXPORT_MAX_ROWS:
        raise ValidationAppError(
            f"导出记录超过 {EXPORT_MAX_ROWS} 条，请缩小时间范围后再导出",
            detail={"max_rows": EXPORT_MAX_ROWS},
        )

    stamp = datetime.now().strftime("%Y%m%d")
    profile = users_repo.get_profile(user_id, db)
    tz_name = (profile.timezone if profile is not None else "") or DEFAULT_TIMEZONE
    if format == "json":
        payload = [
            {
                "id": row.id,
                "activity_type": row.activity_type,
                "started_at": row.started_at.replace(tzinfo=UTC).isoformat(),
                "tz_offset_min": row.tz_offset_min,
                "duration_s": int(row.duration_s),
                "moving_duration_s": row.moving_duration_s,
                "distance_m": float(row.distance_m),
                "avg_pace_s_per_km": float(row.avg_pace_s_per_km) if row.avg_pace_s_per_km else None,
                "avg_hr": row.avg_hr,
                "max_hr": row.max_hr,
                "elevation_gain_m": float(row.elevation_gain_m) if row.elevation_gain_m else None,
                "title": row.title,
                "note": row.note,
                **({"is_simulated": bool(row.is_simulated)} if include_simulated else {}),
            }
            for row in rows
        ]
        return (
            json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"),
            "application/json; charset=utf-8",
            f"runnerdata-activities-{stamp}.json",
        )

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([*_HEADERS, "is_simulated"] if include_simulated else _HEADERS)
    for row in rows:
        fields = [
            _local_text(row.started_at, row.tz_offset_min or 0, tz_name),
            row.activity_type,
            f"{float(row.distance_m):.2f}",
            _hms(int(row.duration_s)),
            "" if row.avg_hr is None else row.avg_hr,
            "" if row.max_hr is None else row.max_hr,
            row.title or "",
            row.note or "",
        ]
        if include_simulated:
            fields.append("true" if row.is_simulated else "false")
        writer.writerow(fields)
    # 带 BOM：Windows 上 Excel 直接双击不乱码；utf-8-sig 也能被导入链路识别。
    return (
        ("\ufeff" + buffer.getvalue()).encode("utf-8"),
        "text/csv; charset=utf-8",
        f"runnerdata-activities-{stamp}.csv",
    )


__all__ = ["export_activities", "EXPORT_MAX_ROWS"]
