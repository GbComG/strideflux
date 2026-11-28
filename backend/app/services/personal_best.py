"""个人最佳（Personal Best）统计服务。

口径（PB v1，距离定义沿用 D-30：5K / 10K / 半马 / 全马）：

- 只使用本人、未软删、默认排除模拟数据的跑步活动；时间口径为活动总时长
  ``duration_s``（elapsed），不使用移动时长。
- 只有“实测”成绩才写入 ``best``，且分两级：
  1. ``activity_total``：活动总距离覆盖标准距离，超出量 ≤ max(10 m, 0.1%)；
  2. ``lap_segment``：连续分段累计距离覆盖标准距离，超出量 ≤ max(5 m, 0.05%)。
     分段必须按 lap_index 连续、且分段距离合计与活动总距离相差 ≤ max(30 m, 2%)，
     否则视为分段不完整，不参与计算。
  超出量 ≤ 1 m 记为 ``exact``，否则记为 ``measured``，并如实回传 ``overshoot_m``。
- 任何跑步活动（距离 ≥ 标准距离）都可以给出“按活动平均速度折算”的参考值，
  单独放在 ``best_estimate``，``basis=average_pace_scaled``、``precision=estimate``；
  估算值不参与 ``best`` 的排序，也不得当作 PB 展示。
- 没有任何实测成绩、也没有可折算活动时返回 ``no_data``，不补零、不伪造。

所有数据来自活动摘要或 activity_laps，不读取逐秒采样；采样中没有累计距离流，
因此不做“最佳分段巡航”推算（见交付记录中的能力边界）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.errors import ValidationAppError
from app.repository.analysis import (
    PbActivityProjection,
    PbLapProjection,
    list_pb_activities,
    list_pb_laps,
)
from app.services.analysis import (
    RUNNING_ACTIVITY_TYPES,
    _iso_utc,
    _parse_dt,
    _resolve_period,
    _resolve_timezone,
)

PB_DISTANCES: tuple[tuple[str, str, Decimal], ...] = (
    ("5k", "5K", Decimal("5000")),
    ("10k", "10K", Decimal("10000")),
    ("half", "半程马拉松", Decimal("21097.5")),
    ("full", "全程马拉松", Decimal("42195")),
)
DISTANCE_DEF_VERSION = "pb-distance-v1"
ALGORITHM_VERSION = "pb-v1"
METRIC_REF = "02 §9"
EXACT_THRESHOLD_M = Decimal("1.0")
ACTIVITY_TOLERANCE_RATIO = Decimal("0.001")
ACTIVITY_TOLERANCE_MIN_M = Decimal("10")
LAP_TOLERANCE_RATIO = Decimal("0.0005")
LAP_TOLERANCE_MIN_M = Decimal("5")
LAP_COVERAGE_RATIO = Decimal("0.02")
LAP_COVERAGE_MIN_M = Decimal("30")

_TOLERANCE_POLICY = {
    "activity_total": "活动总距离 ≥ 标准距离，超出 ≤ max(10 m, 0.1%)；时间取活动总时长",
    "lap_segment": "连续分段累计距离 ≥ 标准距离，超出 ≤ max(5 m, 0.05%)；分段合计须覆盖活动总距离的 98% 或差额 ≤ 30 m",
    "exact_threshold_m": 1.0,
    "estimate": "time_s = 活动总时长 × 标准距离 ÷ 活动距离；不参与 PB 排名",
}


def _distance_tolerances(distance: Decimal) -> tuple[Decimal, Decimal]:
    activity_tolerance = max(ACTIVITY_TOLERANCE_MIN_M, distance * ACTIVITY_TOLERANCE_RATIO)
    lap_tolerance = max(LAP_TOLERANCE_MIN_M, distance * LAP_TOLERANCE_RATIO)
    return activity_tolerance, lap_tolerance


def _seconds(value: Decimal | int) -> float:
    return float(Decimal(value).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _round2(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _precision(overshoot: Decimal) -> str:
    return "exact" if overshoot <= EXACT_THRESHOLD_M else "measured"


@dataclass(frozen=True, slots=True)
class _Candidate:
    time_s: Decimal
    overshoot_m: Decimal
    activity: PbActivityProjection
    basis: str
    covered_distance_m: Decimal
    lap_index_start: int | None
    lap_index_end: int | None
    tolerance_m: Decimal

    @property
    def sort_key(self) -> tuple:
        return (
            self.time_s,
            abs(self.overshoot_m),
            self.activity.started_at,
            self.activity.id,
            self.lap_index_start or 0,
        )


def _record(candidate: _Candidate, distance: Decimal) -> dict:
    return {
        "basis": candidate.basis,
        "precision": (
            "estimate" if candidate.basis == "average_pace_scaled" else _precision(candidate.overshoot_m)
        ),
        "time_s": _seconds(candidate.time_s),
        "pace_s_per_km": _round2(candidate.time_s * Decimal(1000) / distance),
        "activity_id": candidate.activity.id,
        "activity_type": candidate.activity.activity_type,
        "started_at": _iso_utc(candidate.activity.started_at.replace(tzinfo=UTC)),
        "activity_distance_m": _round2(candidate.activity.distance_m),
        "activity_duration_s": candidate.activity.duration_s,
        "covered_distance_m": _round2(candidate.covered_distance_m),
        "overshoot_m": _round2(candidate.overshoot_m),
        "lap_index_start": candidate.lap_index_start,
        "lap_index_end": candidate.lap_index_end,
        "tolerance_m": _round2(candidate.tolerance_m),
        "duration_source": "elapsed",
    }


def _lap_coverage_ok(activity: PbActivityProjection, laps: list[PbLapProjection]) -> bool:
    if len(laps) < 2:
        return False
    total = sum((lap.distance_m for lap in laps), Decimal("0"))
    if total <= 0:
        return False
    allowed = max(LAP_COVERAGE_MIN_M, activity.distance_m * LAP_COVERAGE_RATIO)
    return abs(total - activity.distance_m) <= allowed


def _lap_candidates(
    activity: PbActivityProjection,
    laps: list[PbLapProjection],
    distance: Decimal,
    tolerance: Decimal,
) -> list[_Candidate]:
    """在连续分段上做双指针扫描，返回覆盖标准距离且超出量最小的窗口。"""
    prefix_distance = [Decimal("0")]
    prefix_duration = [0]
    for lap in laps:
        prefix_distance.append(prefix_distance[-1] + lap.distance_m)
        prefix_duration.append(prefix_duration[-1] + lap.duration_s)

    candidates: list[_Candidate] = []
    start = 0
    count = len(laps)
    for end in range(1, count + 1):
        while start < end and prefix_distance[end] - prefix_distance[start] >= distance:
            start += 1
        begin = start - 1
        if begin < 0:
            continue
        covered = prefix_distance[end] - prefix_distance[begin]
        if covered < distance:
            continue
        overshoot = covered - distance
        if overshoot > tolerance:
            continue
        candidates.append(
            _Candidate(
                time_s=Decimal(prefix_duration[end] - prefix_duration[begin]),
                overshoot_m=overshoot,
                activity=activity,
                basis="lap_segment",
                covered_distance_m=covered,
                lap_index_start=laps[begin].lap_index,
                lap_index_end=laps[end - 1].lap_index,
                tolerance_m=tolerance,
            )
        )
    return candidates


def _estimate_candidate(
    activity: PbActivityProjection, distance: Decimal
) -> _Candidate | None:
    if activity.distance_m <= 0 or activity.duration_s <= 0:
        return None
    if activity.distance_m < distance:
        return None
    time_s = Decimal(activity.duration_s) * distance / activity.distance_m
    return _Candidate(
        time_s=time_s,
        overshoot_m=Decimal("0"),
        activity=activity,
        basis="average_pace_scaled",
        covered_distance_m=distance,
        lap_index_start=None,
        lap_index_end=None,
        tolerance_m=Decimal("0"),
    )


class PersonalBestService:
    """个人最佳的唯一计算入口：API 与后续 Agent 工具都调用这里。"""

    def personal_best(
        self,
        user_id: int,
        db: Session,
        *,
        scope: str = "all",
        range_key: str = "year",
        start: datetime | str | None = None,
        end: datetime | str | None = None,
        as_of: datetime | str | None = None,
        include_simulated: bool = False,
    ) -> dict:
        if scope not in {"all", "range"}:
            raise ValidationAppError(f"不支持的 scope：{scope}")
        if scope == "all" and (start is not None or end is not None):
            raise ValidationAppError("scope=all 不接受 start/end；需要区间统计请使用 scope=range")

        timezone_name = _resolve_timezone(user_id, db)
        tz = ZoneInfo(timezone_name)
        as_of_local = _parse_dt(as_of, "as_of") or datetime.now(UTC)
        as_of_utc = as_of_local.astimezone(UTC)

        if scope == "all":
            range_start = None
            range_end = as_of_utc
        else:
            period = _resolve_period(
                range_key=range_key, start=start, end=end, as_of=as_of, tz=tz
            )
            range_start = period.start_utc
            range_end = period.end_utc

        activities = list_pb_activities(
            user_id,
            db,
            start=range_start,
            end=range_end,
            activity_types=RUNNING_ACTIVITY_TYPES,
            include_simulated=include_simulated,
        )
        if scope == "all":
            if activities:
                range_start = activities[0].started_at.replace(tzinfo=UTC)
            else:
                range_start = as_of_utc

        laps = list_pb_laps(user_id, db, [activity.id for activity in activities])
        coverage_checked: dict[int, list[PbLapProjection]] = {}
        for activity in activities:
            activity_laps = laps.get(activity.id)
            if activity_laps and _lap_coverage_ok(activity, activity_laps):
                coverage_checked[activity.id] = activity_laps

        items = [
            self._distance_item(
                key=key,
                label=label,
                distance=distance,
                activities=activities,
                laps_by_activity=coverage_checked,
            )
            for key, label, distance in PB_DISTANCES
        ]

        return {
            "scope": scope,
            "range_start": _iso_utc(range_start),
            "range_end": _iso_utc(range_end),
            "timezone": timezone_name,
            "as_of": _iso_utc(as_of_utc),
            "includes_simulated": include_simulated,
            "activity_types": list(RUNNING_ACTIVITY_TYPES),
            "distance_def_version": DISTANCE_DEF_VERSION,
            "tolerance_policy": _TOLERANCE_POLICY,
            "items": items,
            "sample_size": len(activities),
            "metric_definition_ref": METRIC_REF,
            "algorithm_version": ALGORITHM_VERSION,
        }

    def _distance_item(
        self,
        *,
        key: str,
        label: str,
        distance: Decimal,
        activities: list[PbActivityProjection],
        laps_by_activity: dict[int, list[PbLapProjection]],
    ) -> dict:
        activity_tolerance, lap_tolerance = _distance_tolerances(distance)
        measured: list[_Candidate] = []
        estimates: list[_Candidate] = []

        for activity in activities:
            overshoot = activity.distance_m - distance
            if activity.duration_s > 0 and overshoot >= 0 and overshoot <= activity_tolerance:
                measured.append(
                    _Candidate(
                        time_s=Decimal(activity.duration_s),
                        overshoot_m=overshoot,
                        activity=activity,
                        basis="activity_total",
                        covered_distance_m=activity.distance_m,
                        lap_index_start=None,
                        lap_index_end=None,
                        tolerance_m=activity_tolerance,
                    )
                )
            estimate = _estimate_candidate(activity, distance)
            if estimate is not None:
                estimates.append(estimate)
            activity_laps = laps_by_activity.get(activity.id)
            if activity_laps:
                measured.extend(
                    _lap_candidates(activity, activity_laps, distance, lap_tolerance)
                )

        best = min(measured, key=lambda item: item.sort_key) if measured else None
        best_estimate = min(estimates, key=lambda item: item.sort_key) if estimates else None

        if best is not None:
            status = "available"
            reasons: list[str] = []
        elif best_estimate is not None:
            status = "estimated_only"
            reasons = ["NO_MEASURED_RESULT"]
        else:
            status = "no_data"
            reasons = ["NO_DATA"]

        return {
            "distance_key": key,
            "label": label,
            "distance_m": float(distance),
            "status": status,
            "best": _record(best, distance) if best is not None else None,
            "best_estimate": _record(best_estimate, distance) if best_estimate is not None else None,
            "measured_candidates": len(measured),
            "estimate_candidates": len(estimates),
            "activity_tolerance_m": _round2(activity_tolerance),
            "lap_tolerance_m": _round2(lap_tolerance),
            "reason_codes": reasons,
        }


_service: PersonalBestService | None = None


def get_personal_best_service() -> PersonalBestService:
    global _service
    if _service is None:
        _service = PersonalBestService()
    return _service


__all__ = [
    "ALGORITHM_VERSION",
    "DISTANCE_DEF_VERSION",
    "PB_DISTANCES",
    "PersonalBestService",
    "get_personal_best_service",
]
