"""LoadService（T10）：只读查询 Garmin 厂商原生训练负荷，不自算、不补 0。

数据源：现有 ``vendor_metrics`` 长表。只支持 ``garmin_mcp``；同一用户出现
多个 Garmin 数据源时 fail-closed，避免跨源误合并。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from sqlalchemy.orm import Session

from app.repository import vendor_metrics as repo
from app.services.training_metrics import (
    ALL_CODES,
    CODE_ACUTE,
    CODE_ACWR_PERCENT,
    CODE_ACWR_STATUS,
    CODE_CHRONIC,
    CODE_OPTIMAL_MAX,
    CODE_OPTIMAL_MIN,
    CODE_RATIO,
    SOURCE_TYPE,
)

MAX_RANGE_DAYS = 90
Status = Literal["ok", "insufficient_data", "empty"]


class LoadQueryError(RuntimeError):
    pass


class LoadSourceAmbiguity(LoadQueryError):
    pass


@dataclass(frozen=True, slots=True)
class LoadDay:
    date: date
    source_type: str
    data_source_id: int | None
    acute_load: float | None
    chronic_load: float | None
    load_ratio: float | None
    acwr_status: str | None
    acwr_percent: float | None
    optimal_chronic_load_min: float | None
    optimal_chronic_load_max: float | None
    units: dict[str, str | None]
    missing_fields: tuple[str, ...]
    fetched_at: datetime | None


@dataclass(frozen=True, slots=True)
class LoadQueryResult:
    status: Status
    start_date: date
    end_date: date
    source_type: str
    data_source_id: int | None
    days: tuple[LoadDay, ...]
    missing_reason: str | None


def _check_range(start_date: date, end_date: date) -> None:
    if start_date > end_date:
        raise LoadQueryError("start_date 不能晚于 end_date")
    if (end_date - start_date).days + 1 > MAX_RANGE_DAYS:
        raise LoadQueryError(f"日期范围超过 {MAX_RANGE_DAYS} 天")


def _single_source(user_id: int, db: Session, data_source_id: int | None) -> None:
    count = repo.count_garmin_sources(user_id, db)
    if count > 1:
        raise LoadSourceAmbiguity(
            f"用户 {user_id} 存在 {count} 个 Garmin 数据源；T10 仅允许单源"
        )


def _num(value: object) -> float | None:
    if value is None:
        return None
    return float(value)


def _text(value: object) -> str | None:
    if value is None:
        return None
    return str(value)


def _day(rows: list) -> LoadDay:
    by_code = {row.metric_code: row for row in rows}
    required = (CODE_ACUTE, CODE_CHRONIC, CODE_RATIO)
    missing = [code for code in required if code not in by_code or
               (by_code[code].value_num is None and by_code[code].value_text is None)]
    for code in (CODE_ACWR_PERCENT, CODE_OPTIMAL_MIN, CODE_OPTIMAL_MAX, CODE_ACWR_STATUS):
        if code in by_code and by_code[code].value_num is None and by_code[code].value_text is None:
            missing.append(code)
    per_day = rows[0].local_date
    if per_day is None:
        raise LoadQueryError("load 行缺少 local_date")
    updated = max((row.fetched_at for row in rows if row.fetched_at is not None), default=None)
    units = {
        "acute_load": by_code.get(CODE_ACUTE).unit if CODE_ACUTE in by_code else None,
        "chronic_load": by_code.get(CODE_CHRONIC).unit if CODE_CHRONIC in by_code else None,
        "load_ratio": by_code.get(CODE_RATIO).unit if CODE_RATIO in by_code else None,
        "acwr_percent": by_code.get(CODE_ACWR_PERCENT).unit if CODE_ACWR_PERCENT in by_code else None,
    }
    return LoadDay(
        date=per_day,
        source_type=rows[0].source_type,
        data_source_id=rows[0].data_source_id,
        acute_load=_num(by_code[CODE_ACUTE].value_num) if CODE_ACUTE in by_code else None,
        chronic_load=_num(by_code[CODE_CHRONIC].value_num) if CODE_CHRONIC in by_code else None,
        load_ratio=_num(by_code[CODE_RATIO].value_num) if CODE_RATIO in by_code else None,
        acwr_status=_text(by_code.get(CODE_ACWR_STATUS).value_text) if CODE_ACWR_STATUS in by_code else None,
        acwr_percent=_num(by_code.get(CODE_ACWR_PERCENT).value_num) if CODE_ACWR_PERCENT in by_code else None,
        optimal_chronic_load_min=(
            _num(by_code.get(CODE_OPTIMAL_MIN).value_num) if CODE_OPTIMAL_MIN in by_code else None
        ),
        optimal_chronic_load_max=(
            _num(by_code.get(CODE_OPTIMAL_MAX).value_num) if CODE_OPTIMAL_MAX in by_code else None
        ),
        units=units,
        missing_fields=tuple(missing),
        fetched_at=updated,
    )


def get_load(
    user_id: int,
    db: Session,
    *,
    start_date: date,
    end_date: date,
    data_source_id: int | None = None,
) -> LoadQueryResult:
    """按日期范围返回厂商原始负荷；无数据返回 empty，不生成 0。"""
    _check_range(start_date, end_date)
    _single_source(user_id, db, data_source_id)
    rows = repo.list_vendor_metrics(
        user_id, db, source_type=SOURCE_TYPE, metric_codes=ALL_CODES,
        start_date=start_date, end_date=end_date, data_source_id=data_source_id,
    )
    source_ids = {row.data_source_id for row in rows}
    if len(source_ids) > 1:
        raise LoadSourceAmbiguity(
            "查询命中多个 Garmin 来源（含旧记录无实例标记）；拒绝跨源合并"
        )
    if not rows:
        return LoadQueryResult(
            status="empty", start_date=start_date, end_date=end_date,
            source_type=SOURCE_TYPE, data_source_id=data_source_id, days=(),
            missing_reason="no_vendor_metrics",
        )
    grouped: dict[date, list] = {}
    for row in rows:
        if row.local_date is not None:
            grouped.setdefault(row.local_date, []).append(row)
    days = tuple(_day(grouped[key]) for key in sorted(grouped))
    incomplete = tuple(day.date for day in days if day.missing_fields)
    return LoadQueryResult(
        status="insufficient_data" if incomplete else "ok",
        start_date=start_date, end_date=end_date, source_type=SOURCE_TYPE,
        data_source_id=data_source_id, days=days,
        missing_reason="partial_metrics" if incomplete else None,
    )


class LoadService:
    """面向 API/前端的最小只读服务门面；不包含补算与展示口径。"""

    @staticmethod
    def get(user_id: int, db: Session, *, start_date: date, end_date: date,
            data_source_id: int | None = None) -> LoadQueryResult:
        return get_load(user_id, db, start_date=start_date, end_date=end_date,
                        data_source_id=data_source_id)


__all__ = [
    "LoadDay",
    "LoadQueryError",
    "LoadQueryResult",
    "LoadService",
    "LoadSourceAmbiguity",
    "MAX_RANGE_DAYS",
    "get_load",
]
