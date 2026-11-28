"""乳酸阈值相关分析（lthr-v1）。

严格区分四类概念，绝不互相替代：

1. **实验室乳酸阈值**：需要血气/乳酸采样与分级负荷测试；当前系统没有这类数据，
   接口固定返回 ``available=false``。
2. **乳酸阈值心率（LTHR）**：当前唯一可用来源是 ``user_profiles.hr_lthr``，
   属于用户手动维护的基线，标为 ``user_reported``，不是设备实测或实验室测定。
3. 设备阈值心率与配速估计读取 vendor_metrics，各来源单独展示。
   阈值暴露分析继续使用用户手动维护的心率基线。

本模块只做“配置 LTHR + 阈值附近心率暴露”的描述性分析：
- 逐采样路径要求有效心率覆盖 ≥ 80% 活动时长、相邻采样间隔 ≤ 60 s，标 ``measured``；
- 覆盖不足或没有采样时用活动平均心率落在哪个相对 LTHR 区间 × 总时长，标 ``approximate``；
- 两条路径的秒数分开返回，不合并成“精确总时长”。

相对强度分带（占 LTHR 的百分比）只是展示用锚点，不是生理学阈值：
``<80%``、``80–90%``、``90–100%``、``>=100%``。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.errors import ValidationAppError
from app.core.hr import HR_MAX_BPM, HR_MIN_BPM, is_valid_hr_bpm
from app.repository import users as users_repo
from app.repository.analysis import (
    ActivityProjection,
    HrStreamPoint,
    list_activity_projections,
    list_hr_streams,
)
from app.services.analysis import RUNNING_ACTIVITY_TYPES, _iso_utc, _resolve_period, _resolve_timezone
from app.services.vendor_health import threshold_estimates

ALGORITHM_VERSION = "lthr-v1"
METRIC_REF = "02 §9 / 阈值分析口径"
STREAM_COVERAGE_THRESHOLD = 0.8
MAX_STREAM_GAP_S = 60
MAX_ACTIVITY_ITEMS = 100
MIN_SESSION_SECONDS = 60

BANDS: tuple[dict[str, Any], ...] = (
    {"id": "lt_80", "label": "<80% LTHR", "lower_pct": 0.0, "upper_pct": 0.8},
    {"id": "80_90", "label": "80–90% LTHR", "lower_pct": 0.8, "upper_pct": 0.9},
    {"id": "90_100", "label": "90–100% LTHR", "lower_pct": 0.9, "upper_pct": 1.0},
    {"id": "ge_100", "label": "≥100% LTHR", "lower_pct": 1.0, "upper_pct": None},
)
BAND_IDS = tuple(band["id"] for band in BANDS)


def _round(value: float, digits: str = "0.01") -> float:
    return float(Decimal(str(value)).quantize(Decimal(digits), rounding=ROUND_HALF_UP))


def _band_of(bpm: float, lthr: int) -> str:
    ratio = bpm / lthr
    if ratio < 0.8:
        return "lt_80"
    if ratio < 0.9:
        return "80_90"
    if ratio < 1.0:
        return "90_100"
    return "ge_100"


def _bands_for(lthr: int) -> list[dict[str, Any]]:
    result = []
    for band in BANDS:
        upper = band["upper_pct"]
        result.append(
            {
                "id": band["id"],
                "label": band["label"],
                "lower_pct": band["lower_pct"],
                "upper_pct": upper,
                "lower_bpm": int(round(lthr * band["lower_pct"])),
                "upper_bpm": None if upper is None else int(round(lthr * upper)),
            }
        )
    return result


@dataclass(frozen=True, slots=True)
class _StreamExposure:
    seconds_by_band: dict[str, float]
    valid_seconds: float
    coverage: float
    measured: bool


def _stream_exposure(duration_s: int, points: list[HrStreamPoint], lthr: int) -> _StreamExposure:
    seconds = {band: 0.0 for band in BAND_IDS}
    valid_seconds = 0.0
    for previous, current in zip(points, points[1:]):
        gap = current.t_offset_s - previous.t_offset_s
        if gap <= 0 or gap > MAX_STREAM_GAP_S:
            continue
        start = max(previous.t_offset_s, 0)
        end = min(current.t_offset_s, duration_s)
        if end <= start:
            continue
        dt = float(end - start)
        heart_rate = previous.value
        if not (HR_MIN_BPM <= heart_rate <= HR_MAX_BPM):
            continue
        valid_seconds += dt
        seconds[_band_of(heart_rate, lthr)] += dt
    coverage = valid_seconds / duration_s if duration_s > 0 else 0.0
    return _StreamExposure(
        seconds_by_band=seconds,
        valid_seconds=valid_seconds,
        coverage=coverage,
        measured=coverage >= STREAM_COVERAGE_THRESHOLD,
    )


def _avg_exposure(duration_s: int, avg_hr: int, lthr: int) -> dict[str, float]:
    seconds = {band: 0.0 for band in BAND_IDS}
    if duration_s > 0 and is_valid_hr_bpm(avg_hr):
        seconds[_band_of(avg_hr, lthr)] = float(duration_s)
    return seconds


@dataclass(frozen=True, slots=True)
class _ActivityExposure:
    activity: ActivityProjection
    started_at_utc: datetime
    measured_seconds: dict[str, float]
    approximate_seconds: dict[str, float]
    precision: str | None
    coverage: float | None
    avg_hr: int | None
    reason_codes: tuple[str, ...]

    @property
    def measured_total(self) -> float:
        return sum(self.measured_seconds.values())

    @property
    def approximate_total(self) -> float:
        return sum(self.approximate_seconds.values())

    @property
    def threshold_seconds(self) -> float:
        return self.measured_seconds["90_100"] + self.measured_seconds["ge_100"] + (
            self.approximate_seconds["90_100"] + self.approximate_seconds["ge_100"]
        )


class ThresholdAnalysisService:
    """LTHR 相关分析的唯一业务入口。"""

    def threshold(
        self,
        user_id: int,
        db: Session,
        *,
        range_key: str = "90d",
        start: datetime | str | None = None,
        end: datetime | str | None = None,
        as_of: datetime | str | None = None,
        include_simulated: bool = False,
    ) -> dict:
        timezone_name = _resolve_timezone(user_id, db)
        tz = ZoneInfo(timezone_name)
        try:
            period = _resolve_period(
                range_key=range_key, start=start, end=end, as_of=as_of, tz=tz
            )
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc

        profile = users_repo.get_profile(user_id, db)
        raw_lthr = getattr(profile, "hr_lthr", None)
        lthr = (
            int(raw_lthr)
            if isinstance(raw_lthr, (int, float))
            and not isinstance(raw_lthr, bool)
            and HR_MIN_BPM <= raw_lthr <= HR_MAX_BPM
            else None
        )
        warnings: list[str] = []
        if raw_lthr is not None and lthr is None:
            warnings.append("LTHR_OUT_OF_RANGE")
        if lthr is not None:
            if getattr(profile, "hr_max", None) and lthr > profile.hr_max:
                warnings.append("LTHR_ABOVE_HR_MAX")
            if getattr(profile, "hr_rest", None) and lthr < profile.hr_rest:
                warnings.append("LTHR_BELOW_HR_REST")

        lthr_block = {
            "available": lthr is not None,
            "bpm": lthr,
            "source": "user_profile_manual" if lthr is not None else None,
            "precision": "user_reported" if lthr is not None else None,
            "is_lab_measured": False,
            "is_device_estimate": False,
            "reason": (
                None
                if lthr is not None
                else ("LTHR_OUT_OF_RANGE" if raw_lthr is not None else "LTHR_NOT_CONFIGURED")
            ),
            "note": (
                "来自系统设置中手动维护的乳酸阈值心率，不是实验室测定或设备估计；"
                "修改前请确认测试条件与来源。"
                if lthr is not None
                else (
                    "已配置的 hr_lthr 超出 30–240 bpm 有效范围，请先修正。"
                    if raw_lthr is not None
                    else "尚未在系统设置→身体指标中维护乳酸阈值心率 hr_lthr。"
                )
            ),
            "warnings": warnings,
        }

        try:
            activities = list_activity_projections(
                user_id,
                db,
                start=period.start_utc,
                end=period.end_utc,
                activity_types=RUNNING_ACTIVITY_TYPES,
                include_simulated=include_simulated,
            )
            streams = (
                list_hr_streams(user_id, db, [item.id for item in activities])
                if lthr is not None
                else {}
            )
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc

        rows: list[_ActivityExposure] = []
        if lthr is not None:
            for activity in activities:
                started_at_utc = activity.started_at.replace(tzinfo=UTC)
                if activity.duration_s <= 0:
                    rows.append(
                        _ActivityExposure(
                            activity,
                            started_at_utc,
                            {band: 0.0 for band in BAND_IDS},
                            {band: 0.0 for band in BAND_IDS},
                            None,
                            0.0,
                            activity.avg_hr,
                            ("ZERO_DURATION",),
                        )
                    )
                    continue
                points = streams.get(activity.id)
                if points:
                    exposure = _stream_exposure(activity.duration_s, points, lthr)
                    if exposure.measured:
                        rows.append(
                            _ActivityExposure(
                                activity,
                                started_at_utc,
                                exposure.seconds_by_band,
                                {band: 0.0 for band in BAND_IDS},
                                "measured",
                                _round(exposure.coverage, "0.0001"),
                                activity.avg_hr,
                                (),
                            )
                        )
                        continue
                    reason = ("STREAM_COVERAGE_LOW",)
                    coverage = _round(exposure.coverage, "0.0001")
                else:
                    reason = ("NO_HR_STREAM",)
                    coverage = None

                approximate = _avg_exposure(activity.duration_s, activity.avg_hr, lthr)
                if not any(approximate.values()):
                    rows.append(
                        _ActivityExposure(
                            activity,
                            started_at_utc,
                            {band: 0.0 for band in BAND_IDS},
                            approximate,
                            None,
                            coverage,
                            activity.avg_hr,
                            ("MISSING_HEART_RATE", *reason),
                        )
                    )
                    continue
                rows.append(
                    _ActivityExposure(
                        activity,
                        started_at_utc,
                        {band: 0.0 for band in BAND_IDS},
                        approximate,
                        "approximate",
                        coverage,
                        activity.avg_hr,
                        (*reason, "AVG_HR_APPROXIMATION"),
                    )
                )

        measured_seconds = {band: 0.0 for band in BAND_IDS}
        approximate_seconds = {band: 0.0 for band in BAND_IDS}
        measured_count = approximate_count = uncomputable_count = 0
        for row in rows:
            if row.precision == "measured":
                measured_count += 1
                for band, value in row.measured_seconds.items():
                    measured_seconds[band] += value
            elif row.precision == "approximate":
                approximate_count += 1
                for band, value in row.approximate_seconds.items():
                    approximate_seconds[band] += value
            else:
                uncomputable_count += 1

        measured_total = sum(measured_seconds.values())
        approximate_total = sum(approximate_seconds.values())
        if lthr is None:
            uncomputable_count = len(activities)
        combined = {
            band: measured_seconds[band] + approximate_seconds[band] for band in BAND_IDS
        }
        combined_total = measured_total + approximate_total
        measured_share = measured_total / combined_total if combined_total else 0.0
        if not rows or combined_total == 0:
            confidence = "unknown"
        elif measured_share >= 0.8 and measured_count >= 3:
            confidence = "high"
        elif measured_share >= 0.5:
            confidence = "medium"
        else:
            confidence = "low"

        session_rows = sorted(
            rows, key=lambda row: row.threshold_seconds, reverse=True
        )
        items = []
        for row in session_rows[:MAX_ACTIVITY_ITEMS]:
            max_band = (
                max(
                    BAND_IDS,
                    key=lambda band: row.measured_seconds[band] + row.approximate_seconds[band],
                )
                if row.precision is not None
                else None
            )
            items.append(
                {
                    "activity_id": row.activity.id,
                    "activity_type": row.activity.activity_type,
                    "started_at": _iso_utc(row.started_at_utc),
                    "duration_s": row.activity.duration_s,
                    "avg_hr": row.avg_hr,
                    "precision": row.precision,
                    "stream_coverage": row.coverage,
                    "time_at_or_above_lthr_s": _round(row.threshold_seconds),
                    "max_band": max_band,
                    "reason_codes": list(row.reason_codes),
                }
            )

        estimates = threshold_estimates(user_id, db, period.start_local.date(), period.end_local.date())
        heart_rate = [row for row in estimates if row["unit"] == "bpm"]
        pace = [row for row in estimates if row["unit"] == "s_per_km"]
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
            "includes_simulated": include_simulated,
            "activity_types": list(RUNNING_ACTIVITY_TYPES),
            "lthr": lthr_block,
            "bands": _bands_for(lthr) if lthr is not None else [],
            "exposure": {
                "measured": {
                    "seconds_by_band": {band: _round(value) for band, value in measured_seconds.items()},
                    "total_seconds": _round(measured_total),
                    "activity_count": measured_count,
                },
                "approximate": {
                    "seconds_by_band": {
                        band: _round(value) for band, value in approximate_seconds.items()
                    },
                    "total_seconds": _round(approximate_total),
                    "activity_count": approximate_count,
                },
                "combined": {
                    "seconds_by_band": {band: _round(value) for band, value in combined.items()},
                    "total_seconds": _round(combined_total),
                    "activity_count": measured_count + approximate_count,
                    "measured_share": _round(measured_share, "0.0001"),
                },
            },
            "summary": {
                "activity_count": len(activities),
                "measured_count": measured_count,
                "approximate_count": approximate_count,
                "uncomputable_count": uncomputable_count,
                "coverage_ratio": _round(
                    (measured_count + approximate_count) / len(activities), "0.0001"
                )
                if activities
                else 0.0,
                "measured_time_share": _round(measured_share, "0.0001"),
                "measured_time_at_or_above_lthr_s": _round(
                    measured_seconds["90_100"] + measured_seconds["ge_100"]
                ),
                "approximate_time_at_or_above_lthr_s": _round(
                    approximate_seconds["90_100"] + approximate_seconds["ge_100"]
                ),
                "combined_time_at_or_above_lthr_s": _round(
                    measured_seconds["90_100"]
                    + measured_seconds["ge_100"]
                    + approximate_seconds["90_100"]
                    + approximate_seconds["ge_100"]
                ),
                "confidence": confidence,
            },
            "activities": items,
            "activity_items_total": len(rows),
            "activity_items_truncated": len(rows) > MAX_ACTIVITY_ITEMS,
            "vendor_estimates": estimates,
            "threshold_pace": {
                "available": len(pace) == 1,
                "value_s_per_km": pace[0]["value"] if len(pace) == 1 else None,
                "source": pace[0]["source_type"] if len(pace) == 1 else None,
                "reason": "VENDOR_ESTIMATE" if len(pace) == 1 else (
                    "MULTIPLE_VENDOR_ESTIMATES" if pace else "THRESHOLD_PACE_NOT_STORED"
                ),
                "note": "各厂商的设备阈值配速见 vendor_estimates。",
            },
            "device_estimate": {
                "available": len(heart_rate) == 1,
                "bpm": int(heart_rate[0]["value"]) if len(heart_rate) == 1 else None,
                "source": heart_rate[0]["source_type"] if len(heart_rate) == 1 else None,
                "reason": "VENDOR_ESTIMATE" if len(heart_rate) == 1 else (
                    "MULTIPLE_VENDOR_ESTIMATES" if heart_rate else "NO_VENDOR_LTHR_METRIC"
                ),
                "note": "各厂商的设备阈值心率见 vendor_estimates。",
            },
            "lab_measurement": {
                "available": False,
                "value": None,
                "reason": "NO_LAB_DATA",
                "note": "系统没有实验室分级负荷与乳酸采样数据。",
            },
            "metric_definition_ref": METRIC_REF,
            "algorithm_version": ALGORITHM_VERSION,
        }


_service: ThresholdAnalysisService | None = None


def get_threshold_service() -> ThresholdAnalysisService:
    global _service
    if _service is None:
        _service = ThresholdAnalysisService()
    return _service


__all__ = [
    "ALGORITHM_VERSION",
    "BANDS",
    "MAX_ACTIVITY_ITEMS",
    "METRIC_REF",
    "ThresholdAnalysisService",
    "get_threshold_service",
]
