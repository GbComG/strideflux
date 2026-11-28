"""Read-only adapters for the same professional services used by the analysis API."""

from app.core.context import UserContext
from app.core.db import SessionLocal
from app.core.errors import ValidationAppError
from app.schemas.analysis import PersonalBestOut, PerformanceAnalysisOut, TrainingLoadAnalysisOut
from app.services.analysis import RANGE_KEYS
from app.services.performance_analysis import get_performance_service
from app.services.personal_best import get_personal_best_service
from app.services.training_load_analysis import get_training_load_service
from app.services.training_plan_progress import read_week_progress
from app.tools.health_context import read_health_context
from app.tools.registry import ToolRegistry, ToolSpec
from app.tools.training_context import read_training_context

_DATES = {key: {"type": "string", "format": "date-time"} for key in ("start", "end", "as_of")}


def _range(args, default):
    key = args.get("range", default)
    start, end = args.get("start"), args.get("end")
    if (key == "custom" and (start is None or end is None)) or (key != "custom" and (start or end)):
        raise ValidationAppError("自定义范围必须同时给出开始和结束时间")
    return dict(range_key=key, start=start, end=end, as_of=args.get("as_of"), include_simulated=False)


def _pb(user_ctx: UserContext, *, max_items: int, **args):
    target = args.get("distance")
    scope = "range" if "range" in args else "all"
    kwargs = _range(args, "year")
    with SessionLocal() as db:
        result = PersonalBestOut.model_validate(
            get_personal_best_service().personal_best(user_ctx.user_id, db, scope=scope, **kwargs)
        ).model_dump(mode="json")
    return {
        **{k: result[k] for k in ("scope", "range_start", "range_end", "timezone", "algorithm_version")},
        "items": [item for item in result["items"] if target is None or item["distance_key"] == target],
    }


def _load(user_ctx: UserContext, *, max_items: int, **args):
    with SessionLocal() as db:
        result = TrainingLoadAnalysisOut.model_validate(
            get_training_load_service().training_load(user_ctx.user_id, db, **_range(args, "30d"))
        ).model_dump(mode="json")
    return {
        **{key: result[key] for key in ("range_start_local", "range_end_local", "timezone", "summary",
                                          "change", "algorithm_version")},
        "weeks": result["weeks"][-8:],
        "weeks_truncated": len(result["weeks"]) > 8,
    }


def _performance(user_ctx: UserContext, *, max_items: int, **args):
    target = args.get("distance")
    with SessionLocal() as db:
        result = PerformanceAnalysisOut.model_validate(
            get_performance_service().performance(user_ctx.user_id, db, **_range(args, "90d"))
        ).model_dump(mode="json")
    return {
        **{key: result[key] for key in ("status", "reason_codes", "warnings", "range_start_local", "range_end_local",
                                          "timezone", "current_ability", "all_time_ability", "prior_ability",
                                          "change", "algorithm_version")},
        "targets": [item for item in result["targets"] if target is None or item["distance_key"] == target],
    }


def _vendor_health(user_ctx: UserContext, *, max_items: int, observation_offset: int = 0, **args):
    kwargs = _range(args, "7d")
    kwargs.pop("include_simulated")
    with SessionLocal() as db:
        return read_health_context(user_ctx.user_id, db, max_items=max_items,
                                   observation_offset=observation_offset, **kwargs)


def _training_context(user_ctx: UserContext, *, max_items: int, **args):
    with SessionLocal() as db:
        return read_training_context(user_ctx.user_id, db, **_range(args, "30d"))


def _plan_progress(user_ctx: UserContext, *, max_items: int, plan_id: int, week_index: int):
    with SessionLocal() as db:
        return read_week_progress(user_ctx.user_id, db, plan_id, week_index).model_dump(
            mode="json", exclude={"sessions"},
        )


def register_professional_tools(registry: ToolRegistry):
    registry.register(ToolSpec(
        name="plan_progress", description="只读查询指定训练计划周次的已确认匹配与完成度。不得猜测计划编号。",
        handler=_plan_progress, permission_scope="user:read", max_items=100, timeout_s=15.0,
        parameters={
            "type": "object", "additionalProperties": False, "required": ["plan_id", "week_index"],
            "properties": {
                "plan_id": {"type": "integer", "minimum": 1, "maximum": 2**63 - 1},
                "week_index": {"type": "integer", "minimum": 1, "maximum": 52},
            },
        },
    ))
    tools = (
        ("vendor_health", _vendor_health, "查询本地睡眠、分期、评分、静息心率、HRV、设备阈值与 Garmin Body Battery，"
         "含来源、数据覆盖、同日厂商差异及本地同步状态。默认最近七天；历史明细可用 observation_offset。", False),
        ("training_context", _training_context, "恢复分析的训练侧上下文。查询最近跑步的 Edwards TRIMP、"
         "Garmin ATL/CTL、区间末日有效训练计划与该周确认进度。无需计划编号。最多九十个本地日。", False),
        ("personal_best", _pb, "查询个人最佳。best 是实测；best_estimate 是均速折算。省略 range 查全历史。", True),
        ("training_load", _load, "查询 Edwards TRIMP 训练负荷与近期周负荷。summary 区分实测、近似和不可计算；周明细最多八周。", False),
        ("performance", _performance, "查询当前跑步能力、历史对比与标准距离预测。actual 是实测，prediction 是预测；no_anchor 不可预测。", True),
    )
    for name, handler, description, distance in tools:
        properties = {**_DATES, "range": {"type": "string", "enum": sorted(RANGE_KEYS)}}
        if name == "training_context":
            properties["range"] = {"type": "string", "enum": ["7d", "30d", "90d", "custom"]}
        elif name == "vendor_health":
            properties["observation_offset"] = {"type": "integer", "minimum": 0, "maximum": 1000}
        if distance:
            properties["distance"] = {"type": "string", "enum": ["5k", "10k", "half", "full"]}
        registry.register(ToolSpec(
            name=name, description=description, handler=handler, permission_scope="user:read",
            parameters={"type": "object", "properties": properties, "additionalProperties": False},
            max_items=100, timeout_s=15.0,
        ))
