"""StatusService（T10）：只读 Garmin 原生训练状态，保留原始码/名称与缺失。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from sqlalchemy.orm import Session

from app.repository import vendor_metrics as repo
from app.services.training_metrics import (
    CODE_STATUS_CODE,
    CODE_STATUS_NAME,
    SOURCE_TYPE,
)

Status = Literal["ok", "insufficient_data", "empty"]


class StatusQueryError(RuntimeError):
    pass


class StatusSourceAmbiguity(StatusQueryError):
    pass


@dataclass(frozen=True, slots=True)
class TrainingStatusView:
    date: date
    source_type: str
    data_source_id: int | None
    raw_status_code: int | str | None
    raw_status_name: str | None
    feedback: str | None
    missing_fields: tuple[str, ...]
    fetched_at: datetime | None


@dataclass(frozen=True, slots=True)
class StatusQueryResult:
    status: Status
    date: date
    source_type: str
    data_source_id: int | None
    value: TrainingStatusView | None
    missing_reason: str | None


def _single_source(user_id: int, db: Session) -> None:
    count = repo.count_garmin_sources(user_id, db)
    if count > 1:
        raise StatusSourceAmbiguity(
            f"用户 {user_id} 存在 {count} 个 Garmin 数据源；T10 仅允许单源"
        )


def get_status(
    user_id: int,
    db: Session,
    *,
    local_date: date,
    data_source_id: int | None = None,
) -> StatusQueryResult:
    _single_source(user_id, db)
    rows = repo.list_vendor_metrics(
        user_id, db, source_type=SOURCE_TYPE, metric_codes=(CODE_STATUS_CODE, CODE_STATUS_NAME),
        start_date=local_date, end_date=local_date, data_source_id=data_source_id,
    )
    source_ids = {row.data_source_id for row in rows}
    if len(source_ids) > 1:
        raise StatusSourceAmbiguity(
            f"查询命中多个 Garmin 数据源：{sorted(source_ids)}；拒绝跨源合并"
        )
    if not rows:
        return StatusQueryResult(
            status="empty", date=local_date, source_type=SOURCE_TYPE,
            data_source_id=data_source_id, value=None, missing_reason="no_vendor_metrics",
        )
    by_code = {row.metric_code: row for row in rows}
    code_row = by_code.get(CODE_STATUS_CODE)
    name_row = by_code.get(CODE_STATUS_NAME)
    raw_code: int | str | None = None
    if code_row is not None:
        if code_row.value_num is not None:
            raw_code = int(code_row.value_num) if float(code_row.value_num).is_integer() else float(code_row.value_num)
        elif code_row.value_text is not None:
            raw_code = code_row.value_text
    raw_name = name_row.value_text if name_row is not None else None
    missing: list[str] = []
    if raw_code is None:
        missing.append("raw_status_code")
    if raw_name is None:
        missing.append("raw_status_name")
    updated = max((row.fetched_at for row in rows if row.fetched_at is not None), default=None)
    view = TrainingStatusView(
        date=local_date,
        source_type=rows[0].source_type,
        data_source_id=rows[0].data_source_id,
        raw_status_code=raw_code,
        raw_status_name=raw_name,
        feedback=raw_name,
        missing_fields=tuple(missing),
        fetched_at=updated,
    )
    return StatusQueryResult(
        status="insufficient_data" if missing else "ok",
        date=local_date, source_type=SOURCE_TYPE, data_source_id=data_source_id,
        value=view, missing_reason="partial_metrics" if missing else None,
    )


class StatusService:
    """面向 API/前端的最小只读服务门面；保留原始码/名称与缺失。"""

    @staticmethod
    def get(user_id: int, db: Session, *, local_date: date,
            data_source_id: int | None = None) -> StatusQueryResult:
        return get_status(user_id, db, local_date=local_date, data_source_id=data_source_id)


__all__ = [
    "StatusQueryError",
    "StatusQueryResult",
    "StatusService",
    "StatusSourceAmbiguity",
    "TrainingStatusView",
    "get_status",
]
