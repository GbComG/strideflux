"""训练计划结构校验（R9 十一项自检的工具化版本）。

业务依据：`STRIDEFLUX_TRAINING_AGENT_WORKFLOW_SUMMARY.md` §四（九条硬规则）与 R9 自检清单。
本模块只做**结构校验**：把规则变成可执行断言，不重新解释业务、不改写计划内容。

计划结构（工具与 Agent 约定的最小 schema）::

    {
      "week_type": "build" | "recovery" | "race" | "taper",   # 可选，默认 build
      "weeks": [
        {
          "week_type": "build",                    # 可选，覆盖顶层
          "sessions": [
            {"day": "mon"|"tue"|...|"sun" 或 1..7,  # 1=周一
             "kind": "rest"|"easy"|"quality"|"long"|"strength",
             "distance_km": 8.0,                    # rest 可省略
             "intensity": "easy"|"steady"|"threshold"|"speed",   # quality 必填
             "hr_cap": 165}                          # 跑步日必填
          ]
        }
      ]
    }

规则编号与自检项一一对应，输出 ``checks`` 便于前端/Agent 展示：
R9-1 质量课≤2/周、R9-2 周一休、R9-3 周二≥周五、R9-4 周日最长、R9-5 长距离≤35%、
R9-6 周增幅合规、R9-7 阈值量 13–20%、R9-8 质量课间隔≥48h、R9-9 长距离前48h无质量课、
R9-10 力量课不在跑前、R9-11 每日有心率上限。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

DAYS = {"mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6, "sun": 7,
        1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6, 7: 7}
KINDS = {"rest", "easy", "quality", "long", "strength"}
INTENSITY_RANK = {"easy": 0, "steady": 1, "threshold": 2, "speed": 3}
QUALITY_KINDS = {"quality"}
RECOVERY_WEEK_QUALITY_MAX = 1
QUALITY_MAX = 2
LONG_SHARE_MAX = 0.35
THRESHOLD_SHARE = (0.13, 0.20)
INCREASE_WARN = 0.10
INCREASE_FAIL = 0.15


class PlanSchemaError(ValueError):
    """结构不合法（字段缺失/类型错误），与业务违规区分开。"""


@dataclass(slots=True)
class Check:
    id: str
    ok: bool
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "ok": self.ok, "message": self.message}


@dataclass(slots=True)
class PlanCheckResult:
    ok: bool
    checks: list[Check] = field(default_factory=list)

    @property
    def errors(self) -> list[Check]:
        return [check for check in self.checks if not check.ok]

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "checks": [c.as_dict() for c in self.checks],
                "errors": [c.as_dict() for c in self.errors]}


def _day(value: Any) -> int:
    key = value.lower() if isinstance(value, str) else value
    if key not in DAYS:
        raise PlanSchemaError(f"未知的训练日：{value!r}（用 mon..sun 或 1..7）")
    return DAYS[key]


def _sessions(week: dict[str, Any]) -> list[dict[str, Any]]:
    sessions = week.get("sessions")
    if not isinstance(sessions, list) or not sessions:
        raise PlanSchemaError("每周必须给出非空 sessions 列表")
    out = []
    for index, session in enumerate(sessions):
        if not isinstance(session, dict):
            raise PlanSchemaError(f"第 {index + 1} 个 session 不是对象")
        kind = session.get("kind")
        if kind not in KINDS:
            raise PlanSchemaError(f"未知的 session.kind：{kind!r}")
        record = {**session, "day_num": _day(session.get("day")), "kind": kind}
        if kind in {"easy", "quality", "long"}:
            distance = session.get("distance_km")
            if not isinstance(distance, (int, float)) or isinstance(distance, bool) or distance <= 0:
                raise PlanSchemaError(f"{kind} 课必须给出正数 distance_km")
            record["distance_km"] = float(distance)
        out.append(record)
    return out


def _week_type(week: dict[str, Any], top: str) -> str:
    value = week.get("week_type") or top
    return value if isinstance(value, str) else "build"


def check_plan(payload: dict[str, Any]) -> PlanCheckResult:
    if not isinstance(payload, dict) or not isinstance(payload.get("weeks"), list) or not payload["weeks"]:
        raise PlanSchemaError("计划必须包含非空 weeks 列表")
    top_type = payload.get("week_type") or "build"
    checks: list[Check] = []
    previous_volume: float | None = None

    for position, week in enumerate(payload["weeks"], start=1):
        if not isinstance(week, dict):
            raise PlanSchemaError(f"第 {position} 周不是对象")
        sessions = _sessions(week)
        week_type = _week_type(week, top_type)
        label = f"第{position}周"
        running = [s for s in sessions if s["kind"] in {"easy", "quality", "long"}]

        quality = [s for s in sessions if s["kind"] in QUALITY_KINDS]
        limit = RECOVERY_WEEK_QUALITY_MAX if week_type == "recovery" else QUALITY_MAX
        if week_type == "race":
            limit = 0
        checks.append(Check("R9-1", len(quality) <= limit,
                            f"{label}质量课 {len(quality)} 节（上限 {limit}）"))

        monday_runs = [s for s in sessions if s["day_num"] == 1 and s["kind"] != "rest"]
        checks.append(Check("R9-2", not monday_runs, f"{label}周一{'应为休息' if monday_runs else '为休息'}"))

        tue = [s for s in quality if s["day_num"] == 2]
        fri = [s for s in quality if s["day_num"] == 5]
        if tue and fri:
            tue_rank = max(INTENSITY_RANK.get(s.get("intensity", ""), -1) for s in tue)
            fri_rank = max(INTENSITY_RANK.get(s.get("intensity", ""), -1) for s in fri)
            checks.append(Check("R9-3", tue_rank >= fri_rank,
                                f"{label}周二强度 {tue_rank} vs 周五 {fri_rank}"))
        else:
            checks.append(Check("R9-3", True, f"{label}不同时存在周二/周五质量课"))

        total = sum(s["distance_km"] for s in running)
        longest = max(running, key=lambda s: s["distance_km"], default=None)
        if longest is not None:
            checks.append(Check("R9-4", longest["day_num"] == 7,
                                f"{label}最长课在周{'一二三四五六日'[longest['day_num'] - 1]}"
                                f"（{longest['distance_km']:.1f} km）"))
            share = longest["distance_km"] / total if total else 0.0
            checks.append(Check("R9-5", share <= LONG_SHARE_MAX,
                                f"{label}长距离占比 {share:.0%}（上限 35%）"))

        if previous_volume is not None and previous_volume > 0:
            increase = (total - previous_volume) / previous_volume
            transition = week_type == "recovery" or week.get("back_to_baseline") is True
            if transition or increase <= INCREASE_WARN:
                checks.append(Check("R9-6", True, f"{label}跑量变化 {increase:+.0%}"))
            elif increase <= INCREASE_FAIL:
                checks.append(Check("R9-6", True,
                                    f"{label}跑量变化 {increase:+.0%}（超 +10%，需说明）"))
            else:
                checks.append(Check("R9-6", False,
                                    f"{label}跑量变化 {increase:+.0%}（否决线 +15%）"))
        else:
            checks.append(Check("R9-6", True, f"{label}无前一周可比"))

        threshold = sum(s["distance_km"] for s in running if s.get("intensity") == "threshold")
        share = threshold / total if total else 0.0
        if week_type in {"race", "recovery"}:
            checks.append(Check("R9-7", True, f"{label}{week_type} 周不考核阈值占比"))
        else:
            low, high = THRESHOLD_SHARE
            checks.append(Check("R9-7", low - 1e-9 <= share <= high + 1e-9,
                                f"{label}阈值占比 {share:.0%}（区间 13%–20%）"))

        if len(quality) >= 2:
            days = sorted(s["day_num"] for s in quality)
            gaps = [b - a for a, b in zip(days, days[1:])]
            checks.append(Check("R9-8", all(gap >= 2 for gap in gaps),
                                f"{label}质量课间隔 {gaps} 天（需 ≥2 天=48h）"))

        if longest is not None:
            # "前 48h 内"= 隔 1 天；周五(5)→周日(7) 正好 48h，是 R1 允许的常规安排。
            conflict = [s for s in quality if 0 < longest["day_num"] - s["day_num"] < 2]
            checks.append(Check("R9-9", not conflict,
                                f"{label}长距离前48h{'有' if conflict else '无'}质量课"))

        strength = [s for s in sessions if s["kind"] == "strength"]
        same_day_run = {
            s["day_num"] for s in running if s["kind"] != "strength"
        } & {s["day_num"] for s in strength}
        checks.append(Check("R9-10", not same_day_run,
                            f"{label}力量课 {len(strength)} 次，与跑步同日 {sorted(same_day_run) or '无'}"))

        missing_cap = [s["day_num"] for s in running if not isinstance(s.get("hr_cap"), int)
                       or isinstance(s.get("hr_cap"), bool)]
        checks.append(Check("R9-11", not missing_cap,
                            f"{label}缺心率上限的训练日 {missing_cap or '无'}"))

        previous_volume = total

    return PlanCheckResult(ok=all(check.ok for check in checks), checks=checks)


__all__ = ["Check", "PlanCheckResult", "PlanSchemaError", "check_plan"]
