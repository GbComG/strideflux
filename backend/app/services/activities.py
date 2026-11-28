"""训练记录服务：路由只做参数校验与响应组装，业务规则集中在此层。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.errors import NotFoundError
from app.models.activity import Activity, ActivityLap
from app.repository import activities as repo
from app.schemas.activity import ActivityCreate, ActivityPatch, ActivityQuery


ACTIVITY_DETAIL_METRICS = (
    "avg_cadence_spm", "avg_power_w", "avg_stride_m", "training_load",
    "moving_avg_pace_s_per_km", "aerobic_te", "anaerobic_te", "training_focus", "performance",
)


def activity_source_metrics(activity: Activity) -> dict:
    extras = activity.raw_extras or {}
    source = next((link.source_type for link in activity.sources if link.is_primary), None)
    if source == "garmin_mcp":
        metrics = dict(extras.get("garmin_metrics") or {})
        if activity.moving_duration_s is not None and activity.distance_m > 0:
            metrics["moving_avg_pace_s_per_km"] = round(
                float(activity.moving_duration_s) * 1000 / float(activity.distance_m), 2
            )
    elif source == "coros_mcp":
        metrics = {**(extras.get("coros_metrics") or {}), **(extras.get("coros_detail_metrics") or {})}
    else:
        metrics = {}
    return {
        **{key: metrics.get(key) for key in ACTIVITY_DETAIL_METRICS},
        "training_load_source": source if metrics.get("training_load") is not None else None,
    }


def garmin_lap_metrics(activity: Activity, lap: ActivityLap) -> dict:
    if activity.display_source != "garmin_mcp":
        return {}
    extras = (activity.raw_extras or {}).get("garmin_lap_metrics") or {}
    return {
        "elevation_gain_m": float(lap.elevation_gain_m) if lap.elevation_gain_m is not None else None,
        **extras.get(str(lap.lap_index), {}),
    }


def coros_lap_groups(activity: Activity) -> dict:
    extras = activity.raw_extras or {}
    groups = {}
    for name, rows in (extras.get("coros_lap_groups") or {}).items():
        fields = (
            "lap_index", "distance_m", "duration_s", "avg_pace_s_per_km",
            "avg_hr", "max_hr", "elevation_gain_m", "elevation_loss_m", "avg_power_w",
            "avg_cadence_spm", "max_cadence_spm", "ground_contact_time_ms",
            "avg_stride_m", "vertical_oscillation_mm", "cumulative_s", "fast_lap",
        )
        items = [{key: row.get(key) for key in fields} for row in rows if isinstance(row, dict)]
        groups[name] = {
            "lap_count": len(items),
            "distance_m": items[0].get("distance_m") if items else None,
            "items": items,
        }
    return {"groups": groups, "primary_group": extras.get("lap_group_primary")}


class ActivityService:
    def list(self, user_id: int, db: Session, query: ActivityQuery) -> tuple[list[Activity], int]:
        return repo.list_activities(user_id, db, query)

    def get(self, user_id: int, db: Session, activity_id: int) -> Activity:
        activity = repo.get_activity(user_id, db, activity_id)
        if activity is None:
            raise NotFoundError(f"训练记录 {activity_id} 不存在或不属于当前用户")
        return activity

    def create(self, user_id: int, db: Session, payload: ActivityCreate) -> Activity:
        return repo.create_activity(user_id, db, payload)

    def update(self, user_id: int, db: Session, activity_id: int, patch: ActivityPatch) -> Activity:
        activity = repo.update_activity(user_id, db, activity_id, patch)
        if activity is None:
            raise NotFoundError(f"训练记录 {activity_id} 不存在或不属于当前用户")
        return activity

    def delete(self, user_id: int, db: Session, activity_id: int) -> None:
        if not repo.soft_delete_activity(user_id, db, activity_id):
            raise NotFoundError(f"训练记录 {activity_id} 不存在或不属于当前用户")

    def available_fields(self, user_id: int, db: Session, activity: Activity) -> tuple[list[str], list[str]]:
        candidates = {
            "avg_hr": activity.avg_hr,
            "max_hr": activity.max_hr,
            "elevation_gain_m": activity.elevation_gain_m,
            "elevation_loss_m": activity.elevation_loss_m,
            "calories": activity.calories,
            "moving_duration_s": activity.moving_duration_s,
        }
        available = [k for k, v in candidates.items() if v is not None]
        missing = [k for k, v in candidates.items() if v is None]
        return available, missing


_service: ActivityService | None = None


def get_activity_service() -> ActivityService:
    global _service
    if _service is None:
        _service = ActivityService()
    return _service
