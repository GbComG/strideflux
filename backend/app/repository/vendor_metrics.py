"""vendor_metrics 仓储与 T05b v2 幂等键（T10-A2）。

边界：
- 只使用现有 ``vendor_metrics`` 表；不新增 ORM 字段、不迁移、不改 schema；
- 幂等键严格按 ``evidence/phase1/T05B_IDEM_KEY_CONTRACT_V2.md`` §2/§4；
- 身份字段不含 ``data_source_id``，因此同一用户出现多个 Garmin 数据源会共用键；
  本轮以 Service 层单源门禁显式拒绝，不静默合并；
- 缺失指标不写入 0；调用方只把真实存在的字段转成行。
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.metric import VendorMetric
from app.models.source import DataSource

UpsertKind = Literal["created", "updated", "duplicate", "rejected"]
MAX_METRIC_CODE = 48
MAX_SOURCE_TYPE = 16
MAX_GRANULARITY = 16


class VendorMetricError(RuntimeError):
    """vendor_metrics 写入或键生成的受控错误。"""


class IdemKeyTypeError(VendorMetricError):
    pass


class IdemKeyValueError(VendorMetricError):
    pass


class DataSourceConflict(VendorMetricError):
    pass


@dataclass(frozen=True, slots=True)
class VendorMetricInput:
    """一条待写入的厂商指标；value_num/value_text 至少一个来自真实字段。"""

    source_type: str
    metric_code: str
    granularity: str
    local_date: date | None
    value_num: float | None = None
    value_text: str | None = None
    source_metric_name: str | None = None
    unit: str | None = None
    algorithm_name: str | None = None
    algorithm_version: str | None = None
    measured_at: datetime | None = None
    period_start: datetime | None = None
    period_end: datetime | None = None
    data_source_id: int | None = None
    raw_ref: dict | None = None


@dataclass(frozen=True, slots=True)
class VendorUpsertResult:
    kind: UpsertKind
    metric_code: str
    local_date: date | None
    idem_key: str
    row_id: int | None = None
    reason: str | None = None


def _nfc(value: str) -> str:
    return unicodedata.normalize("NFC", value)


def _check_text(name: str, value: str, limit: int) -> str:
    if not isinstance(value, str):
        raise IdemKeyTypeError(f"{name} 必须是 str，实际 {type(value).__name__}")
    if len(value) > limit:
        raise IdemKeyValueError(f"{name} 超过 {limit} 字符：{len(value)}")
    return _nfc(value)


def _dt(value: datetime | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise IdemKeyTypeError("datetime 字段必须是 datetime 或 None")
    if value.microsecond:
        raise IdemKeyValueError("datetime 不允许亚秒")
    if value.tzinfo is not None:
        value = value.astimezone(UTC).replace(tzinfo=None)
    return value.replace(microsecond=0).isoformat(timespec="seconds")


def _d(value: date | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime) or not isinstance(value, date):
        raise IdemKeyTypeError("date 字段必须是 date（非 datetime）或 None")
    return value.isoformat()


def _int(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise IdemKeyTypeError("user_id 必须是 int（bool 不算）")
    return value


def build_vendor_idem_key(
    user_id: int,
    *,
    source_type: str,
    metric_code: str,
    granularity: str,
    measured_at: datetime | None = None,
    local_date: date | None = None,
    period_start: datetime | None = None,
    period_end: datetime | None = None,
) -> str:
    """T05b v2 §2 固定顺序；``None`` 用显式 null，不省略字段。"""
    payload = [
        "runnerdata.vendor_metrics",
        1,
        [
            ["user_id", "int", _int(user_id)],
            ["source_type", "str", _check_text("source_type", source_type, MAX_SOURCE_TYPE)],
            ["metric_code", "str", _check_text("metric_code", metric_code, MAX_METRIC_CODE)],
            ["granularity", "str", _check_text("granularity", granularity, MAX_GRANULARITY)],
            ["measured_at", "datetime", _dt(measured_at)],
            ["local_date", "date", _d(local_date)],
            ["period_start", "datetime", _dt(period_start)],
            ["period_end", "datetime", _dt(period_end)],
        ],
    ]
    canonical = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _payload_hash(item: VendorMetricInput) -> str:
    """业务值指纹；不包含身份字段和 raw_ref 快照哈希，只判断值是否变化。"""
    payload = {
        "source_metric_name": item.source_metric_name,
        "value_num": None if item.value_num is None else round(float(item.value_num), 3),
        "value_text": item.value_text,
        "unit": item.unit,
        "algorithm_name": item.algorithm_name,
        "algorithm_version": item.algorithm_version,
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                           allow_nan=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate_item(item: VendorMetricInput) -> None:
    _check_text("source_type", item.source_type, MAX_SOURCE_TYPE)
    _check_text("metric_code", item.metric_code, MAX_METRIC_CODE)
    _check_text("granularity", item.granularity, MAX_GRANULARITY)
    if item.local_date is None and item.measured_at is None and item.period_start is None:
        raise IdemKeyValueError("measured_at/local_date/period_start 至少一个非空")
    if item.granularity == "daily" and item.local_date is None:
        raise IdemKeyValueError("daily 指标必须提供 local_date")
    if item.granularity not in {"instant", "daily", "period"}:
        raise IdemKeyValueError(f"未定义的 granularity：{item.granularity}")
    if item.value_num is None and item.value_text is None:
        raise IdemKeyValueError("value_num/value_text 至少一个非空；缺失行不写入")
    if item.value_text is not None and len(item.value_text) > 128:
        raise IdemKeyValueError("value_text 超过 128 字符")
    if item.unit is not None and len(item.unit) > 16:
        raise IdemKeyValueError("unit 超过 16 字符")
    if item.source_metric_name is not None and len(item.source_metric_name) > 64:
        raise IdemKeyValueError("source_metric_name 超过 64 字符")
    if item.algorithm_name is not None and len(item.algorithm_name) > 64:
        raise IdemKeyValueError("algorithm_name 超过 64 字符")
    if item.algorithm_version is not None and len(item.algorithm_version) > 32:
        raise IdemKeyValueError("algorithm_version 超过 32 字符")


def find_vendor_metric(user_id: int, db: Session, idem_key: str) -> VendorMetric | None:
    return db.scalars(
        select(VendorMetric).where(
            VendorMetric.user_id == user_id,
            VendorMetric.idem_key == idem_key,
        )
    ).one_or_none()


def list_vendor_metrics(
    user_id: int,
    db: Session,
    *,
    source_type: str,
    metric_codes: tuple[str, ...],
    start_date: date | None = None,
    end_date: date | None = None,
    data_source_id: int | None = None,
) -> list[VendorMetric]:
    stmt = select(VendorMetric).where(
        VendorMetric.user_id == user_id,
        VendorMetric.source_type == source_type,
        VendorMetric.metric_code.in_(metric_codes),
    )
    if start_date is not None:
        stmt = stmt.where(VendorMetric.local_date >= start_date)
    if end_date is not None:
        stmt = stmt.where(VendorMetric.local_date <= end_date)
    if data_source_id is not None:
        stmt = stmt.where(VendorMetric.data_source_id == data_source_id)
    return list(db.scalars(stmt.order_by(VendorMetric.local_date, VendorMetric.metric_code)))


def count_garmin_sources(user_id: int, db: Session) -> int:
    """统计该用户的 Garmin 数据源实例数；T10 只允许 0 或 1。"""
    return int(
        db.scalar(
            select(func.count())
            .select_from(DataSource)
            .where(
                DataSource.user_id == user_id,
                DataSource.source_type == "garmin_mcp",
            )
        )
        or 0
    )


def upsert_vendor_metric(
    user_id: int,
    db: Session,
    item: VendorMetricInput,
    *,
    fetched_at: datetime | None = None,
    refresh_raw_ref: bool = False,
) -> VendorUpsertResult:
    _validate_item(item)
    key = build_vendor_idem_key(
        user_id,
        source_type=item.source_type,
        metric_code=item.metric_code,
        granularity=item.granularity,
        measured_at=item.measured_at,
        local_date=item.local_date,
        period_start=item.period_start,
        period_end=item.period_end,
    )
    existing = find_vendor_metric(user_id, db, key)
    now = (fetched_at or datetime.now(UTC)).replace(microsecond=0, tzinfo=None)
    digest = _payload_hash(item)
    if existing is not None:
        if existing.data_source_id != item.data_source_id:
            raise DataSourceConflict(
                f"同一 vendor_metrics 身份出现不同 data_source_id："
                f"{existing.data_source_id} != {item.data_source_id}"
            )
        if existing.payload_hash == digest:
            existing.fetched_at = now
            if refresh_raw_ref and item.raw_ref:
                existing.raw_ref = {**(existing.raw_ref or {}), **item.raw_ref}
            db.flush()
            return VendorUpsertResult("duplicate", item.metric_code, item.local_date, key, existing.id)
        existing.value_num = item.value_num
        existing.value_text = item.value_text
        existing.source_metric_name = item.source_metric_name
        existing.unit = item.unit
        existing.algorithm_name = item.algorithm_name
        existing.algorithm_version = item.algorithm_version
        existing.raw_ref = item.raw_ref
        existing.payload_hash = digest
        existing.fetched_at = now
        db.flush()
        return VendorUpsertResult("updated", item.metric_code, item.local_date, key, existing.id)

    row = VendorMetric(
        user_id=user_id,
        source_type=item.source_type,
        data_source_id=item.data_source_id,
        metric_code=item.metric_code,
        source_metric_name=item.source_metric_name,
        granularity=item.granularity,
        measured_at=item.measured_at,
        local_date=item.local_date,
        period_start=item.period_start,
        period_end=item.period_end,
        value_num=None if item.value_num is None else Decimal(str(item.value_num)),
        value_text=item.value_text,
        unit=item.unit,
        algorithm_name=item.algorithm_name,
        algorithm_version=item.algorithm_version,
        raw_ref=item.raw_ref,
        payload_hash=digest,
        fetched_at=now,
        idem_key=key,
        idem_key_version=1,
    )
    db.add(row)
    db.flush()
    return VendorUpsertResult("created", item.metric_code, item.local_date, key, row.id)


def upsert_vendor_metrics(
    user_id: int,
    db: Session,
    items: list[VendorMetricInput],
    *,
    fetched_at: datetime | None = None,
) -> list[VendorUpsertResult]:
    """逐条 SAVEPOINT：一条失败只回滚该条，不拖垮整批。"""
    results: list[VendorUpsertResult] = []
    if not items:
        return results
    # The first INSERT/UPDATE also starts the DB-level transaction on SQLite
    # (legacy isolation starts a transaction on DML, not on SELECT). Without it,
    # a SAVEPOINT would be the outermost transaction and RELEASE would commit.
    try:
        results.append(upsert_vendor_metric(user_id, db, items[0], fetched_at=fetched_at))
    except IntegrityError:
        results.append(
            VendorUpsertResult("rejected", items[0].metric_code, items[0].local_date, "", None,
                               "INTEGRITY_ERROR")
        )
    except VendorMetricError as exc:
        results.append(
            VendorUpsertResult("rejected", items[0].metric_code, items[0].local_date, "", None,
                               str(exc))
        )
    for item in items[1:]:
        try:
            with db.begin_nested():
                results.append(upsert_vendor_metric(user_id, db, item, fetched_at=fetched_at))
        except IntegrityError:
            results.append(
                VendorUpsertResult("rejected", item.metric_code, item.local_date, "", None,
                                   "INTEGRITY_ERROR")
            )
        except VendorMetricError as exc:
            results.append(
                VendorUpsertResult("rejected", item.metric_code, item.local_date, "", None,
                                   str(exc))
            )
    return results


__all__ = [
    "DataSourceConflict",
    "IdemKeyTypeError",
    "IdemKeyValueError",
    "VendorMetricError",
    "VendorMetricInput",
    "VendorUpsertResult",
    "build_vendor_idem_key",
    "count_garmin_sources",
    "find_vendor_metric",
    "list_vendor_metrics",
    "upsert_vendor_metric",
    "upsert_vendor_metrics",
]
