"""训练负荷与周期分析（自算负荷，load-v1）。

与既有 T10 厂商原生负荷（``GET /training-metrics/load``）严格区分：
- 本模块只用 RunnerData 本地活动与心率采样自算，单位 AU，不可与 Garmin 原生负荷直接比较；
- 不读取 ``vendor_metrics``，不补 0，不用大模型生成任何负荷数字。

算法：Edwards (1993) 5 区 TRIMP（SHRZ）
    load_au = Σ(某区间分钟数 × 区间权重)，权重 Z1..Z5 = 1..5
依据：Edwards S. High performance training and racing. In: The Heart Rate Monitor Book.
      Sacramento: Feet Fleet Press; 1993:113–123.
说明：该指标是相对内部负荷指数，区间权重没有生理学绝对依据（方法学综述亦如此提示）。

两条计算路径：
1. ``stream_zone_trimp``（precision=measured）：逐心率采样积分，要求采样覆盖
   ≥ 80% 活动时长、相邻采样间隔 ≤ 60 s；覆盖率不足时退回均心近似并标注原因。
2. ``avg_hr_zone_trimp``（precision=approximate）：用活动平均心率所在区间 × 总时长，
   只能作为近似，不冒充逐采样结果。

区间来自 ``user_profiles``（复用 hr_zones 服务，支持 percent_max / karvonen / lthr / manual）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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
    earliest_activity_started_at,
    list_activity_projections,
    list_hr_streams,
)
from app.services.analysis import (
    RUNNING_ACTIVITY_TYPES,
    _bucket_label_and_bounds,
    _iso_utc,
    _midnight,
    _resolve_period,
    _resolve_timezone,
)
from app.services.hr_zones import (
    can_compute_hr_zones,
    compute_hr_zones,
    display_zones,
    missing_baseline_reason,
    zone_model,
    zone_of,
)

ZONE_WEIGHTS: dict[str, int] = {"Z1": 1, "Z2": 2, "Z3": 3, "Z4": 4, "Z5": 5}
STREAM_COVERAGE_THRESHOLD = 0.8
MAX_STREAM_GAP_S = 60
ACWR_LOW = 0.8
ACWR_HIGH = 1.3
MAX_ACTIVITY_ITEMS = 100
WINDOW_ACUTE_DAYS = 7
WINDOW_CHRONIC_DAYS = 28
ALGORITHM_VERSION = "load-v1"
METRIC_REF = "02 §9"
LOAD_MODEL = {
    "id": "edwards_trimp_v1",
    "units": "AU",
    "zone_weights": ZONE_WEIGHTS,
    "stream_coverage_threshold": STREAM_COVERAGE_THRESHOLD,
    "max_stream_gap_s": MAX_STREAM_GAP_S,
    "description": "Edwards 5 区 TRIMP：各心率区间分钟数 × 权重（1–5）；相对内部负荷指数，非 Garmin 原生负荷",
    "reference": "Edwards 1993, The Heart Rate Monitor Book, 113–123；ACWR 参考区间为经验口径（Gabbett 2016，存在争议）",
}


def _round(value: float, digits: str) -> float:
    return float(Decimal(str(value)).quantize(Decimal(digits), rounding=ROUND_HALF_UP))


def _zone_weight(zone: str, weights: dict[str, int]) -> int:
    return weights.get(zone, 0)


def _seconds_by_zone(zones: list[dict[str, Any]]) -> dict[str, float]:
    return {str(zone["zone"]): 0.0 for zone in zones}


def _zone_weights(zones: list[dict[str, Any]]) -> dict[str, int]:
    return {str(zone["zone"]): min(index + 1, 5) for index, zone in enumerate(zones)}


@dataclass(frozen=True, slots=True)
class _LoadResult:
    load_au: float | None
    method: str | None
    precision: str | None
    hr_source: str | None
    stream_coverage: float | None
    zone_seconds: dict[str, float]
    below_zone_seconds: float | None
    max_zone: str | None
    stream_avg_hr: float | None
    reason_codes: tuple[str, ...]


UNCOMPUTABLE_BASELINE = _LoadResult(
    None, None, None, None, None, {}, None, None, None, ("HR_BASELINE_MISSING",)
)


@dataclass(frozen=True, slots=True)
class _ActivityLoad:
    activity: ActivityProjection
    started_at_utc: datetime
    load: _LoadResult


def _stream_load(
    duration_s: int,
    points: list[HrStreamPoint],
    zones: list[dict[str, Any]],
    weights: dict[str, int],
) -> tuple[_LoadResult, float]:
    """逐采样积分；返回结果与覆盖率（0–1）。"""
    seconds = _seconds_by_zone(zones)
    valid_hr_seconds = 0.0
    below_seconds = 0.0
    weighted_hr = 0.0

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
        valid_hr_seconds += dt
        weighted_hr += heart_rate * dt
        zone = zone_of(heart_rate, zones)
        if zone is None:
            below_seconds += dt
            continue
        seconds[zone] += dt

    coverage = valid_hr_seconds / duration_s if duration_s > 0 else 0.0
    if coverage < STREAM_COVERAGE_THRESHOLD:
        return (
            _LoadResult(
                None,
                None,
                None,
                "stream",
                _round(coverage, "0.0001"),
                seconds,
                None,
                None,
                None,
                ("STREAM_COVERAGE_LOW",),
            ),
            coverage,
        )
    if valid_hr_seconds <= 0:
        return (
            _LoadResult(
                None,
                None,
                None,
                "stream",
                _round(coverage, "0.0001"),
                seconds,
                None,
                None,
                None,
                ("HR_SAMPLES_INVALID",),
            ),
            coverage,
        )

    load = sum(seconds[label] / 60.0 * weight for label, weight in weights.items())
    active = [label for label, value in seconds.items() if value > 0]
    max_zone = max(active, key=lambda label: weights.get(label, 0)) if active else None
    reasons: list[str] = []
    if not active:
        reasons.append("BELOW_ZONE_1")
    return (
        _LoadResult(
            _round(load, "0.01"),
            "stream_zone_trimp",
            "measured",
            "stream",
            _round(coverage, "0.0001"),
            {label: _round(value, "0.1") for label, value in seconds.items()},
            _round(below_seconds, "0.1"),
            max_zone,
            _round(weighted_hr / valid_hr_seconds, "0.1"),
            tuple(reasons),
        ),
        coverage,
    )


def _avg_hr_load(
    duration_s: int,
    avg_hr: int | None,
    zones: list[dict[str, Any]],
    weights: dict[str, int],
    *,
    extra_reasons: tuple[str, ...] = (),
    stream_coverage: float | None = None,
) -> _LoadResult:
    if not is_valid_hr_bpm(avg_hr):
        reasons = ("MISSING_HEART_RATE",) + extra_reasons
        return _LoadResult(
            None, None, None, None, stream_coverage, {}, None, None, None, reasons
        )
    zone = zone_of(float(avg_hr), zones)
    if zone is None:
        return _LoadResult(
            0.0,
            "avg_hr_zone_trimp",
            "approximate",
            "avg_hr",
            stream_coverage,
            {},
            float(duration_s),
            None,
            float(avg_hr),
            ("BELOW_ZONE_1", "AVG_HR_APPROXIMATION") + extra_reasons,
        )
    weight = _zone_weight(zone, weights)
    load = duration_s / 60.0 * weight
    return _LoadResult(
        _round(load, "0.01"),
        "avg_hr_zone_trimp",
        "approximate",
        "avg_hr",
        stream_coverage,
        {zone: float(duration_s)},
        0.0,
        zone,
        float(avg_hr),
        ("AVG_HR_APPROXIMATION",) + extra_reasons,
    )


def _compute_activity_load(
    activity: ActivityProjection,
    points: list[HrStreamPoint] | None,
    zones: list[dict[str, Any]],
    weights: dict[str, int],
    profile_ready: bool,
) -> _LoadResult:
    if not profile_ready:
        return UNCOMPUTABLE_BASELINE
    if activity.duration_s <= 0:
        return _LoadResult(None, None, None, None, None, {}, None, None, None, ("ZERO_DURATION",))

    if points and len(points) >= 2:
        stream_result, coverage = _stream_load(activity.duration_s, points, zones, weights)
        if coverage >= STREAM_COVERAGE_THRESHOLD and stream_result.load_au is not None:
            return stream_result
        if coverage >= STREAM_COVERAGE_THRESHOLD:
            extra = ("HR_SAMPLES_INVALID",)
        else:
            extra = ("STREAM_COVERAGE_LOW",)
        return _avg_hr_load(
            activity.duration_s,
            activity.avg_hr,
            zones,
            weights,
            extra_reasons=extra,
            stream_coverage=_round(coverage, "0.0001"),
        )
    return _avg_hr_load(activity.duration_s, activity.avg_hr, zones, weights)


def _acwr_status(ratio: float | None) -> str:
    if ratio is None:
        return "unknown"
    if ratio < ACWR_LOW:
        return "below_reference"
    if ratio > ACWR_HIGH:
        return "above_reference"
    return "within_reference"


class TrainingLoadAnalysisService:
    """自算训练负荷的唯一业务入口；API 与分析页只消费这里的结果。"""

    def training_load(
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
        profile = users_repo.get_profile(user_id, db)
        try:
            period = _resolve_period(
                range_key=range_key, start=start, end=end, as_of=as_of, tz=tz
            )
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc

        profile_ready = can_compute_hr_zones(profile)
        missing_reason = None if profile_ready else missing_baseline_reason(profile)
        zones = compute_hr_zones(profile) if profile_ready else []
        weights = _zone_weights(zones)

        # 急慢性窗口需要区间开始前 28 天的负荷；as_of 之后的数据不读取。
        fetch_start = period.start_utc - timedelta(days=WINDOW_CHRONIC_DAYS)
        try:
            activities = list_activity_projections(
                user_id,
                db,
                start=fetch_start,
                end=period.end_utc,
                activity_types=RUNNING_ACTIVITY_TYPES,
                include_simulated=include_simulated,
            )
            streams = list_hr_streams(user_id, db, [item.id for item in activities])
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc

        rows: list[_ActivityLoad] = []
        for activity in activities:
            started_at_utc = activity.started_at.replace(tzinfo=UTC)
            rows.append(
                _ActivityLoad(
                    activity=activity,
                    started_at_utc=started_at_utc,
                    load=_compute_activity_load(
                        activity,
                        streams.get(activity.id),
                        zones,
                        weights,
                        profile_ready,
                    ),
                )
            )

        in_period = [
            row
            for row in rows
            if period.start_utc <= row.started_at_utc < period.end_utc
        ]
        earliest_running = earliest_activity_started_at(
            user_id,
            db,
            include_simulated=include_simulated,
            activity_types=RUNNING_ACTIVITY_TYPES,
        )
        earliest_running_utc = (
            earliest_running.replace(tzinfo=UTC) if earliest_running else None
        )
        load_history_start = min(
            (row.started_at_utc for row in rows if row.load.load_au is not None),
            default=None,
        )

        weeks = self._build_weeks(period, tz, in_period)
        self._fill_acwr(weeks, rows, earliest_running_utc, period.end_utc)
        change = self._change(weeks)
        weeks = [
            {key: value for key, value in item.items() if not key.startswith("_")}
            for item in weeks
        ]

        summary = self._summary(
            in_period,
            profile_ready=profile_ready,
            missing_reason=missing_reason,
            earliest_any=earliest_running_utc,
            load_history_start=load_history_start,
        )
        items = self._items(in_period)
        total_activities = len(in_period)
        items_truncated = total_activities > MAX_ACTIVITY_ITEMS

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
            "zone_model": (zone_model(profile) if profile is not None else None),
            "zone_boundaries": display_zones(zones),
            "load_model": LOAD_MODEL,
            "summary": summary,
            "weeks": weeks,
            "change": change,
            "activities": items,
            "activity_items_total": total_activities,
            "activity_items_truncated": items_truncated,
            "metric_definition_ref": METRIC_REF,
            "algorithm_version": ALGORITHM_VERSION,
        }

    def _build_weeks(
        self,
        period: Any,
        tz: ZoneInfo,
        rows: list[_ActivityLoad],
    ) -> list[dict]:
        last_day = (period.end_utc - timedelta(microseconds=1)).astimezone(tz).date()
        day = period.start_local.date()
        buckets: dict[str, dict] = {}
        while day <= last_day:
            label, week_start, week_end = _bucket_label_and_bounds(
                _midnight(day, tz), tz, "week"
            )
            if label not in buckets:
                start_utc = week_start.astimezone(UTC)
                end_utc = week_end.astimezone(UTC)
                buckets[label] = {
                    "week": label,
                    "week_start_local": week_start.date().isoformat(),
                    "week_end_local": week_end.date().isoformat(),
                    "week_start": _iso_utc(start_utc),
                    "week_end": _iso_utc(end_utc),
                    "partial": period.start_utc > start_utc or period.end_utc < end_utc,
                    "load_au": 0.0,
                    "activity_count": 0,
                    "measured_count": 0,
                    "approximate_count": 0,
                    "uncomputable_count": 0,
                    "acute_7d_load_au": None,
                    "chronic_28d_load_au": None,
                    "chronic_weekly_avg_au": None,
                    "acwr": None,
                    "acwr_status": "unknown",
                    "chronic_complete": False,
                    "reason_codes": [],
                    "_start_utc": start_utc,
                    "_end_utc": end_utc,
                }
            day += timedelta(days=1)

        for row in rows:
            local_day = row.started_at_utc.astimezone(tz).date()
            label, _, _ = _bucket_label_and_bounds(_midnight(local_day, tz), tz, "week")
            bucket = buckets.get(label)
            if bucket is None:
                continue
            bucket["activity_count"] += 1
            result = row.load
            if result.load_au is None:
                bucket["uncomputable_count"] += 1
            elif result.method == "stream_zone_trimp":
                bucket["measured_count"] += 1
                bucket["load_au"] += result.load_au
            else:
                bucket["approximate_count"] += 1
                bucket["load_au"] += result.load_au

        ordered = sorted(buckets.values(), key=lambda item: item["_start_utc"])
        for bucket in ordered:
            if bucket["activity_count"] == 0:
                bucket["load_au"] = 0.0
            elif bucket["measured_count"] + bucket["approximate_count"] == 0:
                bucket["load_au"] = None
            else:
                bucket["load_au"] = _round(bucket["load_au"], "0.01")
            if bucket["uncomputable_count"]:
                bucket["reason_codes"].append("PARTIAL_LOAD_COVERAGE")
            if bucket["partial"]:
                bucket["reason_codes"].append("PARTIAL_WEEK")
        return ordered

    def _fill_acwr(
        self,
        weeks: list[dict],
        rows: list[_ActivityLoad],
        earliest_running: datetime | None,
        period_end: datetime,
    ) -> None:
        for bucket in weeks:
            end = min(bucket["_end_utc"], period_end)
            acute_start = end - timedelta(days=WINDOW_ACUTE_DAYS)
            chronic_start = end - timedelta(days=WINDOW_CHRONIC_DAYS)
            acute_load, acute_total, acute_uncomputable = _window_load(rows, acute_start, end)
            chronic_load, chronic_total, chronic_uncomputable = _window_load(
                rows, chronic_start, end
            )
            bucket["acute_7d_load_au"] = _round(acute_load, "0.01") if acute_total else 0.0
            bucket["chronic_28d_load_au"] = (
                _round(chronic_load, "0.01") if chronic_total else 0.0
            )
            history_complete = (
                earliest_running is not None and earliest_running <= chronic_start
            )
            chronic_complete = (
                history_complete and chronic_uncomputable == 0 and chronic_total > 0
            )
            bucket["chronic_complete"] = chronic_complete
            if not history_complete:
                bucket["reason_codes"].append("INSUFFICIENT_HISTORY")
            elif chronic_uncomputable:
                bucket["reason_codes"].append("INCOMPLETE_LOAD_COVERAGE")
            if chronic_load > 0 and acute_uncomputable == 0 and chronic_complete:
                weekly_avg = chronic_load / (WINDOW_CHRONIC_DAYS / 7)
                bucket["chronic_weekly_avg_au"] = _round(weekly_avg, "0.01")
                bucket["acwr"] = _round(acute_load / weekly_avg, "0.01")
                bucket["acwr_status"] = _acwr_status(bucket["acwr"])
            else:
                if chronic_load <= 0:
                    bucket["reason_codes"].append("ZERO_CHRONIC_LOAD")
                if acute_uncomputable:
                    bucket["reason_codes"].append("INCOMPLETE_LOAD_COVERAGE")
            bucket["reason_codes"] = sorted(set(bucket["reason_codes"]))

    def _change(self, weeks: list[dict]) -> dict:
        complete = [
            item
            for item in weeks
            if not item["partial"] and item["uncomputable_count"] == 0 and item["load_au"] is not None
        ]
        result = {
            "reference_week_start_local": None,
            "week_over_week_pct": None,
            "four_week_block_pct": None,
            "reason_codes": [],
        }
        if len(complete) < 2:
            result["reason_codes"].append("NO_COMPLETE_WEEK")
            return result
        latest = complete[-1]
        previous = complete[-2]
        result["reference_week_start_local"] = latest["week_start_local"]
        if previous["load_au"] <= 0:
            result["reason_codes"].append("PREVIOUS_WEEK_ZERO")
        else:
            result["week_over_week_pct"] = _round(
                (latest["load_au"] - previous["load_au"]) / previous["load_au"] * 100, "0.1"
            )
        if len(complete) >= 8:
            last_four = sum(item["load_au"] for item in complete[-4:])
            previous_four = sum(item["load_au"] for item in complete[-8:-4])
            if previous_four > 0:
                result["four_week_block_pct"] = _round(
                    (last_four - previous_four) / previous_four * 100, "0.1"
                )
            else:
                result["reason_codes"].append("PREVIOUS_BLOCK_ZERO")
        else:
            result["reason_codes"].append("INSUFFICIENT_COMPLETE_WEEKS")
        result["reason_codes"] = sorted(set(result["reason_codes"]))
        return result

    def _summary(
        self,
        rows: list[_ActivityLoad],
        *,
        profile_ready: bool,
        missing_reason: str | None,
        earliest_any: datetime | None,
        load_history_start: datetime | None,
    ) -> dict:
        computable = [row for row in rows if row.load.load_au is not None]
        stream_count = sum(1 for row in rows if row.load.method == "stream_zone_trimp")
        approx_count = sum(1 for row in rows if row.load.method == "avg_hr_zone_trimp")
        uncomputable = len(rows) - len(computable)
        total = sum((row.load.load_au or 0.0) for row in rows)
        if rows and not computable:
            total_value = None
        elif not rows:
            total_value = 0.0
        else:
            total_value = _round(total, "0.01")
        return {
            "activity_count": len(rows),
            "computable_count": len(computable),
            "stream_measured_count": stream_count,
            "avg_estimate_count": approx_count,
            "uncomputable_count": uncomputable,
            "total_load_au": total_value,
            "coverage_ratio": _round(len(computable) / len(rows), "0.0001") if rows else 0.0,
            "load_complete": bool(rows) and uncomputable == 0,
            "profile_ready": profile_ready,
            "missing_reason": missing_reason,
            "history_start": _iso_utc(earliest_any) if earliest_any else None,
            "load_history_start": _iso_utc(load_history_start) if load_history_start else None,
        }

    def _items(self, rows: list[_ActivityLoad]) -> list[dict]:
        latest = sorted(rows, key=lambda row: (row.started_at_utc, row.activity.id), reverse=True)
        return [
            {
                "activity_id": row.activity.id,
                "activity_type": row.activity.activity_type,
                "started_at": _iso_utc(row.started_at_utc),
                "duration_s": row.activity.duration_s,
                "avg_hr": row.activity.avg_hr,
                "load_au": row.load.load_au,
                "method": row.load.method,
                "precision": row.load.precision,
                "hr_source": row.load.hr_source,
                "stream_coverage": row.load.stream_coverage,
                "zone_seconds": row.load.zone_seconds,
                "below_zone_seconds": row.load.below_zone_seconds,
                "max_zone": row.load.max_zone,
                "stream_avg_hr": row.load.stream_avg_hr,
                "reason_codes": list(row.load.reason_codes),
            }
            for row in latest[:MAX_ACTIVITY_ITEMS]
        ]


def _window_load(
    rows: list[_ActivityLoad], start: datetime, end: datetime
) -> tuple[float, int, int]:
    total = 0.0
    count = 0
    uncomputable = 0
    for row in rows:
        if start <= row.started_at_utc < end:
            count += 1
            if row.load.load_au is None:
                uncomputable += 1
            else:
                total += row.load.load_au
    return total, count, uncomputable


_service: TrainingLoadAnalysisService | None = None


def get_training_load_service() -> TrainingLoadAnalysisService:
    global _service
    if _service is None:
        _service = TrainingLoadAnalysisService()
    return _service


__all__ = [
    "ALGORITHM_VERSION",
    "LOAD_MODEL",
    "TrainingLoadAnalysisService",
    "get_training_load_service",
]
