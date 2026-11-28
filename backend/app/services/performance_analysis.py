"""跑步能力评估与标准距离成绩预测（performance-v1）。

数据边界：

1. 只以 PB v1 的 **实测成绩**（``basis=activity_total`` / ``lap_segment``）作为锚点；
   ``average_pace_scaled`` 估算值一律排除，不能当锚点或“真实成绩”。
2. 预测使用幂律 ``T2 = T1 × (D2/D1)^k``。参考 Riegel 1981（k=1.06）；
   若实测锚点 ≥3 个，先尝试拟合个人指数（R²≥0.9 才采用），否则回退 1.06。
3. 全程马拉松目标若没有实测全马锚点，采用保守指数 ``k=max(k,1.10)``，
   并在结果中明确 ``MARATHON_ENDURANCE_UNKNOWN``：Vickers & Vertosick 2016
   发现 1.06/1.07 对业余跑者全马普遍偏快，实际常慢 10 分钟以上。
4. 预测区间是 **启发式误差带**，不是统计置信区间；距离跨度越大、锚点越旧、
   锚点之间越不一致，区间越宽。全马采用不对称区间（更偏向慢于预测）。
5. 训练负荷、近期跑量只作为背景展示，不参与时间计算。
6. 没有实测 PB 时返回 ``no_anchor``，不用估算 PB 生成成绩。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
import math
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.errors import ValidationAppError
from app.services.analysis import (
    _iso_utc,
    _resolve_period,
    _resolve_timezone,
    get_analysis_service,
)
from app.services.personal_best import PB_DISTANCES, get_personal_best_service
from app.services.training_load_analysis import get_training_load_service

ALGORITHM_VERSION = "performance-v1"
METRIC_REF = "02 §9 / 跑步能力与成绩预测"
RIEGEL_EXPONENT = 1.06
MARATHON_MIN_EXPONENT = 1.10
MIN_FIT_POINTS = 3
MIN_FIT_R2 = 0.90
MIN_EXPONENT = 1.00
MAX_EXPONENT = 1.20
FIVE_K_KEY = "5k"

REFERENCE_RIEGEL = "Riegel PS. Athletic Records and Human Endurance. American Scientist 1981;69(3):285-290."
REFERENCE_VICKERS = (
    "Vickers AJ, Vertosick EA. An empirical study of race times in recreational endurance runners. "
    "BMC Sports Science, Medicine and Rehabilitation 2016;8:26."
)

MODEL_POLICY = {
    "formula": "T2 = T1 × (D2 / D1)^k",
    "default_exponent": RIEGEL_EXPONENT,
    "personal_fit": {
        "min_points": MIN_FIT_POINTS,
        "min_r2": MIN_FIT_R2,
        "exponent_bounds": [MIN_EXPONENT, MAX_EXPONENT],
    },
    "marathon_policy": {
        "min_exponent_without_actual_full": MARATHON_MIN_EXPONENT,
        "note": "无实测全马锚点时使用保守指数，避免把短距离成绩直接外推成乐观全马成绩",
    },
    "interval_method": "heuristic_range_v1",
    "interval_note": "启发式误差带，不是统计置信区间；赛道、天气、配速策略未纳入",
}


def _round2(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _round_seconds(value: float) -> int:
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _pace(time_s: float, distance_m: float) -> float:
    return _round2(time_s / (distance_m / 1000.0))


@dataclass(frozen=True, slots=True)
class _Anchor:
    key: str
    label: str
    distance_m: float
    time_s: float
    started_at: str
    activity_id: int
    basis: str
    precision: str


@dataclass(frozen=True, slots=True)
class _Fit:
    exponent: float
    r2: float
    points: int


def _actual_anchors(items: list[dict]) -> tuple[list[_Anchor], int]:
    anchors: list[_Anchor] = []
    estimated = 0
    for item in items:
        if item.get("best_estimate") is not None:
            estimated += 1
        best = item.get("best")
        if not best or best.get("precision") == "estimate":
            continue
        anchors.append(
            _Anchor(
                key=item["distance_key"],
                label=item["label"],
                distance_m=float(item["distance_m"]),
                time_s=float(best["time_s"]),
                started_at=best["started_at"],
                activity_id=int(best["activity_id"]),
                basis=best["basis"],
                precision=best["precision"],
            )
        )
    return anchors, estimated


def _fit_personal_exponent(anchors: list[_Anchor]) -> _Fit | None:
    if len(anchors) < MIN_FIT_POINTS:
        return None
    xs = [math.log(anchor.distance_m) for anchor in anchors]
    ys = [math.log(anchor.time_s) for anchor in anchors]
    mean_x = sum(xs) / len(xs)
    mean_y = sum(ys) / len(ys)
    denominator = sum((x - mean_x) ** 2 for x in xs)
    if denominator <= 0:
        return None
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denominator
    intercept = mean_y - slope * mean_x
    sse = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    sst = sum((y - mean_y) ** 2 for y in ys)
    r2 = 1.0 - sse / sst if sst > 0 else 0.0
    if not MIN_EXPONENT <= slope <= MAX_EXPONENT or r2 < MIN_FIT_R2:
        return None
    return _Fit(exponent=_round2(slope), r2=_round2(r2), points=len(anchors))


def _predict_time(time_s: float, from_m: float, to_m: float, exponent: float) -> float:
    return time_s * (to_m / from_m) ** exponent


def _interval(
    *, predicted_s: float, target_key: str, ratio: float, age_days: float, spread_pct: float
) -> tuple[int, int, float, float]:
    extrapolation = max(0.0, math.log2(max(ratio, 1.0)))
    age_penalty = min(0.03, max(0.0, age_days) / 365.0 * 0.01)
    spread_penalty = min(0.04, spread_pct / 100.0 * 0.5)
    symmetric = 0.035 + 0.015 * extrapolation + age_penalty + spread_penalty
    if target_key == "full":
        low_margin = 0.01
        high_margin = min(
            0.18, max(0.08 + 0.02 * extrapolation + age_penalty + spread_penalty, symmetric)
        )
    else:
        low_margin = min(0.10, symmetric)
        high_margin = low_margin
    return (
        _round_seconds(predicted_s * (1.0 - low_margin)),
        _round_seconds(predicted_s * (1.0 + high_margin)),
        _round2(low_margin * 100),
        _round2(high_margin * 100),
    )


def _confidence(
    *, anchor_count: int, ratio: float, age_days: float, spread_pct: float, model_source: str
) -> str:
    if anchor_count >= 2 and spread_pct <= 6.0 and ratio <= 2.5 and age_days <= 365:
        return "high" if model_source == "personal_fit" else "medium"
    if anchor_count >= 1 and ratio <= 4.0 and age_days <= 730:
        return "medium"
    return "low"


class PerformanceAnalysisService:
    """跑步能力与成绩预测唯一业务入口；不写库、不发起设备请求。"""

    def performance(
        self,
        user_id: int,
        db: Session,
        *,
        range_key: str = "90d",
        start: datetime | str | None = None,
        end: datetime | str | None = None,
        as_of: datetime | str | None = None,
        include_simulated: bool = False,
    ) -> dict[str, Any]:
        timezone_name = _resolve_timezone(user_id, db)
        tz = ZoneInfo(timezone_name)
        try:
            period = _resolve_period(range_key=range_key, start=start, end=end, as_of=as_of, tz=tz)
        except ValueError as exc:
            raise ValidationAppError(str(exc)) from exc

        pb_service = get_personal_best_service()
        all_time = pb_service.personal_best(
            user_id,
            db,
            scope="all",
            as_of=period.as_of_utc,
            include_simulated=include_simulated,
        )
        recent = pb_service.personal_best(
            user_id,
            db,
            scope="range",
            range_key=range_key,
            start=start,
            end=end,
            as_of=period.as_of_utc,
            include_simulated=include_simulated,
        )
        prior = pb_service.personal_best(
            user_id,
            db,
            scope="range",
            range_key="custom",
            start=(period.start_utc - timedelta(days=3650)).isoformat(),
            end=(period.start_utc - timedelta(seconds=1)).isoformat(),
            as_of=period.as_of_utc,
            include_simulated=include_simulated,
        )

        anchors, estimated_count = _actual_anchors(all_time["items"])
        recent_anchors, _ = _actual_anchors(recent["items"])
        prior_anchors, _ = _actual_anchors(prior["items"])
        fit = _fit_personal_exponent(anchors)
        model_source = "personal_fit" if fit else "riegel_1.06"
        base_exponent = fit.exponent if fit else RIEGEL_EXPONENT

        target_actual_by_key = {anchor.key: anchor for anchor in anchors}
        targets = [
            self._target(
                key=key,
                label=label,
                distance_m=float(distance),
                actual=target_actual_by_key.get(key),
                anchors=anchors,
                base_exponent=base_exponent,
                model_source=model_source,
                as_of=period.as_of_utc,
            )
            for key, label, distance in PB_DISTANCES
        ]

        recent_ability = self._ability(recent_anchors, base_exponent, "recent_actual")
        all_time_ability = self._ability(anchors, base_exponent, "all_time_actual")
        prior_ability = self._ability(prior_anchors, base_exponent, "prior_actual")
        change = self._change(recent_ability, prior_ability)

        training_context = self._training_context(
            user_id=user_id,
            db=db,
            range_key=range_key,
            start=start,
            end=end,
            as_of=period.as_of_utc,
            include_simulated=include_simulated,
        )

        warnings = ["PREDICTIONS_NOT_RACE_RESULTS", "ANCHORS_ARE_RECORDED_ACTIVITIES_NOT_TAGGED_RACES"]
        reasons = []
        if not anchors:
            reasons.append("NO_ACTUAL_PB")
            warnings.append("ESTIMATED_PB_EXCLUDED")
        elif len(anchors) == 1:
            reasons.append("SINGLE_ANCHOR")
        if estimated_count:
            warnings.append("ESTIMATED_PB_EXCLUDED")
        if not recent_anchors:
            warnings.append("NO_RECENT_ACTUAL_PB")
        if any(item["distance_key"] == "full" and item["status"] == "predicted" for item in targets):
            warnings.append("MARATHON_PREDICTION_OPTIMISTIC_RISK")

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
            "status": "ok" if anchors else "no_anchor",
            "reason_codes": reasons,
            "warnings": warnings,
            "model": {
                "id": "runnerdata_performance_power_law_v1",
                "source": model_source,
                "exponent": base_exponent,
                "fit": (
                    {"r2": fit.r2, "points": fit.points, "min_r2": MIN_FIT_R2}
                    if fit
                    else None
                ),
                "marathon_min_exponent": MARATHON_MIN_EXPONENT,
                "policy": MODEL_POLICY,
                "references": [REFERENCE_RIEGEL, REFERENCE_VICKERS],
            },
            "anchors": [
                {
                    "distance_key": anchor.key,
                    "label": anchor.label,
                    "distance_m": _round2(anchor.distance_m),
                    "time_s": anchor.time_s,
                    "pace_s_per_km": _pace(anchor.time_s, anchor.distance_m),
                    "started_at": anchor.started_at,
                    "activity_id": anchor.activity_id,
                    "basis": anchor.basis,
                    "precision": anchor.precision,
                }
                for anchor in anchors
            ],
            "targets": targets,
            "current_ability": recent_ability,
            "all_time_ability": all_time_ability,
            "prior_ability": prior_ability,
            "change": change,
            "training_context": training_context,
            "summary": {
                "actual_anchor_count": len(anchors),
                "recent_actual_anchor_count": len(recent_anchors),
                "actual_target_count": sum(1 for item in targets if item["status"] == "actual"),
                "predicted_target_count": sum(1 for item in targets if item["status"] == "predicted"),
                "unavailable_target_count": sum(1 for item in targets if item["status"] == "unavailable"),
                "estimated_pb_excluded_count": estimated_count,
                "all_time_sample_size": all_time["sample_size"],
                "recent_sample_size": recent["sample_size"],
                "model_source": model_source,
            },
            "metric_definition_ref": METRIC_REF,
            "algorithm_version": ALGORITHM_VERSION,
        }

    def _target(
        self,
        *,
        key: str,
        label: str,
        distance_m: float,
        actual: _Anchor | None,
        anchors: list[_Anchor],
        base_exponent: float,
        model_source: str,
        as_of: datetime,
    ) -> dict[str, Any]:
        other_anchors = [anchor for anchor in anchors if anchor.key != key]
        exponent = (
            max(base_exponent, MARATHON_MIN_EXPONENT)
            if key == "full" and actual is None
            else base_exponent
        )
        predictions = [
            _predict_time(anchor.time_s, anchor.distance_m, distance_m, exponent)
            for anchor in other_anchors
        ]
        prediction = None
        if predictions:
            predicted_s = median(predictions)
            nearest = min(other_anchors, key=lambda item: abs(math.log(distance_m / item.distance_m)))
            ratio = max(distance_m, nearest.distance_m) / min(distance_m, nearest.distance_m)
            age_days = max(0.0, (as_of - datetime.fromisoformat(nearest.started_at.replace("Z", "+00:00"))).days)
            spread_pct = (
                0.0
                if len(predictions) == 1
                else (max(predictions) - min(predictions)) / predicted_s * 100.0
            )
            lower, upper, low_margin, high_margin = _interval(
                predicted_s=predicted_s,
                target_key=key,
                ratio=ratio,
                age_days=age_days,
                spread_pct=spread_pct,
            )
            reasons = ["NO_ACTUAL_TARGET"]
            if len(other_anchors) == 1:
                reasons.append("SINGLE_ANCHOR")
            if ratio > 4.0:
                reasons.append("LONG_EXTRAPOLATION")
            if age_days > 365:
                reasons.append("ANCHOR_OLDER_THAN_1Y")
            if spread_pct > 6.0:
                reasons.append("WIDE_ANCHOR_SPREAD")
            if key == "full" and actual is None:
                reasons.append("MARATHON_ENDURANCE_UNKNOWN")
            confidence = _confidence(
                anchor_count=len(other_anchors),
                ratio=ratio,
                age_days=age_days,
                spread_pct=spread_pct,
                model_source=model_source,
            )
            if key == "full" and actual is None and confidence == "high":
                confidence = "medium"
            prediction = {
                "time_s": _round_seconds(predicted_s),
                "pace_s_per_km": _pace(predicted_s, distance_m),
                "lower_s": lower,
                "upper_s": upper,
                "lower_margin_pct": low_margin,
                "upper_margin_pct": high_margin,
                "anchor_count": len(other_anchors),
                "anchor_distance_keys": [anchor.key for anchor in other_anchors],
                "spread_pct": _round2(spread_pct),
                "confidence": confidence,
                "reason_codes": reasons,
            }

        if actual is not None:
            status = "actual"
        elif prediction is not None:
            status = "predicted"
        else:
            status = "unavailable"

        actual_block = (
            {
                "time_s": actual.time_s,
                "pace_s_per_km": _pace(actual.time_s, actual.distance_m),
                "started_at": actual.started_at,
                "activity_id": actual.activity_id,
                "basis": actual.basis,
                "precision": actual.precision,
            }
            if actual is not None
            else None
        )
        difference = (
            _round2((prediction["time_s"] - actual.time_s) / actual.time_s * 100.0)
            if actual is not None and prediction is not None
            else None
        )
        return {
            "distance_key": key,
            "label": label,
            "distance_m": _round2(distance_m),
            "status": status,
            "actual": actual_block,
            "prediction": prediction,
            "model_minus_actual_pct": difference,
        }

    def _ability(
        self, anchors: list[_Anchor], exponent: float, source_kind: str
    ) -> dict[str, Any]:
        if not anchors:
            reason = "NO_RECENT_ACTUAL_PB" if source_kind == "recent_actual" else "NO_ACTUAL_PB"
            return {
                "available": False,
                "equivalent_5k_s": None,
                "source": None,
                "reason": reason,
                "note": "没有可用的实测成绩锚点；估算 PB 不参与能力折算。",
            }
        five_k = next((anchor for anchor in anchors if anchor.key == FIVE_K_KEY), None)
        if five_k is not None:
            return {
                "available": True,
                "equivalent_5k_s": five_k.time_s,
                "source": {
                    "distance_key": five_k.key,
                    "time_s": five_k.time_s,
                    "started_at": five_k.started_at,
                    "activity_id": five_k.activity_id,
                    "derived": False,
                },
                "reason": None,
                "note": "该窗口存在实测 5K，直接作为能力锚点。",
            }
        estimates = [
            _predict_time(anchor.time_s, anchor.distance_m, 5000.0, exponent) for anchor in anchors
        ]
        equivalent = median(estimates)
        nearest = min(anchors, key=lambda item: abs(math.log(5000.0 / item.distance_m)))
        return {
            "available": True,
            "equivalent_5k_s": _round_seconds(equivalent),
            "source": {
                "distance_key": nearest.key,
                "time_s": nearest.time_s,
                "started_at": nearest.started_at,
                "activity_id": nearest.activity_id,
                "derived": True,
            },
            "reason": "DERIVED_FROM_OTHER_DISTANCE",
            "note": "由实测成绩按幂律折算到 5K，属于能力估计，不是 5K 实测成绩。",
        }

    def _change(self, recent: dict, prior: dict) -> dict[str, Any]:
        current = recent.get("equivalent_5k_s")
        baseline = prior.get("equivalent_5k_s")
        if current is None or baseline is None:
            return {
                "available": False,
                "recent_vs_prior_pct": None,
                "direction": None,
                "reason": "NO_RECENT_ACTUAL_PB" if current is None else "NO_PRIOR_ACTUAL_PB",
                "note": "两端都需要实测能力锚点；不使用估算 PB，也不拿包含近期的全历史 PB 当基线。",
            }
        pct = _round2((current - baseline) / baseline * 100.0)
        direction = "faster" if pct < 0 else "slower" if pct > 0 else "unchanged"
        return {
            "available": True,
            "recent_vs_prior_pct": pct,
            "direction": direction,
            "baseline": "prior_5k_equivalent",
            "note": "负值表示近期折算 5K 快于近期窗口之前的实测能力；两端至少一端可能是折算估计。",
        }

    def _training_context(
        self,
        *,
        user_id: int,
        db: Session,
        range_key: str,
        start: datetime | str | None,
        end: datetime | str | None,
        as_of: datetime,
        include_simulated: bool,
    ) -> dict[str, Any]:
        summary = get_analysis_service().summary(
            user_id,
            db,
            range_key=range_key,
            start=start,
            end=end,
            as_of=as_of,
            include_simulated=include_simulated,
        )
        load = get_training_load_service().training_load(
            user_id,
            db,
            range_key=range_key,
            start=start,
            end=end,
            as_of=as_of,
            include_simulated=include_simulated,
        )
        latest_week = load["weeks"][-1] if load["weeks"] else None
        return {
            "available": True,
            "used_in_prediction": False,
            "range": load["range"],
            "activity_count": summary["activity_count"],
            "total_distance_km": _round2(summary["total_distance_m"] / 1000.0),
            "total_load_au": load["summary"]["total_load_au"],
            "load_coverage_ratio": load["summary"]["coverage_ratio"],
            "latest_week": (
                {
                    "week_start": latest_week["week_start"],
                    "load_au": latest_week["load_au"],
                    "acwr": latest_week["acwr"],
                    "acwr_status": latest_week["acwr_status"],
                    "partial": latest_week["partial"],
                }
                if latest_week
                else None
            ),
            "note": "仅作近期负荷背景，不改变预测时间；比赛日状态、减量、天气与赛道均未建模。",
        }


_service: PerformanceAnalysisService | None = None


def get_performance_service() -> PerformanceAnalysisService:
    global _service
    if _service is None:
        _service = PerformanceAnalysisService()
    return _service


__all__ = [
    "ALGORITHM_VERSION",
    "METRIC_REF",
    "MODEL_POLICY",
    "MARATHON_MIN_EXPONENT",
    "RIEGEL_EXPONENT",
    "PerformanceAnalysisService",
    "get_performance_service",
]
