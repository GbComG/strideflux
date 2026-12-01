"""训练资产工具：让 Agent 能读写训练资产（计划 / 日志 / 复盘 / 身体指标）。

工具分级（任务书 §5.4 / 负责人规范 §八）：
- ``training_asset_index`` / ``plan_read`` / ``log_read`` —— 只读，自动允许；
- ``log_append`` —— 本地追加，低风险，自动允许（每天一条日志，不覆盖历史）；
- ``plan_save_draft`` —— 本地修改，但**只生成草稿**（``confirmed_by_user=False``），
  正式生效必须用户确认（确认流程不在工具里，避免模型自我授权）。

边界：全部落在 ``<data-root>/training/``，由 ``TrainingAssets`` 做路径白名单、穿越防护、
原子写入与读回校验；工具层不复制任何业务规则。
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from app.core.context import UserContext
from app.core.db import SessionLocal
from app.services.plan_rules import PlanSchemaError, check_plan
from app.services.weekly_review import generate_monthly_review, generate_weekly_review
from app.services.training_assets import AssetError, TrainingAssets
from app.tools.registry import ToolRegistry, ToolSpec

READ_SCOPE = "user:read"
DRAFT_SCOPE = "user:write:draft"

_PARAMS_INDEX: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}
_PARAMS_PLAN_READ: dict[str, Any] = {
    "type": "object",
    "properties": {
        "plan_id": {"type": "string", "minLength": 1, "maxLength": 64},
        "version": {"type": "integer", "minimum": 1},
    },
    "required": ["plan_id"],
    "additionalProperties": False,
}
_PARAMS_LOG_READ: dict[str, Any] = {
    "type": "object",
    "properties": {"month": {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}$"}},
    "required": ["month"],
    "additionalProperties": False,
}
_PARAMS_LOG_APPEND: dict[str, Any] = {
    "type": "object",
    "properties": {
        "text": {"type": "string", "minLength": 1, "maxLength": 4000},
        "day": {"type": "string", "format": "date"},
    },
    "required": ["text"],
    "additionalProperties": False,
}
_PARAMS_PLAN_CHECK: dict[str, Any] = {
    "type": "object",
    "properties": {"payload": {"type": "object"}},
    "required": ["payload"],
    "additionalProperties": False,
}
_PARAMS_PLAN_DRAFT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "plan_id": {"type": "string", "minLength": 1, "maxLength": 64},
        "payload": {"type": "object"},
        "reason": {"type": "string", "minLength": 1, "maxLength": 500},
        "diff_summary": {"type": "string", "maxLength": 1000},
    },
    "required": ["plan_id", "payload", "reason"],
    "additionalProperties": False,
}


def asset_root(data_root: Path) -> Path:
    return Path(data_root) / "training"


_PARAMS_COMPARE_PERIODS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "current_start": {"type": "string", "description": "本期开始（ISO 时间）"},
        "current_end": {"type": "string", "description": "本期结束（ISO 时间）"},
        "previous_start": {"type": "string", "description": "对比期开始（ISO 时间）"},
        "previous_end": {"type": "string", "description": "对比期结束（ISO 时间）"},
    },
    "required": ["current_start", "current_end", "previous_start", "previous_end"],
    "additionalProperties": False,
}


_PARAMS_REMEMBER_FACT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "fact_key": {
            "type": "string",
            "enum": ["current_phase", "training_background", "habit_fixed_days",
                     "constraint_terrain", "constraint_equipment"],
            "description": "档案字段：阶段/训练背景/固定训练日/地形约束/器材约束",
        },
        "value": {
            "description": "字段值：文本，或 1–7 的训练日数组（habit_fixed_days）",
        },
    },
    "required": ["fact_key", "value"],
    "additionalProperties": False,
}


_PARAMS_DISTANCE_BANDS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "start": {"type": "string", "description": "区间开始（ISO 时间）"},
        "end": {"type": "string", "description": "区间结束（ISO 时间）"},
        "months": {"type": "integer", "minimum": 2, "maximum": 12, "default": 3,
                   "description": "趋势切片数（默认 3 段）"},
    },
    "required": ["start", "end"],
    "additionalProperties": False,
}


_PARAMS_RULE_REVIEW: dict[str, Any] = {
    "type": "object",
    "properties": {
        "start": {"type": "string", "description": "本期开始（ISO 时间）"},
        "end": {"type": "string", "description": "本期结束（ISO 时间）"},
        "previous_start": {"type": "string", "description": "对比期开始（ISO 时间）"},
        "previous_end": {"type": "string", "description": "对比期结束（ISO 时间）"},
    },
    "required": ["start", "end", "previous_start", "previous_end"],
    "additionalProperties": False,
}


def register_training_asset_tools(registry: ToolRegistry, *, root: Path) -> None:
    assets = TrainingAssets(root)

    def _index(user_ctx: UserContext, **_: Any) -> dict[str, Any]:
        return assets.snapshot()

    def _plan_read(user_ctx: UserContext, plan_id: str, version: int | None = None, **_: Any) -> dict[str, Any]:
        """先读文件资产；资产里没有时回落到**数据库计划**。

        为什么需要回落（2026-11-30 场景 D 实测）：计划 API 把计划写进
        ``training_plans``，而 Agent 侧工具只读文件资产 → 用户建了计划、Agent 说"没有计划"。
        这里按"资产优先、数据库兜底"打通，不改变已有文件语义。
        """
        try:
            return assets.read_plan(plan_id, version)
        except Exception:  # noqa: BLE001 - 资产不存在/不可读时走数据库
            pass
        key = str(plan_id).strip()
        if not key.isdigit():
            raise AssetError(f"计划不存在：{plan_id}")
        from app.services.training_plans import get_training_plan

        with SessionLocal() as db:
            detail = get_training_plan(user_ctx.user_id, db, int(key))
            payload = detail.model_dump(mode="json")
        return {
            "source": "database",
            "plan_id": int(key),
            "status": payload.get("status"),
            "version": payload.get("version"),
            "title": payload.get("title"),
            "weeks": payload.get("weeks", []),
            "note": "该计划来自数据库（由计划 API 创建/确认），不是文件资产",
        }

    def _log_read(user_ctx: UserContext, month: str, **_: Any) -> dict[str, Any]:
        return {"month": month, "markdown": assets.read_log(month)}

    def _log_append(user_ctx: UserContext, text: str, day: str | None = None, **_: Any) -> dict[str, Any]:
        target = date.fromisoformat(day) if day else None
        path = assets.append_log(text, day=target)
        return {"saved": True, "path": str(path.relative_to(assets.root))}

    def _plan_check(user_ctx: UserContext, payload: dict[str, Any], **_: Any) -> dict[str, Any]:
        return check_plan(payload).as_dict()

    def _plan_save_draft(user_ctx: UserContext, plan_id: str, payload: dict[str, Any], reason: str,
                         diff_summary: str = "", **_: Any) -> dict[str, Any]:
        # R9 自检不过不允许落盘：结构问题直接报错，业务违规返回逐项原因。
        try:
            result = check_plan(payload)
        except PlanSchemaError as exc:
            raise AssetError(str(exc)) from exc
        if not result.ok:
            return {
                "saved": False,
                "error_code": "PLAN_CHECK_FAILED",
                "message": "计划未通过 R9 自检，未保存",
                "failed_checks": [check.as_dict() for check in result.errors],
            }
        saved = assets.save_plan_version(plan_id, payload, reason=reason,
                                         diff_summary=diff_summary, confirmed_by_user=False)
        return {"plan_id": plan_id, "version": saved.version, "confirmed_by_user": False,
                "message": "已保存为草稿，正式生效需用户确认"}

    registry.register(ToolSpec(
        name="training_asset_index", description="列出训练资产（计划/日志/复盘/身体指标）的一览。",
        parameters=_PARAMS_INDEX, handler=_index, permission_scope=READ_SCOPE,
        timeout_s=10.0, max_items=200,
    ))
    registry.register(ToolSpec(
        name="plan_read", description="读取指定训练计划的某个版本（默认最新），含变更原因与确认状态。",
        parameters=_PARAMS_PLAN_READ, handler=_plan_read, permission_scope=READ_SCOPE,
        timeout_s=10.0, max_items=200,
    ))
    registry.register(ToolSpec(
        name="log_read", description="读取某月训练日志（YYYY-MM）。",
        parameters=_PARAMS_LOG_READ, handler=_log_read, permission_scope=READ_SCOPE,
        timeout_s=10.0, max_items=200,
    ))
    registry.register(ToolSpec(
        name="log_append", description="向当月训练日志追加一条记录（不覆盖历史）。",
        parameters=_PARAMS_LOG_APPEND, handler=_log_append, permission_scope=DRAFT_SCOPE,
        timeout_s=10.0, max_items=20,
    ))
    def _compare_periods(user_ctx: UserContext, current_start: str, current_end: str,
                         previous_start: str, previous_end: str, **_: Any) -> dict[str, Any]:
        from app.services.period_compare import compare_periods as _compare

        with SessionLocal() as db:
            return _compare(user_ctx.user_id, db, current_start=current_start,
                            current_end=current_end, previous_start=previous_start,
                            previous_end=previous_end)

    registry.register(ToolSpec(
        name="compare_training_periods",
        description="对比两个时间区间的跑量/次数/平均配速/平均心率，差值由后端确定性计算。",
        parameters=_PARAMS_COMPARE_PERIODS, handler=_compare_periods,
        permission_scope=READ_SCOPE, timeout_s=20.0, max_items=50,
    ))
    def _remember_fact(user_ctx: UserContext, fact_key: str, value: Any, **_: Any) -> dict[str, Any]:
        from app.services.training_memory import propose_fact_from_agent

        with SessionLocal() as db:
            outcome = propose_fact_from_agent(user_ctx.user_id, db, fact_key=fact_key, value=value)
            db.commit()
        return {**outcome, "note": "仅为待确认建议，用户确认后才会长期生效"}

    registry.register(ToolSpec(
        name="remember_profile_fact",
        description="把用户明确说过的训练背景/约束记为待确认的长期档案事实（不自动生效）。",
        parameters=_PARAMS_REMEMBER_FACT, handler=_remember_fact,
        permission_scope=DRAFT_SCOPE, timeout_s=10.0, max_items=10,
    ))
    def _distance_bands(user_ctx: UserContext, start: str, end: str,
                        months: int = 3, **_: Any) -> dict[str, Any]:
        from app.services.distance_bands import distance_trend

        with SessionLocal() as db:
            return distance_trend(user_ctx.user_id, db, start=start, end=end, months=months)

    registry.register(ToolSpec(
        name="distance_performance",
        description="按 5k/10k/半马等距离档统计表现，并给出分段趋势（样本不足时明说）。",
        parameters=_PARAMS_DISTANCE_BANDS, handler=_distance_bands,
        permission_scope=READ_SCOPE, timeout_s=15.0, max_items=20,
    ))
    def _rule_review(user_ctx: UserContext, start: str, end: str,
                     previous_start: str, previous_end: str, **_: Any) -> dict[str, Any]:
        from app.services.training_rules import evaluate_rules

        with SessionLocal() as db:
            return evaluate_rules(user_ctx.user_id, db, start=start, end=end,
                                  previous_start=previous_start, previous_end=previous_end)

    registry.register(ToolSpec(
        name="training_rule_review",
        description="用确定性规则集检查训练负荷/长距离占比/分距离趋势，返回带 rule_id 的发现。",
        parameters=_PARAMS_RULE_REVIEW, handler=_rule_review,
        permission_scope=READ_SCOPE, timeout_s=20.0, max_items=30,
    ))
    def _weekly_review(user_ctx: UserContext, day: str | None = None, **_: Any) -> dict[str, Any]:
        from datetime import date as _date

        target = _date.fromisoformat(day) if day else None
        with SessionLocal() as db:
            result = generate_weekly_review(user_ctx.user_id, db, assets, day=target)
        return {"week_id": result["week_id"], "path": result["path"],
                "activity_count": result["activity_count"], "markdown": result["markdown"]}

    registry.register(ToolSpec(
        name="weekly_review_generate",
        description="生成指定周的复盘（默认本周）并落盘到 reviews/weekly；数据全部来自本地训练库。",
        parameters={"type": "object",
                    "properties": {"day": {"type": "string", "format": "date"}},
                    "additionalProperties": False},
        handler=_weekly_review, permission_scope=DRAFT_SCOPE, timeout_s=20.0, max_items=20,
    ))
    def _monthly_review(user_ctx: UserContext, month: str, **_: Any) -> dict[str, Any]:
        with SessionLocal() as db:
            result = generate_monthly_review(user_ctx.user_id, db, assets, month=month)
        return {"month": result["month"], "path": result["path"], "markdown": result["markdown"]}

    registry.register(ToolSpec(
        name="monthly_review_generate",
        description="生成指定月份（YYYY-MM）的复盘并落盘到 reviews/monthly；含按周分解。",
        parameters={"type": "object",
                    "properties": {"month": {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}$"}},
                    "required": ["month"], "additionalProperties": False},
        handler=_monthly_review, permission_scope=DRAFT_SCOPE, timeout_s=20.0, max_items=20,
    ))
    registry.register(ToolSpec(
        name="plan_check", description="按 R9 十一项自检校验计划草稿（只读，不落盘）。",
        parameters=_PARAMS_PLAN_CHECK, handler=_plan_check, permission_scope=READ_SCOPE,
        timeout_s=10.0, max_items=50,
    ))
    registry.register(ToolSpec(
        name="plan_save_draft", description="保存训练计划为新版本草稿（必须先通过 R9 自检）；不会自动生效，需用户确认。",
        parameters=_PARAMS_PLAN_DRAFT, handler=_plan_save_draft, permission_scope=DRAFT_SCOPE,
        timeout_s=10.0, max_items=20,
    ))


__all__ = ["DRAFT_SCOPE", "READ_SCOPE", "asset_root", "register_training_asset_tools"]
