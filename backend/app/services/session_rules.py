"""质量课执行判定（R5/R7）：训练**之后**用圈次数据检查完成质量。

业务依据（`STRIDEFLUX_TRAINING_AGENT_WORKFLOW_SUMMARY.md` §四）：
- R5 质量课执行：组间配速极差 ≤5 s/km；第一组不得慢于目标中位；
  末组掉出区间上限 → 当场结束，不补。
- R7 长距离：末段 3–6 km 提到半马配速；心率超上限 +8 → 该段作废。

设计取舍：
- 只做**结构化事实判定**，不做训练学解释，也不改写任何活动数据；
- 圈次口径：``distance_m >= MIN_LAP_M`` 的圈视为有效圈；比目标上限慢 ``TOLERANCE_S`` 以上的圈
  视为热身/缓和，不参与"组间极差"（但在结果里如实列出被排除的圈，便于人工核对）；
- 数据不足（无圈次、圈次都太短）时返回 ``insufficient_data``，不猜。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

MIN_LAP_M = 200.0
TOLERANCE_S = 15.0
SPREAD_LIMIT_S = 5.0
LAST_LAP_LIMIT_S = 10.0
HR_OVER_LIMIT_BPM = 8


class SessionCheckError(ValueError):
    """参数不合法。"""


@dataclass(slots=True)
class LapFinding:
    lap_index: int
    distance_m: float
    pace_s_per_km: float | None
    avg_hr: int | None
    role: str          # work | warmup | too_short
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"lap_index": self.lap_index, "distance_m": self.distance_m,
                "pace_s_per_km": self.pace_s_per_km, "avg_hr": self.avg_hr,
                "role": self.role, "note": self.note}


@dataclass(slots=True)
class SessionCheckResult:
    status: str                       # ok | violation | insufficient_data
    findings: list[LapFinding] = field(default_factory=list)
    violations: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"status": self.status, "violations": self.violations, "metrics": self.metrics,
                "laps": [finding.as_dict() for finding in self.findings]}


def _pace(lap: dict[str, Any]) -> float | None:
    pace = lap.get("avg_pace_s_per_km")
    if isinstance(pace, (int, float)) and not isinstance(pace, bool) and pace > 0:
        return float(pace)
    distance = lap.get("distance_m")
    duration = lap.get("duration_s")
    if (isinstance(distance, (int, float)) and distance > 0
            and isinstance(duration, (int, float)) and duration > 0):
        return 1000.0 * float(duration) / float(distance)
    return None


def check_quality_session(laps: list[dict[str, Any]], *, target_low_s: float, target_high_s: float,
                          hr_cap: int | None = None) -> SessionCheckResult:
    """按 R5（必要时叠加 R7 的心率上限）判定一次质量课/长距离的执行质量。"""
    if not isinstance(laps, list) or not laps:
        return SessionCheckResult(status="insufficient_data",
                                  metrics={"reason": "该活动没有圈次数据"})
    if not (0 < target_low_s <= target_high_s):
        raise SessionCheckError("目标配速区间不合法：需要 0 < low <= high（秒/公里）")

    findings: list[LapFinding] = []
    for raw in laps:
        pace = _pace(raw)
        distance = float(raw.get("distance_m") or 0)
        role = "too_short" if distance < MIN_LAP_M else "work"
        note = ""
        if role == "work" and pace is not None and pace > target_high_s + TOLERANCE_S:
            role = "warmup"
            note = "比目标上限慢 15s/km 以上，视为热身/缓和"
        findings.append(LapFinding(int(raw.get("lap_index") or len(findings) + 1), distance, pace,
                                   raw.get("avg_hr"), role, note))

    work = [finding for finding in findings if finding.role == "work" and finding.pace_s_per_km]
    if len(work) < 2:
        return SessionCheckResult(
            status="insufficient_data", findings=findings,
            metrics={"reason": "有效圈不足 2 圈，无法判定组间极差",
                     "work_laps": len(work)},
        )

    paces = [finding.pace_s_per_km for finding in work if finding.pace_s_per_km is not None]
    spread = max(paces) - min(paces)
    first = work[0].pace_s_per_km or 0.0
    last = work[-1].pace_s_per_km or 0.0
    midpoint = (target_low_s + target_high_s) / 2
    metrics = {
        "work_laps": len(work),
        "spread_s_per_km": round(spread, 1),
        "first_pace_s_per_km": round(first, 1),
        "last_pace_s_per_km": round(last, 1),
        "target_low_s_per_km": target_low_s,
        "target_high_s_per_km": target_high_s,
        "target_mid_s_per_km": round(midpoint, 1),
    }
    violations: list[dict[str, Any]] = []
    if spread > SPREAD_LIMIT_S:
        violations.append({"rule": "R5-spread", "message": f"组间配速极差 {spread:.1f}s/km 超过 5s/km"})
    if first > midpoint:
        violations.append({"rule": "R5-first-slow",
                           "message": f"第一组 {first:.0f}s/km 慢于目标中位 {midpoint:.0f}s/km"})
    # 末组判定用**实际最后一圈**（慢圈会被排除出极差统计，但仍要判定是否掉出区间）。
    last_non_short = next((finding for finding in reversed(findings)
                           if finding.role != "too_short" and finding.pace_s_per_km), None)
    if last_non_short is not None:
        metrics["last_lap_pace_s_per_km"] = round(last_non_short.pace_s_per_km or 0.0, 1)
        if (last_non_short.pace_s_per_km or 0.0) > target_high_s + LAST_LAP_LIMIT_S:
            violations.append({
                "rule": "R5-last-drop",
                "message": (f"末圈（第 {last_non_short.lap_index} 圈）"
                            f"{last_non_short.pace_s_per_km:.0f}s/km 掉出区间上限 {target_high_s:.0f}s/km"),
                "lap": last_non_short.lap_index,
            })

    if isinstance(hr_cap, int) and not isinstance(hr_cap, bool):
        over = [finding for finding in findings
                if finding.role == "work" and isinstance(finding.avg_hr, int)
                and finding.avg_hr > hr_cap + HR_OVER_LIMIT_BPM]
        metrics["hr_cap"] = hr_cap
        if over:
            violations.append({"rule": "R7-hr",
                               "message": f"{len(over)} 圈平均心率超过上限 +8bpm（{hr_cap + HR_OVER_LIMIT_BPM}）",
                               "laps": [finding.lap_index for finding in over]})

    return SessionCheckResult(status="violation" if violations else "ok",
                              findings=findings, violations=violations, metrics=metrics)


__all__ = ["SessionCheckError", "SessionCheckResult", "check_quality_session"]
