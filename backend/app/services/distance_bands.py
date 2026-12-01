"""按距离分档的表现统计（任务书 §5.4 的可落地部分）。

**边界说明**：这里做的是"把活动按实际距离归档后统计"，不是"从逐公里流里取最快连续 5 km"。
后者需要每条活动都有采样数据，而正式库目前只有 9 条活动有采样——做了也验证不了。
归档统计对"只有摘要"的活动同样有效，且口径明确。

口径：

- 只统计跑步类型（与 `analysis.summary` 一致）；
- 分档按 `distance_m`，边界左闭右开；
- 平均配速 = 该档总时长 / 总距离（加权），不是各次平均；
- 最快配速 = 该档内 `avg_pace_s_per_km` 最小值（注明是"单次活动平均配速"的最快，不是瞬时最快）；
- 缺距离或配速的活动单独计数，不参与对应指标，绝不按 0 处理。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.activity import Activity
from app.services.analysis import RUNNING_ACTIVITY_TYPES


@dataclass(frozen=True, slots=True)
class Band:
    key: str
    label: str
    low_m: int
    high_m: int | None


#: 趋势切片里，一段至少要有几次该类训练才允许下结论。
MIN_SAMPLE = 2

#: 常用比赛距离边界（米）。最后一段不封顶。
BANDS: tuple[Band, ...] = (
    Band("under_5k", "5 km 以下", 0, 5000),
    Band("5k_10k", "5–10 km", 5000, 10000),
    Band("10k_half", "10 km–半马", 10000, 21097),
    Band("over_half", "半马及以上", 21097, None),
)


def _band_of(distance_m: float) -> Band:
    for band in BANDS:
        if band.high_m is None:
            if distance_m >= band.low_m:
                return band
        elif band.low_m <= distance_m < band.high_m:
            return band
    return BANDS[0]


def distance_bands(
    user_id: int,
    db: Session,
    *,
    start: Any,
    end: Any,
    include_simulated: bool = False,
) -> dict[str, Any]:
    """统计区间内每个距离档的次数/跑量/加权配速/最快单次配速/平均心率。"""
    from app.services.analysis import _parse_dt, _utc_naive

    start_dt, end_dt = _parse_dt(start, "start"), _parse_dt(end, "end")
    if start_dt is None or end_dt is None:
        raise ValueError("start/end 必填")
    start_utc, end_utc = _utc_naive(start_dt), _utc_naive(end_dt)
    stmt = select(Activity).where(
        Activity.user_id == user_id,
        Activity.deleted_at.is_(None),
        Activity.started_at >= start_utc,
        Activity.started_at <= end_utc,
        Activity.activity_type.in_(tuple(RUNNING_ACTIVITY_TYPES)),
    )
    if not include_simulated:
        stmt = stmt.where(Activity.is_simulated.is_(False))
    rows = list(db.scalars(stmt.order_by(Activity.started_at)))

    buckets: dict[str, dict[str, Any]] = {
        band.key: {
            "key": band.key, "label": band.label,
            "from_m": band.low_m, "to_m": band.high_m,
            "count": 0, "distance_m": 0.0, "duration_s": 0.0,
            "pace_known": 0, "best_pace_s_per_km": None,
            "hr_sum": 0.0, "hr_weight": 0.0,
        }
        for band in BANDS
    }
    missing_distance = 0
    missing_pace = 0
    for row in rows:
        distance = float(row.distance_m or 0)
        if distance <= 0:
            missing_distance += 1
            continue
        bucket = buckets[_band_of(distance).key]
        bucket["count"] += 1
        bucket["distance_m"] += distance
        duration = float(row.moving_duration_s or row.duration_s or 0)
        bucket["duration_s"] += duration
        pace = row.avg_pace_s_per_km
        if pace:
            bucket["pace_known"] += 1
            pace = float(pace)
            if bucket["best_pace_s_per_km"] is None or pace < bucket["best_pace_s_per_km"]:
                bucket["best_pace_s_per_km"] = pace
        else:
            missing_pace += 1
        if row.avg_hr:
            bucket["hr_sum"] += float(row.avg_hr) * distance
            bucket["hr_weight"] += distance

    bands: list[dict[str, Any]] = []
    for band in BANDS:
        item = buckets[band.key]
        avg_pace = (item["duration_s"] / (item["distance_m"] / 1000)) if item["distance_m"] else None
        avg_hr = (item["hr_sum"] / item["hr_weight"]) if item["hr_weight"] else None
        bands.append({
            "key": item["key"],
            "label": item["label"],
            "from_m": item["from_m"],
            "to_m": item["to_m"],
            "count": item["count"],
            "distance_km": round(item["distance_m"] / 1000, 2),
            "avg_pace_s_per_km": round(avg_pace, 1) if avg_pace else None,
            "best_activity_pace_s_per_km": (
                round(item["best_pace_s_per_km"], 1) if item["best_pace_s_per_km"] else None),
            "avg_hr": round(avg_hr) if avg_hr else None,
        })

    notes: list[str] = []
    if missing_distance:
        notes.append(f"{missing_distance} 次跑步没有距离数据，未计入分档")
    if missing_pace:
        notes.append(f"{missing_pace} 次跑步没有配速，未参与配速统计（不是 0 配速）")
    if not rows:
        notes.append("该区间没有跑步记录")

    return {
        "range": {"start": str(start), "end": str(end), "timezone": "user"},
        "total_activities": len(rows),
        "bands": bands,
        "notes": notes,
        "method": {
            "basis": "按活动实际距离归档（不是从采样流里取最快分段）",
            "activity_types": list(RUNNING_ACTIVITY_TYPES),
            "avg_pace": "档内总时长/总距离加权",
            "best": "档内单次活动平均配速的最小值",
        },
    }


__all__ = ["BANDS", "MIN_SAMPLE", "Band", "distance_bands", "distance_trend"]


def distance_trend(
    user_id: int,
    db: Session,
    *,
    start: Any,
    end: Any,
    months: int = 3,
    include_simulated: bool = False,
) -> dict[str, Any]:
    """按自然月切片，给出每个距离档的**趋势**（最新切片 vs 上一片）。

    为什么单独做：`distance_bands` 只回答"这段时间各档怎么样"，
    回答不了"5 km 专项在变好还是变差"。而后者正是训练决策要用的信号。

    - 切片：把 [start, end) 按自然月对齐后等分成 `months` 段（至少 2 段才谈趋势）；
    - 每段的档位口径与 `distance_bands` 完全一致（同一 `BANDS`、同一加权算法）；
    - 样本不足（最新一段该档次数 < `MIN_SAMPLE`）→ `status="insufficient_data"`，
      **不给趋势结论**，也不编造百分比。
    """
    from app.services.analysis import _parse_dt, _utc_naive

    start_dt, end_dt = _parse_dt(start, "start"), _parse_dt(end, "end")
    if start_dt is None or end_dt is None:
        raise ValueError("start/end 必填")
    start_utc, end_utc = _utc_naive(start_dt), _utc_naive(end_dt)
    if end_utc <= start_utc:
        raise ValueError("end 必须晚于 start")

    months = max(2, min(int(months), 12))
    span = (end_utc - start_utc) / months
    slices: list[tuple[Any, Any]] = [
        (start_utc + span * index, start_utc + span * (index + 1) - timedelta(seconds=1))
        for index in range(months)
    ]
    # `distance_bands` 走 `_parse_dt`，要求带时区；这里补 UTC 标记，语义不变。
    per_slice = [
        distance_bands(user_id, db,
                       start=begin.replace(tzinfo=UTC).isoformat(),
                       end=finish.replace(tzinfo=UTC).isoformat(),
                       include_simulated=include_simulated)
        for begin, finish in slices
    ]

    trend: list[dict[str, Any]] = []
    for band in BANDS:
        series = []
        for (begin, _finish), data in zip(slices, per_slice, strict=True):
            bucket = next(b for b in data["bands"] if b["key"] == band.key)
            series.append({
                "period": begin.date().isoformat(),
                "count": bucket["count"],
                "avg_pace_s_per_km": bucket["avg_pace_s_per_km"],
                "distance_km": bucket["distance_km"],
            })
        latest, previous = series[-1], series[-2]
        enough = latest["count"] >= MIN_SAMPLE and previous["count"] >= MIN_SAMPLE
        delta: dict[str, Any] = {"absolute": None, "percent": None, "reason": None}
        if not enough:
            delta["reason"] = f"样本不足（最新 {latest['count']} 次 / 上一段 {previous['count']} 次）"
        elif latest["avg_pace_s_per_km"] is None or previous["avg_pace_s_per_km"] is None:
            delta["reason"] = "配速缺失"
        else:
            absolute = latest["avg_pace_s_per_km"] - previous["avg_pace_s_per_km"]
            delta = {
                "absolute": round(absolute, 1),
                # 配速下降（更快）在数值上是负数：这里给出百分比，正数=变快
                "percent": (round(-absolute / previous["avg_pace_s_per_km"] * 100, 1)
                            if previous["avg_pace_s_per_km"] else None),
                "reason": None,
            }
        trend.append({
            "distance_category": band.key,
            "label": band.label,
            "series": series,
            "trend": delta,
            "status": "ok" if enough and delta["percent"] is not None else "insufficient_data",
            "sample": {"latest": latest["count"], "previous": previous["count"]},
        })

    total_running = sum(data["total_activities"] for data in per_slice)
    with_pace = sum(
        sum(bucket["count"] - 0 for bucket in data["bands"]) for data in per_slice
    )
    coverage = round(with_pace / total_running, 3) if total_running else None
    notes: list[str] = []
    if total_running == 0:
        notes.append("整段时间没有跑步记录")
    if months < 2:
        notes.append("切片不足 2 段，无法给出趋势")
    if coverage is not None and coverage < 1:
        notes.append(f"约 {round((1 - coverage) * 100)}% 的跑步没有可用距离/配速，趋势仅代表可用样本")
    for item in trend:
        if item["status"] == "insufficient_data":
            notes.append(f"{item['label']}：{item['trend']['reason']}")

    return {
        "range": {"start": start_utc.isoformat(), "end": end_utc.isoformat()},
        "slices": months,
        "periods": [begin.date().isoformat() for begin, _ in slices],
        "bands": per_slice[-1]["bands"],
        "trend": trend,
        "coverage": coverage,
        "status": "ok" if trend and any(t["status"] == "ok" for t in trend) else "insufficient_data",
        "notes": notes,
        "method": {
            "basis": "按自然月等分切片；档位口径与 distance_bands 相同",
            "pace": "档内总时长/总距离加权；趋势百分比正数表示变快",
            "min_sample_per_slice": MIN_SAMPLE,
        },
    }
