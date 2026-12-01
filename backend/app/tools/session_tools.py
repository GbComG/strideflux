"""执行后判定工具：用圈次数据检查质量课/长距离是否按规则跑完（R5/R7）。"""

from __future__ import annotations

from typing import Any

from app.core.context import UserContext
from app.core.db import SessionLocal
from app.core.errors import NotFoundError
from app.repository import activities as activities_repo
from app.services.session_rules import SessionCheckError, check_quality_session
from app.tools.registry import ToolRegistry, ToolSpec

_PARAMS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "activity_id": {"type": "integer", "minimum": 1},
        "target_low_s": {"type": "number", "exclusiveMinimum": 0,
                         "description": "目标配速下限（秒/公里，数值越小越快）"},
        "target_high_s": {"type": "number", "exclusiveMinimum": 0,
                          "description": "目标配速上限（秒/公里）"},
        "hr_cap": {"type": "integer", "minimum": 60, "maximum": 230,
                   "description": "该课心率上限；给出后启用 R7 心率超限判定"},
    },
    "required": ["activity_id", "target_low_s", "target_high_s"],
    "additionalProperties": False,
}


def register_session_tools(registry: ToolRegistry) -> None:
    def _session_check(user_ctx: UserContext, activity_id: int, target_low_s: float,
                       target_high_s: float, hr_cap: int | None = None, **_: Any) -> dict[str, Any]:
        db = SessionLocal()
        try:
            laps = activities_repo.list_laps(user_ctx.user_id, db, activity_id)
            if laps is None:
                raise NotFoundError(f"训练记录 {activity_id} 不存在或不属于当前用户")
            payload = [{
                "lap_index": lap.lap_index,
                "distance_m": float(lap.distance_m),
                "duration_s": int(lap.duration_s),
                "avg_pace_s_per_km": float(lap.avg_pace_s_per_km) if lap.avg_pace_s_per_km is not None else None,
                "avg_hr": lap.avg_hr,
            } for lap in laps]
        finally:
            db.close()
        try:
            result = check_quality_session(payload, target_low_s=float(target_low_s),
                                           target_high_s=float(target_high_s), hr_cap=hr_cap)
        except SessionCheckError as exc:
            raise ValueError(str(exc)) from exc
        return result.as_dict()

    registry.register(ToolSpec(
        name="session_check",
        description="用圈次数据判定质量课/长距离是否按配速区间与心率规则完成（R5/R7）。",
        parameters=_PARAMS, handler=_session_check, permission_scope="user:read",
        timeout_s=15.0, max_items=200,
    ))


__all__ = ["register_session_tools"]
