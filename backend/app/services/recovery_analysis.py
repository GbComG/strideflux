"""HRV / 睡眠 / 恢复数据的只读可用性投影（recovery-v1）。

本模块只读取 ``daily_health`` 中已经落库的厂商每日健康投影，不自行计算
恢复分数、readiness、训练建议或睡眠评分：

- ``daily_health`` 的值由厂商提供，按 ``source_type`` 隔离，禁止跨源合并；
- 有数据时按日返回原始字段和“每个来源的最新一行”，只做描述性展示；
- ``recovery_score`` / ``readiness_score`` 固定不可用，理由为缺少可验证算法与原始数据。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.errors import ValidationAppError
from app.repository import health as health_repo
from app.services.analysis import _iso_utc, _resolve_period, _resolve_timezone
from app.services.vendor_health import HRV_AVG, STAGE_RATIOS, health_rows, metric_time

ALGORITHM_VERSION = "recovery-v1"
METRIC_REF = "02 §9 / HRV 与睡眠恢复口径"
OBSERVED_FIELDS: tuple[str, ...] = (
    "resting_hr",
    "hrv_rmssd_ms",
    "hrv_nightly_ms",
    "hrv_status",
    "sleep_total_s",
    "sleep_score",
    "sleep_deep_s",
    "sleep_shallow_s",
    "sleep_rem_s",
    "sleep_awake_s",
    "sleep_efficiency",
    "respiration_brpm",
    "spo2_pct",
    "stress_avg",
    "training_readiness",
    "recovery_time_s",
)


def _number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    return round(float(value), 2)


def _integer(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    return int(value)


class RecoveryAnalysisService:
    """每日健康数据可用性投影；不做任何恢复评分推断。"""

    def recovery(
        self,
        user_id: int,
        db: Session,
        *,
        range_key: str = "90d",
        start: datetime | str | None = None,
        end: datetime | str | None = None,
        as_of: datetime | str | None = None,
    ) -> dict[str, Any]:
        timezone_name = _resolve_timezone(user_id, db)
        tz = ZoneInfo(timezone_name)
        try:
            period = _resolve_period(
                range_key=range_key, start=start, end=end, as_of=as_of, tz=tz
            )
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc

        rows = health_repo.list_daily_health(
            user_id,
            db,
            start_date=period.start_local.date(),
            end_date=period.end_local.date(),
        )

        facts = {
            row.id: row
            for row in health_rows(
                user_id, db, (HRV_AVG, "hrv.sleep_status", "sleep.main_duration", *STAGE_RATIOS),
                period.start_local.date(), period.end_local.date(),
            )
        }
        observations = [
            {
                "local_date": row.local_date.isoformat(),
                "source_type": row.source_type,
                "resting_hr": _integer(row.resting_hr),
                "hrv_rmssd_ms": _number(row.hrv_rmssd_ms),
                "hrv_status": row.hrv_status,
                "sleep_total_s": _integer(row.sleep_total_s),
                "sleep_score": _integer(row.sleep_score),
                "sleep_deep_s": _integer(row.sleep_deep_s),
                "sleep_shallow_s": _integer(row.sleep_shallow_s),
                "sleep_rem_s": _integer(row.sleep_rem_s),
                "sleep_awake_s": _integer(row.sleep_awake_s),
                "sleep_efficiency": _number(row.sleep_efficiency),
                "respiration_brpm": _number(row.respiration_brpm),
                "spo2_pct": _number(row.spo2_pct),
                "stress_avg": _integer(row.stress_avg),
                "training_readiness": _integer(row.training_readiness),
                "recovery_time_s": _integer(row.recovery_time_s),
            }
            for row in rows
        ]

        for item, row in zip(observations, rows, strict=True):
            refs = row.source_metric_ref or {}
            avg = facts.get(refs.get(HRV_AVG))
            native_status = facts.get(refs.get("hrv.sleep_status"))
            sleep = facts.get(refs.get("sleep.main_duration"))
            item["hrv_nightly_ms"] = _number(avg.value_num) if avg else None
            item["hrv_window_end"] = metric_time(avg.period_end) if avg else None
            if native_status is not None:
                item["hrv_status"] = native_status.value_text
                if item["hrv_window_end"] is None:
                    item["hrv_window_end"] = metric_time(native_status.period_end)
            item["sleep_started_at"] = metric_time(sleep.period_start) if sleep else None
            item["sleep_ended_at"] = metric_time(sleep.period_end) if sleep else None
            item["sleep_stage_ratios_pct"] = {
                label: float(fact.value_num)
                for label, code in zip(("deep", "light", "rem"), STAGE_RATIOS, strict=True)
                if (fact := facts.get(refs.get(code))) is not None and fact.value_num is not None
            }

        latest_by_source: dict[str, dict[str, Any]] = {}
        for item in observations:
            latest_by_source[item["source_type"]] = item

        sources = sorted({item["source_type"] for item in observations})
        availability = []
        for field in OBSERVED_FIELDS:
            count = sum(item[field] is not None for item in observations)
            availability.append(
                {
                    "field": field,
                    "rows_with_value": count,
                    "coverage_ratio": round(count / len(observations), 4) if observations else 0.0,
                }
            )

        days = sorted({item["local_date"] for item in observations})
        has_data = bool(observations)
        reasons: list[str] = []
        warnings: list[str] = []
        if not has_data:
            reasons.append("NO_HEALTH_DATA")
            warnings.append("NO_SYNCED_HEALTH_DATA")

        now = datetime.now(UTC)
        return {
            "range": period.key,
            "range_start": _iso_utc(period.start_utc),
            "range_end": _iso_utc(period.end_utc),
            "range_start_local": period.start_local.isoformat(),
            "range_end_local": period.end_local.isoformat(),
            "timezone": timezone_name,
            "as_of": _iso_utc(period.as_of_utc),
            "as_of_local": period.as_of_local.isoformat(),
            "partial_period": period.partial,
            "status": "ok" if has_data else "no_data",
            "reason_codes": reasons,
            "warnings": warnings,
            "data_source": "daily_health",
            "source_count": len(sources),
            "sources": sources,
            "days_with_data": len(days),
            "latest_date": days[-1] if days else None,
            "observations_total": len(observations),
            "observations": observations,
            "latest_by_source": [latest_by_source[source] for source in sources],
            "field_availability": availability,
            "missing_fields": [
                item["field"] for item in availability if item["rows_with_value"] == 0
            ],
            "recovery_score": {
                "available": False,
                "value": None,
                "reason": "NO_RECOVERY_SCORE_ALGORITHM",
                "note": "当前没有可验证的恢复评分算法；daily_health 只存厂商直供值，不自算 readiness。",
            },
            "readiness_score": {
                "available": False,
                "value": None,
                "reason": "NO_READINESS_DATA" if not has_data else "VENDOR_READINESS_NOT_SCORED",
                "note": "training_readiness 只按厂商原值展示，不重算、不解释为训练建议。",
            },
            "ingestion_conditions": [
                "通过数据源的健康同步读取可用厂商指标",
                "同日多来源并列展示",
            ],
            "metric_definition_ref": METRIC_REF,
            "algorithm_version": ALGORITHM_VERSION,
        }


_service: RecoveryAnalysisService | None = None


def get_recovery_service() -> RecoveryAnalysisService:
    global _service
    if _service is None:
        _service = RecoveryAnalysisService()
    return _service


__all__ = [
    "ALGORITHM_VERSION",
    "METRIC_REF",
    "OBSERVED_FIELDS",
    "RecoveryAnalysisService",
    "get_recovery_service",
]
