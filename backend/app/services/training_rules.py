"""确定性训练规则引擎（任务书 §3）。

设计原则：

- **每条规则是纯函数**：输入已算好的指标（`summary` / `distance_trend`），输出结构化 finding；
  规则内部不查库、不算数，输入全部来自确定性服务。
- **可独立测试**：给一组指标就能断言命中与否。
- **不造医学阈值**：所有阈值都是**训练负荷管理的经验阈值**，并在 evidence 里写明是阈值判断，
  不表述为伤病风险。
- **数据不足就不下结论**：样本不足时输出 `insufficient_data` 的 info 级 finding，而不是给建议。

模型只负责解释 finding，不得改写 `rule_id` / `severity` / `evidence`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from app.services.analysis import get_analysis_service
from app.services.distance_bands import distance_trend

RULESET_VERSION = "1.0.0"

#: 判断所需的经验阈值（训练负荷管理口径，不是医学阈值）。
VOLUME_JUMP_PCT = 30.0        # 周跑量环比增幅
VOLUME_DROP_PCT = 30.0        # 周跑量环比降幅
MIN_ACTIVITIES_FOR_TREND = 4  # 少于此数量不下"趋势"结论
LONG_RUN_SHARE = 0.25         # 长距离占周跑量比例下限


@dataclass(frozen=True, slots=True)
class Finding:
    rule_id: str
    severity: str            # info | warning
    confidence: str          # low | medium | high
    evidence: dict[str, Any]
    recommendation: str
    rule_version: str = RULESET_VERSION

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "rule_version": self.rule_version,
            "severity": self.severity,
            "confidence": self.confidence,
            "evidence": self.evidence,
            "recommendation": self.recommendation,
        }


@dataclass(frozen=True, slots=True)
class Rule:
    rule_id: str
    data_requirements: tuple[str, ...]
    evaluate: Callable[[dict[str, Any]], Finding | None]
    version: str = RULESET_VERSION

    def as_dict(self) -> dict[str, Any]:
        return {"rule_id": self.rule_id, "rule_version": self.version,
                "data_requirements": list(self.data_requirements)}


def _confidence(activities: int) -> str:
    if activities >= 10:
        return "high"
    if activities >= MIN_ACTIVITIES_FOR_TREND:
        return "medium"
    return "low"


def _rule_insufficient(ctx: dict[str, Any]) -> Finding | None:
    current = ctx["current"]["activity_count"]
    if current >= MIN_ACTIVITIES_FOR_TREND:
        return None
    return Finding(
        rule_id="INSUFFICIENT_DATA",
        severity="info",
        confidence="low",
        evidence={"activity_count": current, "threshold": MIN_ACTIVITIES_FOR_TREND},
        recommendation="本期训练样本不足，暂不做趋势与负荷结论；补齐数据后再评估。",
    )


def _rule_volume_jump(ctx: dict[str, Any]) -> Finding | None:
    now = ctx["current"]["total_distance_m"] or 0
    before = ctx["previous"]["total_distance_m"] or 0
    if before <= 0:
        return None
    change = (now - before) / before * 100
    if change <= VOLUME_JUMP_PCT:
        return None
    return Finding(
        rule_id="WEEKLY_VOLUME_JUMP",
        severity="warning",
        confidence=_confidence(ctx["current"]["activity_count"]),
        evidence={"current_m": now, "previous_m": before, "change_pct": round(change, 1),
                  "threshold_pct": VOLUME_JUMP_PCT},
        recommendation=(f"本期跑量比上期高 {change:.0f}%（阈值 {VOLUME_JUMP_PCT:.0f}%）。"
                        "这是负荷管理提示，不是伤病判断：确认近期是否有计划性加量，"
                        "若没有，考虑把增量摊到更多周。"),
    )


def _rule_volume_drop(ctx: dict[str, Any]) -> Finding | None:
    now = ctx["current"]["total_distance_m"] or 0
    before = ctx["previous"]["total_distance_m"] or 0
    if before <= 0:
        return None
    change = (now - before) / before * 100
    if change >= -VOLUME_DROP_PCT:
        return None
    return Finding(
        rule_id="WEEKLY_VOLUME_DROP",
        severity="info",
        confidence=_confidence(ctx["current"]["activity_count"]),
        evidence={"current_m": now, "previous_m": before, "change_pct": round(change, 1),
                  "threshold_pct": -VOLUME_DROP_PCT,
                  "current_partial": ctx["current"].get("partial_period")},
        recommendation=("本期跑量下降 " + f"{abs(change):.0f}%。先确认是本期的计划性减量/恢复周，"
                        "还是数据没同步完整；数据不完整时不要据此判断状态下滑。"),
    )


def _rule_long_run_share(ctx: dict[str, Any]) -> Finding | None:
    total = ctx["current"]["total_distance_m"] or 0
    longest = ctx.get("longest_distance_m") or 0
    if total <= 0 or longest <= 0:
        return None
    share = longest / total
    if share >= LONG_RUN_SHARE:
        return None
    return Finding(
        rule_id="LONG_RUN_SHARE_LOW",
        severity="info",
        confidence=_confidence(ctx["current"]["activity_count"]),
        evidence={"longest_m": longest, "total_m": total,
                  "share": round(share, 3), "threshold": LONG_RUN_SHARE},
        recommendation=(f"本期最长一次只占跑量的 {share:.0%}（经验下限 {LONG_RUN_SHARE:.0%}）。"
                        "若在备赛期，考虑安排一次更长距离；若在恢复期可忽略。"),
    )


def _rule_distance_trend(ctx: dict[str, Any]) -> Finding | None:
    trend = ctx.get("trend") or []
    slowed = [item for item in trend
              if item["status"] == "ok" and (item["trend"]["percent"] or 0) < -2]
    if not slowed:
        return None
    return Finding(
        rule_id="DISTANCE_TREND_SLOWER",
        severity="info",
        confidence="medium",
        evidence={"bands": [{"distance_category": item["distance_category"],
                             "change_pct": item["trend"]["percent"],
                             "sample": item["sample"]} for item in slowed]},
        recommendation=("以下距离档的加权配速比上一段变慢（百分比为正表示变快）："
                        + "、".join(f"{item['label']} {item['trend']['percent']}%"
                                   for item in slowed)
                        + "。单段变慢不等于能力下降，需结合负荷与恢复看。"),
    )


RULES: tuple[Rule, ...] = (
    Rule("INSUFFICIENT_DATA", ("summary.current",), _rule_insufficient),
    Rule("WEEKLY_VOLUME_JUMP", ("summary.current", "summary.previous"), _rule_volume_jump),
    Rule("WEEKLY_VOLUME_DROP", ("summary.current", "summary.previous"), _rule_volume_drop),
    Rule("LONG_RUN_SHARE_LOW", ("summary.current", "longest_distance_m"), _rule_long_run_share),
    Rule("DISTANCE_TREND_SLOWER", ("distance_trend",), _rule_distance_trend),
)


def evaluate_rules(user_id: int, db: Any, *, start: str, end: str,
                   previous_start: str, previous_end: str,
                   months: int = 3) -> dict[str, Any]:
    """跑一遍规则集，返回 findings + 输入快照（可追溯）。"""
    service = get_analysis_service()
    current = service.summary(user_id, db, range_key="custom", start=start, end=end)
    previous = service.summary(user_id, db, range_key="custom",
                               start=previous_start, end=previous_end)
    trend = distance_trend(user_id, db, start=start, end=end, months=months)

    from sqlalchemy import func, select

    from app.models.activity import Activity
    from app.services.analysis import RUNNING_ACTIVITY_TYPES, _parse_dt, _utc_naive

    start_dt, end_dt = _parse_dt(start, "start"), _parse_dt(end, "end")
    longest = db.scalar(
        select(func.max(Activity.distance_m)).where(
            Activity.user_id == user_id,
            Activity.deleted_at.is_(None),
            Activity.activity_type.in_(tuple(RUNNING_ACTIVITY_TYPES)),
            Activity.started_at >= _utc_naive(start_dt),
            Activity.started_at <= _utc_naive(end_dt),
        )
    )
    ctx: dict[str, Any] = {
        "current": current,
        "previous": previous,
        "trend": trend["trend"],
        "longest_distance_m": float(longest or 0),
    }
    findings = [f for rule in RULES if (f := rule.evaluate(ctx)) is not None]
    return {
        "range": {"start": start, "end": end,
                  "previous_start": previous_start, "previous_end": previous_end},
        "ruleset_version": RULESET_VERSION,
        "rules": [rule.as_dict() for rule in RULES],
        "findings": [finding.as_dict() for finding in findings],
        "inputs": {
            "activity_count": current.get("activity_count"),
            "total_distance_m": current.get("total_distance_m"),
            "previous_distance_m": previous.get("total_distance_m"),
            "status": current.get("status"),
            "hr_coverage": current.get("hr_coverage"),
            "trend_status": trend.get("status"),
        },
        "notes": ([current.get("status")] if current.get("status") != "complete" else [])
        + ([f"趋势数据：{trend.get('status')}"] if trend.get("status") != "ok" else []),
    }


__all__ = ["RULES", "RULESET_VERSION", "Finding", "Rule", "evaluate_rules"]
