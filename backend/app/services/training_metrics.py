"""把 Garmin 训练状态/负荷快照写进现有 ``vendor_metrics``（T10-A2）。

本模块只做纯转换与受控持久化：
- 输入是已解析的 ``TrainingStatusSnapshot`` / ``TrainingLoadTrend``，不发起 MCP；
- 不 commit 外层事务；不自动同步；不写 computed_metrics / daily_health；
- 每个用户最多一个 Garmin 数据源；多于一个显式拒绝，避免幂等键冲突后误合并；
- 缺失字段跳过，绝不写 0；厂商没有提供单位时 ``unit=None``。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.garmin import TrainingLoadPoint, TrainingLoadTrend, TrainingStatusSnapshot
from app.models.source import DataSource
from app.repository import vendor_metrics as repo
from app.repository.vendor_metrics import VendorMetricInput, VendorUpsertResult

SOURCE_TYPE = "garmin_mcp"
ALGORITHM_LOAD = "Garmin Training Load"
ALGORITHM_STATUS = "Garmin Training Status"

CODE_ACUTE = "garmin.training_load.acute"
CODE_CHRONIC = "garmin.training_load.chronic"
CODE_RATIO = "garmin.training_load.ratio"
CODE_ACWR_STATUS = "garmin.training_load.acwr_status"
CODE_ACWR_PERCENT = "garmin.training_load.acwr_percent"
CODE_OPTIMAL_MIN = "garmin.training_load.optimal_min"
CODE_OPTIMAL_MAX = "garmin.training_load.optimal_max"
CODE_STATUS_CODE = "garmin.training_status.code"
CODE_STATUS_NAME = "garmin.training_status.name"

LOAD_CODES = (
    CODE_ACUTE,
    CODE_CHRONIC,
    CODE_RATIO,
    CODE_ACWR_STATUS,
    CODE_ACWR_PERCENT,
    CODE_OPTIMAL_MIN,
    CODE_OPTIMAL_MAX,
    CODE_STATUS_CODE,
    CODE_STATUS_NAME,
)
STATUS_CODES = (
    CODE_ACUTE,
    CODE_CHRONIC,
    CODE_RATIO,
    CODE_ACWR_STATUS,
    CODE_ACWR_PERCENT,
    CODE_OPTIMAL_MIN,
    CODE_OPTIMAL_MAX,
    CODE_STATUS_CODE,
    CODE_STATUS_NAME,
)
ALL_CODES = tuple(dict.fromkeys((*LOAD_CODES, *STATUS_CODES)))


class PersistError(RuntimeError):
    pass


class DataSourceAmbiguity(PersistError):
    """同一用户存在多个 Garmin 数据源；T10 不解决多源合并。"""


@dataclass(frozen=True, slots=True)
class PersistOutcome:
    rows: int
    created: int
    updated: int
    duplicate: int
    rejected: int
    outcomes: tuple[VendorUpsertResult, ...]


def _utc_naive(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(microsecond=0)
    return value.astimezone(UTC).replace(tzinfo=None, microsecond=0)


def _snapshot_hash(snapshot: dict | None) -> str:
    canonical = json.dumps(snapshot or {}, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def resolve_garmin_data_source_id(
    user_id: int, db: Session, requested_id: int | None = None
) -> int | None:
    """单源门禁：返回唯一 Garmin 数据源 id；0 个返回 None；>=2 抛错。"""
    count = repo.count_garmin_sources(user_id, db)
    if count > 1:
        raise DataSourceAmbiguity(
            f"用户 {user_id} 存在 {count} 个 Garmin 数据源；T10 仅允许单源，拒绝静默合并"
        )
    sources = list(
        db.scalars(
            select(DataSource).where(
                DataSource.user_id == user_id,
                DataSource.source_type == SOURCE_TYPE,
            )
        )
    )
    if requested_id is not None:
        target = next((row for row in sources if row.id == requested_id), None)
        if target is None:
            raise DataSourceAmbiguity(
                f"data_source_id={requested_id} 不属于用户 {user_id} 的 Garmin 数据源"
            )
        return target.id
    return sources[0].id if sources else None


def _metric(
    *,
    user_id: int,
    local_date: date,
    metric_code: str,
    source_metric_name: str,
    algorithm_name: str,
    data_source_id: int | None,
    raw_ref: dict,
    value_num: float | None = None,
    value_text: str | None = None,
    unit: str | None = None,
) -> VendorMetricInput:
    return VendorMetricInput(
        source_type=SOURCE_TYPE,
        metric_code=metric_code,
        granularity="daily",
        local_date=local_date,
        source_metric_name=source_metric_name,
        value_num=value_num,
        value_text=value_text,
        unit=unit,
        algorithm_name=algorithm_name,
        data_source_id=data_source_id,
        raw_ref=raw_ref,
    )


def _append_value(rows: list[VendorMetricInput], **kwargs) -> None:
    """只追加真实存在值；None 不落库，避免把缺失当作 0。"""
    if kwargs.get("value_num") is None and kwargs.get("value_text") is None:
        return
    rows.append(_metric(**kwargs))


def _status_rows(
    user_id: int,
    *,
    snapshot_date: date,
    data: dict,
    data_source_id: int | None,
    fetched_at: datetime,
) -> list[VendorMetricInput]:
    ref = {
        "tool": "get_training_status",
        "date": snapshot_date.isoformat(),
        "snapshot_sha256": _snapshot_hash(data),
    }
    common = {
        "user_id": user_id,
        "local_date": snapshot_date,
        "algorithm_name": ALGORITHM_STATUS,
        "data_source_id": data_source_id,
        "raw_ref": ref,
    }
    rows: list[VendorMetricInput] = []
    code = data.get("training_status")
    if isinstance(code, bool):
        code = None
    if isinstance(code, int):
        _append_value(rows, **common, metric_code=CODE_STATUS_CODE,
                      source_metric_name="training_status", value_num=float(code))
    elif isinstance(code, str) and code:
        _append_value(rows, **common, metric_code=CODE_STATUS_CODE,
                      source_metric_name="training_status", value_text=code)
    name = data.get("training_status_feedback")
    if isinstance(name, str) and name:
        _append_value(rows, **common, metric_code=CODE_STATUS_NAME,
                      source_metric_name="training_status_feedback", value_text=name)

    for key, code_, unit in (
        ("acute_load", CODE_ACUTE, None),
        ("chronic_load", CODE_CHRONIC, None),
        ("load_ratio", CODE_RATIO, None),
        ("acwr_percent", CODE_ACWR_PERCENT, "pct"),
        ("optimal_chronic_load_min", CODE_OPTIMAL_MIN, None),
        ("optimal_chronic_load_max", CODE_OPTIMAL_MAX, None),
    ):
        value = data.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            _append_value(rows, **common, metric_code=code_, source_metric_name=key,
                          value_num=float(value), unit=unit)
    acwr_status = data.get("acwr_status")
    if isinstance(acwr_status, str) and acwr_status:
        _append_value(rows, **common, metric_code=CODE_ACWR_STATUS,
                      source_metric_name="acwr_status", value_text=acwr_status)
    return rows


def _trend_rows(
    user_id: int,
    *,
    point: TrainingLoadPoint,
    data_source_id: int | None,
) -> list[VendorMetricInput]:
    point_date = date.fromisoformat(point.date)
    ref = {
        "tool": "get_training_load_trend",
        "date": point.date,
        "snapshot_sha256": _snapshot_hash(point.data),
    }
    common = {
        "user_id": user_id,
        "local_date": point_date,
        "algorithm_name": ALGORITHM_LOAD,
        "data_source_id": data_source_id,
        "raw_ref": ref,
    }
    rows: list[VendorMetricInput] = []
    for key, code_, unit in (
        ("atl", CODE_ACUTE, None),
        ("ctl", CODE_CHRONIC, None),
        ("acwr", CODE_RATIO, None),
        ("acwr_percent", CODE_ACWR_PERCENT, "pct"),
        ("optimal_chronic_load_min", CODE_OPTIMAL_MIN, None),
        ("optimal_chronic_load_max", CODE_OPTIMAL_MAX, None),
    ):
        value = point.data.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            _append_value(rows, **common, metric_code=code_, source_metric_name=key,
                          value_num=float(value), unit=unit)
    acwr_status = point.data.get("acwr_status")
    if isinstance(acwr_status, str) and acwr_status:
        _append_value(rows, **common, metric_code=CODE_ACWR_STATUS,
                      source_metric_name="acwr_status", value_text=acwr_status)
    code = point.raw_status_code
    if isinstance(code, int) and not isinstance(code, bool):
        _append_value(rows, **common, metric_code=CODE_STATUS_CODE,
                      source_metric_name="training_status_code", value_num=float(code))
    elif isinstance(code, str) and code:
        _append_value(rows, **common, metric_code=CODE_STATUS_CODE,
                      source_metric_name="training_status_code", value_text=code)
    if point.raw_status_name:
        _append_value(rows, **common, metric_code=CODE_STATUS_NAME,
                      source_metric_name="training_status", value_text=point.raw_status_name)
    return rows


def _persist_rows(user_id: int, db: Session, rows: list[VendorMetricInput],
                  fetched_at: datetime) -> PersistOutcome:
    fetched_at = _utc_naive(fetched_at)
    results = repo.upsert_vendor_metrics(user_id, db, rows, fetched_at=fetched_at)
    counts = {
        "created": sum(1 for result in results if result.kind == "created"),
        "updated": sum(1 for result in results if result.kind == "updated"),
        "duplicate": sum(1 for result in results if result.kind == "duplicate"),
        "rejected": sum(1 for result in results if result.kind == "rejected"),
    }
    return PersistOutcome(
        rows=len(rows), created=counts["created"], updated=counts["updated"],
        duplicate=counts["duplicate"], rejected=counts["rejected"],
        outcomes=tuple(results),
    )


def persist_training_status(
    user_id: int,
    db: Session,
    snapshot: TrainingStatusSnapshot,
    *,
    data_source_id: int | None = None,
    fetched_at: datetime | None = None,
) -> PersistOutcome:
    source_id = resolve_garmin_data_source_id(user_id, db, data_source_id)
    try:
        snapshot_date = date.fromisoformat(snapshot.date)
    except ValueError as exc:
        raise PersistError(f"训练状态日期非法：{snapshot.date!r}") from exc
    rows = _status_rows(
        user_id, snapshot_date=snapshot_date, data=snapshot.data,
        data_source_id=source_id, fetched_at=fetched_at or datetime.now(UTC),
    )
    return _persist_rows(user_id, db, rows, fetched_at or datetime.now(UTC))


def persist_training_load_trend(
    user_id: int,
    db: Session,
    trend: TrainingLoadTrend,
    *,
    data_source_id: int | None = None,
    fetched_at: datetime | None = None,
) -> PersistOutcome:
    source_id = resolve_garmin_data_source_id(user_id, db, data_source_id)
    rows: list[VendorMetricInput] = []
    for point in trend.points:
        rows.extend(_trend_rows(user_id, point=point, data_source_id=source_id))
    return _persist_rows(user_id, db, rows, fetched_at or datetime.now(UTC))


__all__ = [
    "ALL_CODES",
    "ALGORITHM_LOAD",
    "ALGORITHM_STATUS",
    "CODE_ACUTE",
    "CODE_ACWR_PERCENT",
    "CODE_ACWR_STATUS",
    "CODE_CHRONIC",
    "CODE_OPTIMAL_MAX",
    "CODE_OPTIMAL_MIN",
    "CODE_RATIO",
    "CODE_STATUS_CODE",
    "CODE_STATUS_NAME",
    "DataSourceAmbiguity",
    "LOAD_CODES",
    "PersistError",
    "PersistOutcome",
    "SOURCE_TYPE",
    "STATUS_CODES",
    "persist_training_load_trend",
    "persist_training_status",
    "resolve_garmin_data_source_id",
]
