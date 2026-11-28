"""Vendor observations and daily-health projection through the existing tables."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.metric import DailyHealth
from app.repository.activity_links import lock_owner
from app.repository.vendor_metrics import (
    VendorMetricError, VendorMetricInput, list_vendor_metrics, upsert_vendor_metric,
)

SLEEP_FIELDS = {
    "sleep.main_duration": "sleep_total_s",
    "sleep.score": "sleep_score",
    "sleep.deep_duration": "sleep_deep_s",
    "sleep.light_duration": "sleep_shallow_s",
    "sleep.rem_duration": "sleep_rem_s",
    "sleep.awake_duration": "sleep_awake_s",
    "sleep.efficiency": "sleep_efficiency",
    "heart.resting": "resting_hr",
    "recovery.snapshot_duration": "recovery_time_s",
    "hrv.sleep_status": "hrv_status",
}
HRV_AVG = "hrv.sleep_avg"
STAGE_RATIOS = ("sleep.deep_ratio", "sleep.light_ratio", "sleep.rem_ratio")
LTHR = "threshold.running_hr"
LT_PACE = "threshold.running_pace"
BATTERY_CODES = ("garmin.body_battery.level", "garmin.body_battery.charged", "garmin.body_battery.drained")
SOURCES = ("garmin_mcp", "coros_mcp")


@dataclass
class HealthFetch:
    observations: list[list[VendorMetricInput]] = field(default_factory=list)
    issues: dict[str, str] = field(default_factory=dict)
    #: 无日期快照（如 COROS 体能评估）：只做报告/投影，不写 vendor_metrics。
    snapshots: dict[str, dict] = field(default_factory=dict)


def persist_health(user_id: int, db: Session, source_type: str, data_source_id: int,
                   fetched: HealthFetch) -> dict[str, int]:
    """Each observation and its local projection either commit together or retry together."""
    counts = dict(created=0, updated=0, duplicate=0, rejected=0)
    if fetched.observations:
        lock_owner(user_id, db)
    for group in fetched.observations:
        if not group:
            continue
        first = group[0]
        day = first.local_date
        if day is None or any(item.source_type != source_type or item.local_date != day for item in group):
            counts["rejected"] += len(group)
            continue
        try:
            with db.begin_nested():
                results = [
                    upsert_vendor_metric(
                        user_id, db, replace(item, data_source_id=data_source_id), refresh_raw_ref=True,
                    )
                    for item in group
                ]
                projected = [item for item in group if item.metric_code in SLEEP_FIELDS or item.metric_code in (HRV_AVG, *STAGE_RATIOS)]
                if projected:
                    row = db.scalar(select(DailyHealth).where(
                        DailyHealth.user_id == user_id,
                        DailyHealth.source_type == source_type,
                        DailyHealth.local_date == day,
                    ).with_for_update())
                    if row is None:
                        row = DailyHealth(user_id=user_id, source_type=source_type, local_date=day)
                        db.add(row)
                    refs = dict(row.source_metric_ref or {})
                    for item, result in zip(group, results, strict=True):
                        column = SLEEP_FIELDS.get(item.metric_code)
                        if column == "hrv_status":
                            # The longer native value still lives in vendor_metrics.
                            row.hrv_status = item.value_text if item.value_text and len(item.value_text) <= 16 else None
                        elif column:
                            value = item.value_num
                            if value is not None:
                                setattr(row, column, Decimal(str(value)) if column == "sleep_efficiency" else int(value))
                        if column or item.metric_code in (HRV_AVG, *STAGE_RATIOS):
                            refs[item.metric_code] = result.row_id
                    row.source_metric_ref = refs
                    db.flush()
        except (VendorMetricError, IntegrityError, ValueError):
            counts["rejected"] += len(group)
            continue
        for result in results:
            counts[result.kind] += 1
    return counts


def health_rows(user_id: int, db: Session, codes: tuple[str, ...], start: date, end: date):
    for source in SOURCES:
        yield from list_vendor_metrics(user_id, db, source_type=source, metric_codes=codes,
                                       start_date=start, end_date=end)


def metric_time(value: datetime | None) -> str | None:
    return value.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z") if value is not None else None


def threshold_estimates(user_id: int, db: Session, start: date, end: date) -> list[dict]:
    latest = {}
    for row in health_rows(user_id, db, (LTHR, LT_PACE), start, end):
        if row.value_num is None or row.unit != ("bpm" if row.metric_code == LTHR else "s_per_km"):
            continue
        key = (row.source_type, row.metric_code)
        old = latest.get(key)
        current_order = (row.local_date, row.measured_at or datetime.min, row.id)
        if old is None or current_order > (old.local_date, old.measured_at or datetime.min, old.id):
            latest[key] = row
    return [
        {
            "source_type": row.source_type, "metric_code": row.metric_code,
            "value": float(row.value_num), "unit": row.unit,
            "local_date": row.local_date.isoformat(), "measured_at": metric_time(row.measured_at),
        }
        for _, row in sorted(latest.items())
    ]
