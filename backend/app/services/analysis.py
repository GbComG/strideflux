"""B1 共享运动统计服务。

唯一计算入口：HTTP API 与 Agent Tool 都只调用本服务，不各自实现公式。
本服务只读取活动摘要投影（不读 stream/lap/FIT），在服务端按用户 IANA 时区
确定自然周期，转换为 UTC 半开区间 [start, end) 后查询。平均心率按活动总
耗时加权，心率摘要仅接受 30–240 bpm（含边界）；覆盖率是活动级摘要覆盖率，
不是采样级覆盖率。
"""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, ValidationAppError
from app.core.hr import is_valid_hr_bpm
from app.models.activity import Activity
from app.repository import users as users_repo
from app.repository.analysis import ActivityProjection, list_activity_projections
from app.services.hr_zones import (
    can_compute_hr_zones,
    compute_hr_zones,
    missing_baseline_reason,
    zone_model,
    zone_of,
)

DEFAULT_TIMEZONE = "Asia/Shanghai"
RUNNING_ACTIVITY_TYPES = ("running", "trail_running", "treadmill_running")
RANGE_KEYS = frozenset({"7d", "30d", "90d", "week", "month", "year", "custom"})
GROUP_KEYS = frozenset({"day", "week", "month", "year"})
MAX_PERIOD_DAYS = 3660
MAX_BUCKETS = 400
ALGORITHM_VERSION = "b1-v2"
METRIC_REF = "02 §9"
_TREND_METRICS = {
    "distance": ("total_distance_m", "activity_count", "sum", "m"),
    "pace": ("avg_pace_s_per_km", "pace_valid_count", "weighted", "s_per_km"),
    "hr": ("avg_hr_exact", "hr_valid_count", "duration_weighted", "bpm"),
}


@dataclass(frozen=True, slots=True)
class _Period:
    key: str
    start_utc: datetime
    end_utc: datetime
    start_local: datetime
    end_local: datetime
    as_of_utc: datetime
    as_of_local: datetime
    partial: bool


@dataclass
class _Aggregate:
    count: int = 0
    total_distance: Decimal = Decimal("0")
    total_effective_duration: int = 0
    total_elapsed_duration: int = 0
    moving_used_count: int = 0
    fallback_count: int = 0
    pace_numerator_s: int = 0
    pace_denominator_m: Decimal = Decimal("0")
    pace_valid_count: int = 0
    hr_weighted_bpm_s: Decimal = Decimal("0")
    hr_duration_s: int = 0
    hr_valid_count: int = 0

    def add(self, row: ActivityProjection) -> None:
        self.count += 1
        self.total_distance += row.distance_m
        effective = (
            row.moving_duration_s if row.moving_duration_s is not None else row.duration_s
        )
        self.total_effective_duration += effective
        self.total_elapsed_duration += row.duration_s
        if row.moving_duration_s is not None:
            self.moving_used_count += 1
        else:
            self.fallback_count += 1

        if row.duration_s > 0 and row.distance_m > 0:
            self.pace_numerator_s += row.duration_s
            self.pace_denominator_m += row.distance_m
            self.pace_valid_count += 1

        if is_valid_hr_bpm(row.avg_hr) and row.duration_s > 0:
            # 心率摘要统一按活动总耗时加权；移动时长只用于训练时长指标。
            self.hr_weighted_bpm_s += Decimal(row.avg_hr) * Decimal(row.duration_s)
            self.hr_duration_s += row.duration_s
            self.hr_valid_count += 1


def _parse_dt(value: datetime | str | None, field: str) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValidationAppError(f"{field} 必须是 ISO8601 时间") from exc
    if dt.tzinfo is None:
        raise ValidationAppError(f"{field} 必须带时区（例如 +08:00 或 Z）")
    return dt


def _resolve_timezone(user_id: int, db: Session) -> str:
    profile = users_repo.get_profile(user_id, db)
    configured = (profile.timezone if profile is not None else "") or DEFAULT_TIMEZONE
    try:
        ZoneInfo(configured)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValidationAppError(f"用户时区配置无效：{configured}") from exc
    return configured


def resolve_user_timezone(user_id: int, db: Session) -> str:
    """公开的用户业务时区入口；复用 Profile 配置与同一套校验。"""
    return _resolve_timezone(user_id, db)


def _midnight(day: date, tz: ZoneInfo) -> datetime:
    """按本地日期构造午夜；zoneinfo 会按该日期选择正确偏移（含 DST）。"""
    return datetime.combine(day, time.min, tzinfo=tz)


def _month_bounds(day: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    first = date(day.year, day.month, 1)
    if day.month == 12:
        next_first = date(day.year + 1, 1, 1)
    else:
        next_first = date(day.year, day.month + 1, 1)
    return _midnight(first, tz), _midnight(next_first, tz)


def _year_bounds(day: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    return _midnight(date(day.year, 1, 1), tz), _midnight(date(day.year + 1, 1, 1), tz)


def _resolve_period(
    *,
    range_key: str,
    start: datetime | str | None,
    end: datetime | str | None,
    as_of: datetime | str | None,
    tz: ZoneInfo,
) -> _Period:
    if range_key not in RANGE_KEYS:
        raise ValidationAppError(f"不支持的 range：{range_key}")
    start_dt = _parse_dt(start, "start")
    end_dt = _parse_dt(end, "end")
    as_of_dt = _parse_dt(as_of, "as_of") or datetime.now(UTC)

    if (start_dt is None) != (end_dt is None):
        raise ValidationAppError("自定义周期必须同时提供 start 和 end")
    if start_dt is not None:
        if range_key != "custom":
            raise ValidationAppError("提供 start/end 时必须使用 range=custom")
        if end_dt <= start_dt:
            raise ValidationAppError("end 必须晚于 start")
        start_utc = start_dt.astimezone(UTC)
        end_utc = end_dt.astimezone(UTC)
        if (end_utc - start_utc).days > MAX_PERIOD_DAYS:
            raise ValidationAppError(f"自定义周期不得超过 {MAX_PERIOD_DAYS} 天")
        return _Period(
            key="custom",
            start_utc=start_utc,
            end_utc=end_utc,
            start_local=start_dt.astimezone(tz),
            end_local=end_dt.astimezone(tz),
            as_of_utc=as_of_dt.astimezone(UTC),
            as_of_local=as_of_dt.astimezone(tz),
            partial=False,
        )

    if range_key == "custom":
        raise ValidationAppError("range=custom 时必须提供 start 和 end")

    as_of_local = as_of_dt.astimezone(tz)
    local_day = as_of_local.date()

    if range_key in {"7d", "30d", "90d"}:
        days = int(range_key[:-1])
        start_local = _midnight(local_day - timedelta(days=days - 1), tz)
        end_local = as_of_local
        if end_local <= start_local:
            raise ValidationAppError("统计周期为空")
        return _Period(
            key=range_key,
            start_utc=start_local.astimezone(UTC),
            end_utc=end_local.astimezone(UTC),
            start_local=start_local,
            end_local=end_local,
            as_of_utc=as_of_dt.astimezone(UTC),
            as_of_local=as_of_local,
            partial=True,
        )

    if range_key == "week":
        monday = local_day - timedelta(days=local_day.weekday())
        start_local = _midnight(monday, tz)
        natural_end = _midnight(monday + timedelta(days=7), tz)
    elif range_key == "month":
        start_local, natural_end = _month_bounds(local_day, tz)
    else:  # year
        start_local, natural_end = _year_bounds(local_day, tz)

    end_local = min(as_of_local, natural_end)
    if end_local <= start_local:
        raise ValidationAppError("统计周期为空")
    return _Period(
        key=range_key,
        start_utc=start_local.astimezone(UTC),
        end_utc=end_local.astimezone(UTC),
        start_local=start_local,
        end_local=end_local,
        as_of_utc=as_of_dt.astimezone(UTC),
        as_of_local=as_of_local,
        partial=end_local < natural_end,
    )


def _iso_utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _utc_naive(value: datetime) -> datetime:
    """库内时间戳统一存 UTC naive（与 repository 约定一致）。"""
    return value.astimezone(UTC).replace(tzinfo=None)


def _round_float(value: Decimal, places: str) -> float:
    return float(value.quantize(Decimal(places), rounding=ROUND_HALF_UP))


def _metric_status(agg: _Aggregate) -> tuple[dict[str, str], list[str], str]:
    if agg.count == 0:
        return (
            {
                "distance": "no_activities",
                "activity_count": "no_activities",
                "duration": "no_activities",
                "pace": "no_activities",
                "hr": "no_activities",
            },
            ["NO_ACTIVITIES"],
            "no_activities",
        )

    reasons: list[str] = []
    statuses: dict[str, str] = {
        "distance": "available",
        "activity_count": "available",
        "duration": "available",
    }
    if agg.pace_valid_count == agg.count:
        statuses["pace"] = "available"
    elif agg.pace_valid_count == 0:
        statuses["pace"] = "no_data"
        reasons.append("PACE_MISSING")
    else:
        statuses["pace"] = "partial"
        reasons.append("PACE_PARTIAL")

    if agg.total_elapsed_duration <= 0:
        statuses["hr"] = "no_valid_duration"
        reasons.append("NO_VALID_DURATION")
    elif agg.hr_valid_count == 0:
        statuses["hr"] = "no_data"
        reasons.append("HR_MISSING")
    elif agg.hr_valid_count < agg.count:
        statuses["hr"] = "partial"
        reasons.append("HR_PARTIAL_COVERAGE")
    else:
        statuses["hr"] = "available"

    overall = "available" if all(v == "available" for v in statuses.values()) else "partial"
    return statuses, reasons, overall


def _aggregate_to_dict(
    agg: _Aggregate,
    *,
    period: _Period,
    timezone_name: str,
    include_simulated: bool,
) -> dict:
    statuses, reasons, overall = _metric_status(agg)
    distance = _round_float(agg.total_distance, "0.01")
    pace = (
        _round_float(Decimal(1000) * Decimal(agg.pace_numerator_s) / agg.pace_denominator_m, "0.01")
        if agg.pace_valid_count > 0 and agg.pace_denominator_m > 0
        else None
    )
    avg_hr_exact = (
        _round_float(agg.hr_weighted_bpm_s / Decimal(agg.hr_duration_s), "0.01")
        if agg.hr_valid_count > 0 and agg.hr_duration_s > 0
        else None
    )
    avg_hr_int = (
        int((agg.hr_weighted_bpm_s / Decimal(agg.hr_duration_s)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        if agg.hr_valid_count > 0 and agg.hr_duration_s > 0
        else None
    )
    hr_coverage = (
        _round_float(Decimal(agg.hr_duration_s) / Decimal(agg.total_elapsed_duration), "0.0001")
        if agg.count > 0 and agg.total_elapsed_duration > 0
        else None
    )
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
        "total_distance_m": distance,
        "activity_count": agg.count,
        "sample_size": agg.count,
        "total_duration_s": agg.total_effective_duration,
        "total_elapsed_s": agg.total_elapsed_duration,
        "duration_used_moving_count": agg.moving_used_count,
        "duration_fallback_count": agg.fallback_count,
        "avg_pace_s_per_km": pace,
        "avg_pace_method": "weighted",
        "pace_valid_count": agg.pace_valid_count,
        "avg_hr": avg_hr_int,
        "avg_hr_exact": avg_hr_exact,
        "hr_valid_count": agg.hr_valid_count,
        "hr_valid_duration_s": agg.hr_duration_s,
        "hr_coverage": hr_coverage,
        "includes_simulated": include_simulated,
        "activity_types": list(RUNNING_ACTIVITY_TYPES),
        "metric_status": statuses,
        "reason_codes": reasons,
        "status": overall,
        "metric_definition_ref": METRIC_REF,
        "algorithm_version": ALGORITHM_VERSION,
    }


def _bucket_label_and_bounds(local_dt: datetime, tz: ZoneInfo, group_by: str) -> tuple[str, datetime, datetime]:
    day = local_dt.date()
    if group_by == "day":
        return day.isoformat(), _midnight(day, tz), _midnight(day + timedelta(days=1), tz)
    if group_by == "week":
        monday = day - timedelta(days=day.weekday())
        iso = monday.isocalendar()
        label = f"{iso.year}-W{iso.week:02d}"
        return label, _midnight(monday, tz), _midnight(monday + timedelta(days=7), tz)
    if group_by == "month":
        start, end = _month_bounds(day, tz)
        return f"{day.year:04d}-{day.month:02d}", start, end
    start, end = _year_bounds(day, tz)
    return f"{day.year:04d}", start, end


class AnalysisService:
    """共享统计服务：API 与 Tool 的唯一业务计算入口。"""

    def summary(
        self,
        user_id: int,
        db: Session,
        *,
        range_key: str = "30d",
        start: datetime | str | None = None,
        end: datetime | str | None = None,
        as_of: datetime | str | None = None,
        include_simulated: bool = False,
        activity_types: tuple[str, ...] = RUNNING_ACTIVITY_TYPES,
        limit: int | None = None,
    ) -> dict:
        """区间汇总。

        ``limit`` 只用于“最近 N 次”口径：在解析后的区间内按 start 时间取最后 N 条
        再交给同一 ``_Aggregate`` 聚合；不改变既有无 limit 调用（API/工具）的结果。
        """
        if limit is not None and (type(limit) is not int or not 0 < limit <= 500):
            raise ValidationAppError("limit 必须是 1–500 的整数")
        timezone_name = _resolve_timezone(user_id, db)
        period = _resolve_period(
            range_key=range_key, start=start, end=end, as_of=as_of, tz=ZoneInfo(timezone_name)
        )
        rows = list_activity_projections(
            user_id,
            db,
            start=period.start_utc,
            end=period.end_utc,
            activity_types=tuple(activity_types),
            include_simulated=include_simulated,
        )
        if limit is not None:
            rows = rows[-limit:]
        agg = _Aggregate()
        for row in rows:
            agg.add(row)
        result = _aggregate_to_dict(
            agg, period=period, timezone_name=timezone_name, include_simulated=include_simulated
        )
        if limit is not None:
            result["applied_activity_limit"] = limit
        return result

    def volume(
        self,
        user_id: int,
        db: Session,
        *,
        range_key: str = "30d",
        start: datetime | str | None = None,
        end: datetime | str | None = None,
        as_of: datetime | str | None = None,
        include_simulated: bool = False,
        group_by: str = "week",
        activity_types: tuple[str, ...] = RUNNING_ACTIVITY_TYPES,
    ) -> dict:
        if group_by not in GROUP_KEYS:
            raise ValidationAppError(f"不支持的 group_by：{group_by}")
        timezone_name = _resolve_timezone(user_id, db)
        tz = ZoneInfo(timezone_name)
        period = _resolve_period(
            range_key=range_key, start=start, end=end, as_of=as_of, tz=tz
        )
        rows = list_activity_projections(
            user_id,
            db,
            start=period.start_utc,
            end=period.end_utc,
            activity_types=tuple(activity_types),
            include_simulated=include_simulated,
        )

        groups: dict[str, tuple[datetime, datetime, _Aggregate]] = {}
        for row in rows:
            local_dt = row.started_at.replace(tzinfo=UTC).astimezone(tz)
            label, bucket_start, bucket_end = _bucket_label_and_bounds(local_dt, tz, group_by)
            if label not in groups:
                if len(groups) >= MAX_BUCKETS:
                    raise ValidationAppError(f"分桶数量超过安全上限 {MAX_BUCKETS}，请使用更粗粒度")
                groups[label] = (bucket_start, bucket_end, _Aggregate())
            groups[label][2].add(row)

        buckets = []
        for label, (bucket_start, bucket_end, agg) in sorted(
            groups.items(), key=lambda item: item[1][0]
        ):
            statuses, _reasons, overall = _metric_status(agg)
            buckets.append(
                {
                    "bucket": label,
                    "bucket_start": _iso_utc(bucket_start),
                    "bucket_end": _iso_utc(bucket_end),
                    "total_distance_m": _round_float(agg.total_distance, "0.01"),
                    "activity_count": agg.count,
                    "total_duration_s": agg.total_effective_duration,
                    "total_elapsed_s": agg.total_elapsed_duration,
                    "avg_pace_s_per_km": (
                        _round_float(
                            Decimal(1000) * Decimal(agg.pace_numerator_s) / agg.pace_denominator_m,
                            "0.01",
                        )
                        if agg.pace_valid_count > 0 and agg.pace_denominator_m > 0
                        else None
                    ),
                    "avg_hr": (
                        int(
                            (agg.hr_weighted_bpm_s / Decimal(agg.hr_duration_s)).quantize(
                                Decimal("1"), rounding=ROUND_HALF_UP
                            )
                        )
                        if agg.hr_valid_count > 0 and agg.hr_duration_s > 0
                        else None
                    ),
                    "avg_hr_exact": (
                        _round_float(agg.hr_weighted_bpm_s / Decimal(agg.hr_duration_s), "0.01")
                        if agg.hr_valid_count > 0 and agg.hr_duration_s > 0
                        else None
                    ),
                    "hr_coverage": (
                        _round_float(
                            Decimal(agg.hr_duration_s) / Decimal(agg.total_elapsed_duration),
                            "0.0001",
                        )
                        if agg.count > 0 and agg.total_elapsed_duration > 0
                        else None
                    ),
                    "status": overall,
                }
            )

        return {
            "range": period.key,
            "range_start": _iso_utc(period.start_utc),
            "range_end": _iso_utc(period.end_utc),
            "range_start_local": period.start_local.isoformat(),
            "range_end_local": period.end_local.isoformat(),
            "timezone": timezone_name,
            "as_of": _iso_utc(period.as_of_utc),
            "group_by": group_by,
            "partial_period": period.partial,
            "buckets": buckets,
            "sample_size": sum(agg.count for _, _, agg in groups.values()),
            "includes_simulated": include_simulated,
            "activity_types": list(RUNNING_ACTIVITY_TYPES),
            "metric_definition_ref": METRIC_REF,
            "algorithm_version": ALGORITHM_VERSION,
        }

    # ------------------------------------------------------------------
    # Phase 2 序列视角：配速 / 心率 / 心率区间 / 训练结构
    # 全部复用 summary/volume 的周期解析与投影口径，保证与首页数字同源。
    # ------------------------------------------------------------------

    def distance_distribution(
        self, user_id: int, db: Session, *, range_key: str, start: datetime | None,
        end: datetime | None, as_of: datetime | None, include_simulated: bool,
    ) -> dict:
        timezone_name = _resolve_timezone(user_id, db)
        period = _resolve_period(
            range_key=range_key, start=start, end=end, as_of=as_of, tz=ZoneInfo(timezone_name),
        )
        try:
            rows = list_activity_projections(
                user_id, db, start=period.start_utc, end=period.end_utc,
                activity_types=RUNNING_ACTIVITY_TYPES, include_simulated=include_simulated,
            )
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc
        bounds = (5000, 10000, 21097.5, 42195)
        decimal_bounds = tuple(Decimal(str(value)) for value in bounds)
        counts = [0] * (len(bounds) + 1)
        distances = [Decimal(0)] * len(counts)
        for row in rows:
            if row.distance_m <= 0:
                continue
            i = bisect_left(decimal_bounds, row.distance_m)
            counts[i] += 1
            distances[i] += row.distance_m
        return {
            "timezone": timezone_name, "sample_size": len(rows),
            "includes_simulated": include_simulated, "valid_count": sum(counts),
            "range_start": _iso_utc(period.start_utc), "range_end": _iso_utc(period.end_utc),
            "bucket_def_version": "run-distance-v1",
            "buckets": [{
                "lower_m": lower, "upper_m": upper, "activity_count": count,
                "total_distance_m": _round_float(distance, "0.01"),
            } for lower, upper, count, distance in zip(
                (0, *bounds), (*bounds, None), counts, distances, strict=True,
            )] if any(counts) else [],
        }

    def frequency(
        self, user_id: int, db: Session, *, range_key: str,
        start: datetime | None, end: datetime | None, as_of: datetime | None,
        group_by: str, activity_type: str | None, include_simulated: bool,
    ) -> dict:
        timezone_name = _resolve_timezone(user_id, db)
        tz = ZoneInfo(timezone_name)
        try:
            period = _resolve_period(range_key=range_key, start=start, end=end, as_of=as_of, tz=tz)
            rows = list_activity_projections(
                user_id, db, start=period.start_utc, end=period.end_utc,
                activity_types=(activity_type,) if activity_type else None,
                include_simulated=include_simulated,
            )
            last_date = (period.end_utc - timedelta(microseconds=1)).astimezone(tz).date()
            day = period.start_local.date()
            daily: dict[date, Counter[str]] = defaultdict(Counter)
            for row in rows:
                local_date = row.started_at.replace(tzinfo=UTC).astimezone(tz).date()
                daily[local_date][row.activity_type] += 1
            days = []
            buckets: dict[str, dict] = {}
            while day <= last_date:
                local_start = _midnight(day, tz)
                local_end = _midnight(day + timedelta(days=1), tz)
                left = max(local_start.astimezone(UTC), period.start_utc)
                right = min(local_end.astimezone(UTC), period.end_utc)
                # A civil date can be skipped on a time zone's date-line transition.
                if left < right:
                    counts = daily.get(day, Counter())
                    count = counts.total()
                    days.append({
                        "date": day, "start": _iso_utc(left), "end": _iso_utc(right),
                        "activity_count": count, "activity_types": dict(sorted(counts.items())),
                    })
                    if count:
                        label, _, _ = _bucket_label_and_bounds(local_start, tz, group_by)
                        bucket = buckets.setdefault(label, {"bucket": label, "activity_count": 0, "active_days": 0})
                        bucket["activity_count"] += count
                        bucket["active_days"] += 1
                day += timedelta(days=1)
        except (ValueError, OverflowError) as exc:
            raise ValidationAppError(str(exc)) from exc
        return {
            "timezone": timezone_name, "range_start": _iso_utc(period.start_utc),
            "range_end": _iso_utc(period.end_utc), "group_by": group_by,
            "includes_simulated": include_simulated, "activity_type": activity_type,
            "activity_count": len(rows), "active_days": len(daily),
            "days": days, "buckets": list(buckets.values()),
        }

    def pace_hr(
        self, user_id: int, db: Session, *, range_key: str, start: datetime | None,
        end: datetime | None, as_of: datetime | None, include_simulated: bool,
    ) -> dict:
        timezone_name = _resolve_timezone(user_id, db)
        period = _resolve_period(range_key=range_key, start=start, end=end, as_of=as_of, tz=ZoneInfo(timezone_name))
        try:
            rows = list_activity_projections(
                user_id, db, start=period.start_utc, end=period.end_utc,
                activity_types=RUNNING_ACTIVITY_TYPES, include_simulated=include_simulated,
            )
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc
        points = []
        for row in rows:
            if not (is_valid_hr_bpm(row.avg_hr) and row.duration_s > 0 and row.distance_m > 0):
                continue
            points.append({
                "activity_id": row.id, "activity_type": row.activity_type,
                "started_at": _iso_utc(row.started_at.replace(tzinfo=UTC)),
                "pace_s_per_km": _round_float(Decimal(1000) * row.duration_s / row.distance_m, "0.01"),
                "avg_hr": row.avg_hr,
            })
            if len(points) > 2000:
                raise ValidationAppError("心率与配速散点超过 2000 个，请缩短统计范围")
        return {
            "range_start": _iso_utc(period.start_utc), "range_end": _iso_utc(period.end_utc),
            "timezone": timezone_name, "includes_simulated": include_simulated,
            "sample_size": len(rows), "points": points, "metric_definition_ref": METRIC_REF,
            "algorithm_version": ALGORITHM_VERSION,
        }

    def trend(
        self, user_id: int, db: Session, *, window_weeks: int, metric: str,
        range_key: str, start: datetime | None, end: datetime | None,
        as_of: datetime | None, include_simulated: bool,
    ) -> dict:
        timezone_name = _resolve_timezone(user_id, db)
        tz = ZoneInfo(timezone_name)
        try:
            period = _resolve_period(range_key=range_key, start=start, end=end, as_of=as_of, tz=tz)
            _, _, first_monday = _bucket_label_and_bounds(period.start_local, tz, "week")
            first_end = min(first_monday, period.end_local)
            earliest = first_end - timedelta(weeks=window_weeks)
            rows = list_activity_projections(
                user_id, db, start=min(earliest, period.start_local), end=period.end_utc,
                activity_types=RUNNING_ACTIVITY_TYPES, include_simulated=include_simulated,
            )
        except (ValueError, OverflowError) as exc:
            raise ValidationAppError(str(exc)) from exc

        # Bisect the single ordered scan, then reuse the existing accumulator and metric projection.
        starts = [row.started_at for row in rows]
        window_end = first_end
        points = []
        while True:
            if len(points) >= MAX_BUCKETS:
                raise ValidationAppError("滚动趋势超过分桶上限，请缩短区间")
            window_start = window_end - timedelta(weeks=window_weeks)
            left = bisect_left(starts, _utc_naive(window_start))
            right = bisect_left(starts, _utc_naive(window_end))
            total = _Aggregate()
            for row in rows[left:right]:
                total.add(row)
            data = _aggregate_to_dict(total, period=period, timezone_name=timezone_name,
                                      include_simulated=include_simulated)
            field, count_field, method, unit = _TREND_METRICS[metric]
            count = data[count_field]
            points.append({
                "start_local": window_start.isoformat(), "end_local": window_end.isoformat(),
                "value": data[field] if count else None, "valid_count": count, "method": method,
                "partial": not starts or _utc_naive(window_start) < starts[0] or window_end.weekday() != 0
                or window_end.time() != time.min,
            })
            if window_end == period.end_local:
                break
            window_end = min(window_end + timedelta(weeks=1), period.end_local)
        return {
            "metric": metric, "unit": unit, "timezone": timezone_name, "includes_simulated": include_simulated,
            "window_definition": {"weeks": window_weeks, "alignment": "local_iso_week_end"},
            "points": points, "metric_definition_ref": METRIC_REF, "algorithm_version": ALGORITHM_VERSION,
        }

    def pace(
        self,
        user_id: int,
        db: Session,
        *,
        range_key: str = "30d",
        start: datetime | str | None = None,
        end: datetime | str | None = None,
        as_of: datetime | str | None = None,
        include_simulated: bool = False,
        group_by: str = "week",
    ) -> dict:
        """按周期分桶的配速序列；空桶不补零，只返回有活动的桶。"""
        volume = self.volume(
            user_id,
            db,
            range_key=range_key,
            start=start,
            end=end,
            as_of=as_of,
            include_simulated=include_simulated,
            group_by=group_by,
        )
        points = [
            {
                "bucket": bucket["bucket"],
                "bucket_start": bucket["bucket_start"],
                "bucket_end": bucket["bucket_end"],
                "activity_count": bucket["activity_count"],
                "total_distance_m": bucket["total_distance_m"],
                "total_duration_s": bucket["total_duration_s"],
                "avg_pace_s_per_km": bucket["avg_pace_s_per_km"],
                "avg_hr": bucket["avg_hr"],
                "status": bucket["status"],
            }
            for bucket in volume["buckets"]
        ]
        return {
            "range": volume["range"],
            "range_start": volume["range_start"],
            "range_end": volume["range_end"],
            "range_start_local": volume["range_start_local"],
            "range_end_local": volume["range_end_local"],
            "timezone": volume["timezone"],
            "as_of": volume["as_of"],
            "group_by": volume["group_by"],
            "partial_period": volume["partial_period"],
            "points": points,
            "sample_size": volume["sample_size"],
            "includes_simulated": volume["includes_simulated"],
            "activity_types": volume["activity_types"],
            "metric_definition_ref": METRIC_REF,
            "algorithm_version": ALGORITHM_VERSION,
        }

    def hr(
        self,
        user_id: int,
        db: Session,
        *,
        range_key: str = "30d",
        start: datetime | str | None = None,
        end: datetime | str | None = None,
        as_of: datetime | str | None = None,
        include_simulated: bool = False,
        group_by: str = "week",
    ) -> dict:
        """按周期分桶的心率序列（活动级摘要加权，非采样级）。"""
        volume = self.volume(
            user_id,
            db,
            range_key=range_key,
            start=start,
            end=end,
            as_of=as_of,
            include_simulated=include_simulated,
            group_by=group_by,
        )
        points = [
            {
                "bucket": bucket["bucket"],
                "bucket_start": bucket["bucket_start"],
                "bucket_end": bucket["bucket_end"],
                "activity_count": bucket["activity_count"],
                "avg_hr": bucket["avg_hr"],
                "avg_hr_exact": bucket["avg_hr_exact"],
                "hr_coverage": bucket["hr_coverage"],
                "total_duration_s": bucket["total_duration_s"],
                "status": bucket["status"],
            }
            for bucket in volume["buckets"]
        ]
        return {
            "range": volume["range"],
            "range_start": volume["range_start"],
            "range_end": volume["range_end"],
            "range_start_local": volume["range_start_local"],
            "range_end_local": volume["range_end_local"],
            "timezone": volume["timezone"],
            "as_of": volume["as_of"],
            "group_by": volume["group_by"],
            "partial_period": volume["partial_period"],
            "points": points,
            "sample_size": volume["sample_size"],
            "includes_simulated": volume["includes_simulated"],
            "activity_types": volume["activity_types"],
            "metric_definition_ref": METRIC_REF,
            "algorithm_version": ALGORITHM_VERSION,
        }

    def hr_zones(
        self,
        user_id: int,
        db: Session,
        *,
        range_key: str = "30d",
        start: datetime | str | None = None,
        end: datetime | str | None = None,
        as_of: datetime | str | None = None,
        include_simulated: bool = False,
    ) -> dict:
        """心率区间分布（活动级摘要：按平均心率归区，按活动总耗时累计）。

        区间边界来自 user_profiles 的心率储备（HRR / Karvonen，默认）或 lthr / manual；
        旧值 percent_max 读取时按 HRR 解释。基线缺失时抛 ConflictError → 409，
        并说明缺的是 hr_max 还是 hr_rest，而不是返回一份空白图。
        """
        profile = users_repo.get_profile(user_id, db)
        if not can_compute_hr_zones(profile):
            raise ConflictError(missing_baseline_reason(profile), detail={"field": "hr_max"})
        zones = compute_hr_zones(profile)
        model = zone_model(profile)

        timezone_name = _resolve_timezone(user_id, db)
        period = _resolve_period(
            range_key=range_key, start=start, end=end, as_of=as_of, tz=ZoneInfo(timezone_name)
        )
        rows = list_activity_projections(
            user_id,
            db,
            start=period.start_utc,
            end=period.end_utc,
            activity_types=RUNNING_ACTIVITY_TYPES,
            include_simulated=include_simulated,
        )

        seconds_by_zone = {zone["zone"]: 0 for zone in zones}
        count_by_zone = {zone["zone"]: 0 for zone in zones}
        unclassified = 0
        sample_size = 0
        for row in rows:
            if not (is_valid_hr_bpm(row.avg_hr) and row.duration_s > 0):
                unclassified += max(row.duration_s, 0)
                continue
            zone = zone_of(float(row.avg_hr), zones)
            if zone is None:
                unclassified += row.duration_s
                continue
            seconds_by_zone[zone] += row.duration_s
            count_by_zone[zone] += 1
            sample_size += 1

        total_classified = sum(seconds_by_zone.values())
        items = [
            {
                "zone": zone["zone"],
                "lower_bpm": zone["lower_bpm"],
                "upper_bpm": zone["upper_bpm"],
                "activity_count": count_by_zone[zone["zone"]],
                "seconds": seconds_by_zone[zone["zone"]],
                "percent": (
                    _round_float(
                        Decimal(seconds_by_zone[zone["zone"]]) * Decimal(100) / Decimal(total_classified),
                        "0.01",
                    )
                    if total_classified > 0
                    else 0.0
                ),
            }
            for zone in zones
        ]
        return {
            "model": model,
            "zones": items,
            "sample_size": sample_size,
            "activity_count": len(rows),
            "unclassified_seconds": unclassified,
            "range": period.key,
            "range_start": _iso_utc(period.start_utc),
            "range_end": _iso_utc(period.end_utc),
            "timezone": timezone_name,
            "as_of": _iso_utc(period.as_of_utc),
            "includes_simulated": include_simulated,
            "activity_types": list(RUNNING_ACTIVITY_TYPES),
            "metric_definition_ref": METRIC_REF,
        }

    def structure(
        self,
        user_id: int,
        db: Session,
        *,
        range_key: str = "30d",
        start: datetime | str | None = None,
        end: datetime | str | None = None,
        as_of: datetime | str | None = None,
        include_simulated: bool = False,
    ) -> dict:
        """训练结构：按运动类型汇总次数、距离、时长与占比。"""
        timezone_name = _resolve_timezone(user_id, db)
        period = _resolve_period(
            range_key=range_key, start=start, end=end, as_of=as_of, tz=ZoneInfo(timezone_name)
        )
        stmt = (
            select(
                Activity.activity_type,
                func.count(Activity.id),
                func.coalesce(func.sum(Activity.distance_m), 0),
                func.coalesce(func.sum(Activity.duration_s), 0),
            )
            .where(
                Activity.user_id == user_id,
                Activity.deleted_at.is_(None),
                Activity.started_at >= _utc_naive(period.start_utc),
                Activity.started_at < _utc_naive(period.end_utc),
                Activity.activity_type.in_(RUNNING_ACTIVITY_TYPES),
            )
            .group_by(Activity.activity_type)
            .order_by(func.count(Activity.id).desc())
        )
        if not include_simulated:
            stmt = stmt.where(Activity.is_simulated == 0)
        rows = db.execute(stmt).all()

        total_distance = sum(Decimal(str(row[2] or 0)) for row in rows)
        total_duration = sum(int(row[3] or 0) for row in rows)
        items = []
        for activity_type, count, distance, duration in rows:
            distance_dec = Decimal(str(distance or 0))
            duration_int = int(duration or 0)
            items.append(
                {
                    "activity_type": activity_type,
                    "activity_count": int(count),
                    "total_distance_m": _round_float(distance_dec, "0.01"),
                    "total_duration_s": duration_int,
                    "distance_share": (
                        _round_float(distance_dec * Decimal(100) / total_distance, "0.01")
                        if total_distance > 0
                        else 0.0
                    ),
                    "duration_share": (
                        _round_float(
                            Decimal(duration_int) * Decimal(100) / Decimal(total_duration), "0.01"
                        )
                        if total_duration > 0
                        else 0.0
                    ),
                    "avg_pace_s_per_km": (
                        _round_float(
                            Decimal(1000) * Decimal(duration_int) / distance_dec, "0.01"
                        )
                        if distance_dec > 0 and duration_int > 0
                        else None
                    ),
                }
            )
        return {
            "range": period.key,
            "range_start": _iso_utc(period.start_utc),
            "range_end": _iso_utc(period.end_utc),
            "timezone": timezone_name,
            "as_of": _iso_utc(period.as_of_utc),
            "items": items,
            "sample_size": sum(item["activity_count"] for item in items),
            "includes_simulated": include_simulated,
            "metric_definition_ref": METRIC_REF,
        }


_service: AnalysisService | None = None


def get_analysis_service() -> AnalysisService:
    global _service
    if _service is None:
        _service = AnalysisService()
    return _service


__all__ = [
    "ALGORITHM_VERSION",
    "AnalysisService",
    "DEFAULT_TIMEZONE",
    "METRIC_REF",
    "RUNNING_ACTIVITY_TYPES",
    "get_analysis_service",
    "resolve_user_timezone",
]
