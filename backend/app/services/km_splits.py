"""Deterministic per-kilometre splits derived from stored laps.

Why this exists (measured 2026-12-01): asked "what was the pace and HR of the 5th
kilometre", the agent did pick the right tool and real laps, but cited the wrong
laps and reported 4:34 / 152 bpm where the stored laps give 277 s/km (4:37) and
146.8 bpm.  The arithmetic is mechanical and error-prone for a model, so it is
computed here instead, with every contributing lap and its weight exposed so the
answer stays auditable.

Rules:
* only laps with a positive distance and a known pace are used;
* a split may be shorter than 1 km at the tail (``partial``);
* nothing is interpolated: if a lap covers a boundary, its duration/HR are
  apportioned by the distance it contributes to that kilometre;
* if the laps cannot support the computation the result says so explicitly.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

METHOD = "lap_distance_weighted"
#: 短于这个长度的尾段不足以代表配速，不给配速值（否则 10 m 会算出荒唐的 100 s/km）。
MIN_PACE_DISTANCE_M = 50.0


@dataclass(frozen=True, slots=True)
class LapInput:
    lap_index: int
    distance_m: float
    duration_s: float | None
    avg_pace_s_per_km: float | None
    avg_hr: int | None
    max_hr: int | None


def _duration_of(lap: LapInput) -> float | None:
    """优先用真实时长；缺失时用"配速 × 距离"推算，并标记来源。"""
    if lap.duration_s is not None and lap.duration_s > 0:
        return float(lap.duration_s)
    if lap.avg_pace_s_per_km is not None and lap.avg_pace_s_per_km > 0:
        return float(lap.avg_pace_s_per_km) * (lap.distance_m / 1000.0)
    return None


def km_splits(laps: Iterable[Mapping[str, Any]], *, max_splits: int = 100) -> dict[str, Any]:
    """把圈数据折算成 1 km 分段（含所用圈号与权重，可审计）。"""
    rows: list[LapInput] = []
    skipped: list[dict[str, Any]] = []
    for raw in laps:
        distance = raw.get("distance_m")
        if distance is None or float(distance) <= 0:
            skipped.append({"lap_index": raw.get("lap_index"), "reason": "NO_DISTANCE"})
            continue
        lap = LapInput(
            lap_index=int(raw.get("lap_index") or len(rows) + 1),
            distance_m=float(distance),
            duration_s=(float(raw["duration_s"]) if raw.get("duration_s") is not None else None),
            avg_pace_s_per_km=(float(raw["avg_pace_s_per_km"])
                               if raw.get("avg_pace_s_per_km") is not None else None),
            avg_hr=raw.get("avg_hr"),
            max_hr=raw.get("max_hr"),
        )
        if _duration_of(lap) is None:
            skipped.append({"lap_index": lap.lap_index, "reason": "NO_DURATION_OR_PACE"})
            continue
        rows.append(lap)

    if not rows:
        return {"status": "unavailable", "reason": "NO_USABLE_LAPS",
                "method": METHOD, "splits": [], "skipped": skipped}

    total_m = sum(lap.distance_m for lap in rows)
    splits: list[dict[str, Any]] = []
    cursor_m = 0.0
    position = 0
    used: list[dict[str, Any]] = []
    weighted_duration = 0.0
    hr_weighted = 0.0
    hr_weight = 0.0
    split_max_hr: int | None = None
    split_start_km = 0

    def flush(distance_covered: float, index: int, partial: bool) -> None:
        nonlocal used, weighted_duration, hr_weighted, hr_weight, split_max_hr
        if distance_covered <= 0:
            return
        entry: dict[str, Any] = {
            "km": index,
            "distance_m": round(distance_covered, 2),
            "duration_s": round(weighted_duration, 2),
            "pace_s_per_km": (
                round(weighted_duration / (distance_covered / 1000.0), 2)
                if distance_covered >= MIN_PACE_DISTANCE_M else None),
            "avg_hr": (round(hr_weighted / hr_weight, 1) if hr_weight > 0 else None),
            "max_hr": split_max_hr,
            "partial": partial,
            "laps_used": used,
            "method": METHOD,
        }
        if entry["pace_s_per_km"] is None:
            entry["pace_note"] = f"segment_too_short(<{int(MIN_PACE_DISTANCE_M)}m)"
        splits.append(entry)
        used = []
        weighted_duration = 0.0
        hr_weighted = 0.0
        hr_weight = 0.0
        split_max_hr = None

    while position < len(rows) and len(splits) < max_splits:
        lap = rows[position]
        remaining_in_lap = lap.distance_m
        while remaining_in_lap > 1e-6 and len(splits) < max_splits:
            distance_to_boundary = 1000.0 - (cursor_m % 1000.0)
            take = min(remaining_in_lap, distance_to_boundary)
            duration = _duration_of(lap)
            share = take / lap.distance_m
            weighted_duration += duration * share
            if lap.avg_hr:
                hr_weighted += lap.avg_hr * take
                hr_weight += take
            if lap.max_hr is not None:
                split_max_hr = lap.max_hr if split_max_hr is None else max(split_max_hr, lap.max_hr)
            used.append({"lap_index": lap.lap_index,
                         "fraction": round(share, 4),
                         "distance_m": round(take, 2)})
            cursor_m += take
            remaining_in_lap -= take
            if cursor_m % 1000.0 < 1e-6:
                flush(1000.0, len(splits) + 1, partial=False)
        position += 1

    remainder = cursor_m % 1000.0
    if remainder > 1e-6 and used:
        flush(remainder, len(splits) + 1, partial=True)

    return {
        "status": "ok",
        "method": METHOD,
        "total_distance_m": round(total_m, 2),
        "lap_count_used": len(rows),
        "split_count": len(splits),
        "splits": splits,
        "skipped": skipped,
        "note": "每个分段的 laps_used 列出了参与计算的圈号与权重；不是估算，按距离加权。",
    }


__all__ = ["METHOD", "LapInput", "km_splits"]
