"""周期对比：把"两周/两个训练阶段"的差异交给确定性代码算。

为什么单独做一个服务（任务书 §5.3 / §6）：

- 模型最容易出错的地方就是"自己心算环比"。同一个问题问三次可能给出三个百分比。
- 所以对比必须由这里算完，Agent 只负责解释。

口径（与 `analysis.summary` 完全一致，不另立一套）：

- 只统计跑步类型（`RUNNING_ACTIVITY_TYPES`）；
- 平均配速按**总时长/总距离**加权，不是各次平均；
- 平均心率按距离加权；
- 每个周期都带 `status` / `hr_coverage`，对比结果里如实透出，缺失不会被当成"变差"。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.services.analysis import get_analysis_service

#: 参与对比的指标（顺序即展示顺序）。
METRICS: tuple[tuple[str, str, str], ...] = (
    ("total_distance_m", "跑量", "m"),
    ("activity_count", "训练次数", "次"),
    ("total_duration_s", "总时长", "s"),
    ("avg_pace_s_per_km", "平均配速", "s/km"),
    ("avg_hr", "平均心率", "bpm"),
)


@dataclass(frozen=True, slots=True)
class _Side:
    label: str
    start: str
    end: str
    summary: dict[str, Any]


def _delta(current: float | None, previous: float | None) -> dict[str, Any]:
    """差值 + 百分比；分母为 0 或缺失时**不给百分比**，避免出现 inf/荒谬数字。"""
    if current is None or previous is None:
        return {"absolute": None, "percent": None, "reason": "缺少数值"}
    absolute = current - previous
    if not previous:
        return {"absolute": absolute, "percent": None, "reason": "基期为 0，不计算百分比"}
    return {"absolute": absolute, "percent": round(absolute / previous * 100, 1), "reason": None}


def compare_periods(
    user_id: int,
    db: Session,
    *,
    current_start: str,
    current_end: str,
    previous_start: str,
    previous_end: str,
    include_simulated: bool = False,
) -> dict[str, Any]:
    """对比两个自定义区间。参数是 ISO 时间字符串（与其它分析接口一致）。"""
    service = get_analysis_service()
    current = _Side("本期", current_start, current_end,
                    service.summary(user_id, db, range_key="custom", start=current_start,
                                    end=current_end, include_simulated=include_simulated))
    previous = _Side("对比期", previous_start, previous_end,
                     service.summary(user_id, db, range_key="custom", start=previous_start,
                                     end=previous_end, include_simulated=include_simulated))

    metrics: list[dict[str, Any]] = []
    for key, label, unit in METRICS:
        now, before = current.summary.get(key), previous.summary.get(key)
        metrics.append({
            "key": key,
            "label": label,
            "unit": unit,
            "current": now,
            "previous": before,
            "delta": _delta(
                None if now is None else float(now),
                None if before is None else float(before),
            ),
        })

    notes: list[str] = []
    for side in (current, previous):
        status = side.summary.get("status")
        if status != "complete":
            notes.append(f"{side.label}（{side.start[:10]}~{side.end[:10]}）数据状态为 {status}，"
                         f"对比结论需谨慎")
        coverage = side.summary.get("hr_coverage")
        if isinstance(coverage, (int, float)) and coverage < 0.8:
            notes.append(f"{side.label}心率覆盖率仅 {coverage:.0%}，心率对比参考价值有限")
        if side.summary.get("partial_period"):
            notes.append(f"{side.label}是不完整周期（尚未结束），与完整周期对比会偏低")
    if not current.summary.get("activity_count") and not previous.summary.get("activity_count"):
        notes.append("两个周期都没有跑步记录，无法对比")

    return {
        "current": {"start": current_start, "end": current_end,
                    "summary": current.summary},
        "previous": {"start": previous_start, "end": previous_end,
                     "summary": previous.summary},
        "metrics": metrics,
        "notes": notes,
        # 口径声明：Agent 解释时必须引用，不能自己另算
        "method": {
            "activity_types": list(current.summary.get("activity_types") or []),
            "pace": "总时长/总距离加权",
            "hr": "按距离加权",
            "algorithm_version": current.summary.get("algorithm_version"),
        },
    }


__all__ = ["METRICS", "compare_periods"]
