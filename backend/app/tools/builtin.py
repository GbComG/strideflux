"""内置只读工具：活动查询 + 单次详情 + B1 共享统计。

三个 handler 都只是薄适配：校验参数、注入用户身份并调用既有 Service/Repository，
不在工具层复制任何统计公式，也不暴露任何写入能力。
"""

from __future__ import annotations

from typing import Any

from app.core.context import UserContext
from app.core.db import SessionLocal
from app.schemas.activity import ActivityQuery
from app.services.activities import (
    activity_source_metrics,
    coros_lap_groups,
    garmin_lap_metrics,
    get_activity_service,
)
from app.services.activity_link import list_candidates
from app.services.analysis import get_analysis_service
from app.services.km_splits import km_splits
from app.repository import activities as activities_repo
from app.tools.registry import ToolRegistry, ToolSpec
from app.tools.professional import register_professional_tools

ACTIVITIES_QUERY_PARAMS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "start": {"type": "string", "format": "date-time", "description": "起始时间（含），ISO 8601 带时区"},
        "end": {"type": "string", "format": "date-time", "description": "结束时间（含），ISO 8601 带时区"},
        "activity_type": {
            "type": "string",
            "description": "训练类型：running / trail_running / treadmill_running / hiking / strength_training",
        },
        "include_simulated": {"type": "boolean", "default": False},
        "page": {"type": "integer", "minimum": 1, "default": 1},
        "page_size": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
    },
    "additionalProperties": False,
}

ACTIVITY_DETAIL_PARAMS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "activity_id": {"type": "integer", "minimum": 1, "description": "训练记录 ID（来自 activities_query）"},
        "km_splits": {
            "type": "boolean",
            "default": False,
            "description": (
                "true=额外返回按 1 km 折算的分段（由已存圈数据按距离加权计算，"
                "每个分段列出所用圈号与权重）。圈长不是 1 km（如 400 m 跑道）时用它，"
                "不要自己拿全量圈做区间聚合。"
            ),
        },
        "activity_ids": {
            "type": "array",
            "items": {"type": "integer", "minimum": 1},
            "maxItems": 20,
            "description": "批量模式：一次取多次训练的紧凑摘要（最多 20 个），避免逐条调用。",
        },
    },
    "required": [],
    "additionalProperties": False,
}

STATS_COMPUTE_PARAMS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "metric": {
            "type": "string",
            "enum": ["summary", "volume"],
            "description": (
                "summary=区间总量/次数/时长/平均配速/平均心率（按活动总耗时加权）；"
                "volume=按周期分桶的跑量与配速/心率变化"
            ),
        },
        "range": {
            "type": "string",
            "enum": ["7d", "30d", "90d", "week", "month", "year", "custom"],
            "default": "30d",
        },
        "start": {"type": "string", "format": "date-time", "description": "range=custom 时必填（含）"},
        "end": {"type": "string", "format": "date-time", "description": "range=custom 时必填（含）"},
        "as_of": {"type": "string", "format": "date-time", "description": "冻结本次统计的时点"},
        "include_simulated": {"type": "boolean", "default": False},
        "group_by": {"type": "string", "enum": ["day", "week", "month", "year"], "default": "week"},
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": 50,
            "description": "仅 metric=summary：在区间内只统计最近 N 次（用于“最近 N 次跑步”）",
        },
    },
    "required": ["metric"],
    "additionalProperties": False,
}


def _iso_utc(value) -> str:
    return value.isoformat() + "Z"


def _activities_query(user_ctx: UserContext, max_items: int = 100, **kwargs: Any) -> dict[str, Any]:
    query = ActivityQuery(
        page=kwargs.get("page", 1),
        page_size=kwargs.get("page_size", 20),
        start=kwargs.get("start"),
        end=kwargs.get("end"),
        activity_type=kwargs.get("activity_type"),
        include_simulated=kwargs.get("include_simulated", False),
    )
    db = SessionLocal()
    try:
        rows, total = get_activity_service().list(user_ctx.user_id, db, query)
        items = [
            {
                "id": row.id,
                "activity_type": row.activity_type,
                "started_at": _iso_utc(row.started_at),
                "duration_s": int(row.duration_s),
                "moving_duration_s": (
                    int(row.moving_duration_s) if row.moving_duration_s is not None else None
                ),
                "distance_m": float(row.distance_m),
                "distance_km": round(float(row.distance_m) / 1000.0, 3),
                "avg_pace_s_per_km": (
                    float(row.avg_pace_s_per_km) if row.avg_pace_s_per_km is not None else None
                ),
                "avg_cadence_spm": activity_source_metrics(row)["avg_cadence_spm"],
                "avg_hr": row.avg_hr,
                "max_hr": row.max_hr,
                "title": row.title,
                "sources": sorted({source.source_type for source in row.sources}),
                "is_simulated": bool(row.is_simulated),
            }
            for row in rows
        ]
        return {
            "page": query.page,
            "page_size": query.page_size,
            "total": total,
            "order": "started_at desc",
            "items": items,
            "meta": {
                "data_source": "database",
                "sample_size": len(items),
                "includes_simulated": query.include_simulated,
                "possible_duplicate": bool(list_candidates(
                    db, user_ctx.user_id, limit=50, activity_ids=[row.id for row in rows]
                ).items),
                "metric_definitions": ["02 §9"],
            },
        }
    finally:
        db.close()


def _activity_detail(user_ctx: UserContext, max_items: int = 500, **kwargs: Any) -> dict[str, Any]:
    batch = kwargs.get("activity_ids")
    if batch:
        # 批量模式：只回紧凑摘要，避免把 20 条完整详情塞进上下文。
        ids = [int(value) for value in list(batch)[:20]]
        with SessionLocal() as db:
            service = get_activity_service()
            items = []
            for activity_id in ids:
                try:
                    activity = service.get(user_ctx.user_id, db, activity_id)
                except Exception:  # noqa: BLE001 - 单条不存在不影响其余
                    items.append({"id": activity_id, "status": "not_found"})
                    continue
                laps = activities_repo.list_laps(user_ctx.user_id, db, activity_id) or []
                items.append({
                    "id": activity.id,
                    "status": "ok",
                    "activity_type": activity.activity_type,
                    "started_at": _iso_utc(activity.started_at),
                    "distance_km": round(float(activity.distance_m) / 1000.0, 3),
                    "duration_s": int(activity.duration_s),
                    "avg_pace_s_per_km": (
                        float(activity.avg_pace_s_per_km)
                        if activity.avg_pace_s_per_km is not None else None),
                    "avg_hr": activity.avg_hr,
                    "lap_count": len(laps),
                    "detail_status": ("substructures_available" if laps
                                      else "no_laps_or_vendor_detail"),
                })
        return {"mode": "batch", "count": len(items), "items": items,
                "meta": {"data_source": "database"}}

    activity_id = kwargs.get("activity_id")
    if activity_id is None:
        raise ValueError("activity_id 或 activity_ids 至少要给一个")
    db = SessionLocal()
    try:
        service = get_activity_service()
        activity = service.get(user_ctx.user_id, db, activity_id)
        available, missing = service.available_fields(user_ctx.user_id, db, activity)
        sources = activities_repo.list_sources_of_activity(user_ctx.user_id, db, activity_id)
        laps = activities_repo.list_laps(user_ctx.user_id, db, activity_id) or []
        extras = activity.raw_extras or {}
        km_splits_result = km_splits([
            {
                "lap_index": lap.lap_index,
                "distance_m": float(lap.distance_m),
                "duration_s": int(lap.duration_s),
                "avg_pace_s_per_km": (
                    float(lap.avg_pace_s_per_km) if lap.avg_pace_s_per_km is not None else None),
                "avg_hr": lap.avg_hr,
                "max_hr": lap.max_hr,
            }
            for lap in laps
        ]) if kwargs.get("km_splits") else None
        return {
            "id": activity.id,
            "activity_type": activity.activity_type,
            "started_at": _iso_utc(activity.started_at),
            "tz_offset_min": activity.tz_offset_min,
            "duration_s": int(activity.duration_s),
            "moving_duration_s": (
                int(activity.moving_duration_s) if activity.moving_duration_s is not None else None
            ),
            "distance_m": float(activity.distance_m),
            "distance_km": round(float(activity.distance_m) / 1000.0, 3),
            "avg_pace_s_per_km": (
                float(activity.avg_pace_s_per_km) if activity.avg_pace_s_per_km is not None else None
            ),
            "best_pace_s_per_km": (
                float(activity.best_pace_s_per_km) if activity.best_pace_s_per_km is not None else None
            ),
            "avg_hr": activity.avg_hr,
            "max_hr": activity.max_hr,
            "elevation_gain_m": (
                float(activity.elevation_gain_m) if activity.elevation_gain_m is not None else None
            ),
            "elevation_loss_m": (
                float(activity.elevation_loss_m) if activity.elevation_loss_m is not None else None
            ),
            "calories": activity.calories,
            "title": activity.title,
            "note": activity.note,
            "is_simulated": bool(activity.is_simulated),
            "is_manual_edited": bool(activity.is_manual_edited),
            "sources": [
                {"source_type": source.source_type, "source_name": source.source_name}
                for source in sources
            ],
            **{key: value for key, value in activity_source_metrics(activity).items() if value is not None},
            **coros_lap_groups(activity),
            "laps": [
                {
                    "lap_index": lap.lap_index,
                    "distance_m": float(lap.distance_m),
                    "duration_s": int(lap.duration_s),
                    "avg_pace_s_per_km": (
                        float(lap.avg_pace_s_per_km) if lap.avg_pace_s_per_km is not None else None
                    ),
                    "avg_hr": lap.avg_hr,
                    "max_hr": lap.max_hr,
                    **garmin_lap_metrics(activity, lap),
                }
                for lap in laps[:100]
            ],
            "lap_count": len(laps),
            "laps_truncated": len(laps) > 100,
            **({"km_splits": km_splits_result} if kwargs.get("km_splits") else {}),
            "detail_status": "substructures_available" if (
                laps or extras.get("coros_lap_groups") or extras.get("coros_detail_metrics")
            ) else "no_laps_or_vendor_detail",
            "available_fields": available,
            "missing_fields": missing,
            "meta": {"data_source": "database", "metric_definitions": ["02 §9"]},
        }
    finally:
        db.close()


def _activity_stream(user_ctx: UserContext, *, max_items: int, activity_id: int,
                     stream_type: str | None = None, page_size: int = 50,
                     after_index: int | None = None, mode: str = "samples") -> dict[str, Any]:
    if mode == "summary":
        # 一次拿到所有（或指定）采样流的聚合，避免"看 4 种流调 4 次以上"。
        with SessionLocal() as db:
            activity = get_activity_service().get(user_ctx.user_id, db, activity_id)
            items = activities_repo.stream_summaries(
                user_ctx.user_id, db, activity_id, stream_type or None)
        return {
            "activity_id": activity_id, "started_at": _iso_utc(activity.started_at),
            "mode": "summary", "status": "ok" if items else "no_samples",
            "streams": items,
            "note": "摘要模式不含逐点数据；需要某段明细再用 mode=samples 指定 stream_type",
        }
    if not stream_type:
        raise ValueError("mode=samples 时必须给出 stream_type")
    with SessionLocal() as db:
        activity = get_activity_service().get(user_ctx.user_id, db, activity_id)
        points = activities_repo.page_stream(
            user_ctx.user_id, db, activity_id, stream_type, limit=page_size + 1, after_index=after_index,
        )
        rows = points[:page_size]
        return {
            "activity_id": activity_id, "started_at": _iso_utc(activity.started_at),
            "sources": sorted({source.source_type for source in activity.sources}),
            "stream_type": stream_type, "status": "ok" if rows else "no_samples",
            "items": [{"sample_index": row.sample_index, "t_offset_s": row.t_offset_s,
                       "value": float(row.value) if row.value is not None else None} for row in rows],
            "next_after_index": rows[-1].sample_index if len(points) > page_size else None,
        }



def _stats_compute(user_ctx: UserContext, max_items: int = 500, **kwargs: Any) -> dict[str, Any]:
    metric = kwargs.get("metric")
    db = SessionLocal()
    try:
        service = get_analysis_service()
        common = dict(
            range_key=kwargs.get("range", "30d"),
            start=kwargs.get("start"),
            end=kwargs.get("end"),
            as_of=kwargs.get("as_of"),
            include_simulated=kwargs.get("include_simulated", False),
        )
        if metric == "volume":
            return service.volume(
                user_ctx.user_id,
                db,
                group_by=kwargs.get("group_by", "week"),
                **common,
            )
        return service.summary(
            user_ctx.user_id,
            db,
            limit=kwargs.get("limit"),
            **common,
        )
    finally:
        db.close()


def register_builtin_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name="activities_query",
            description=(
                "按时间范围/类型查询当前用户的训练记录（只读，按开始时间倒序分页）。"
                "用于“最近 N 次训练分别是什么情况”"
            ),
            parameters=ACTIVITIES_QUERY_PARAMS,
            handler=_activities_query,
            permission_scope="user:read",
            timeout_s=15.0,
            max_items=50,
        )
    )
    registry.register(
        ToolSpec(
            name="activity_detail",
            description="按 activity_id 查询单次训练的数据库实际字段（只读；含来源与分段）",
            parameters=ACTIVITY_DETAIL_PARAMS,
            handler=_activity_detail,
            permission_scope="user:read",
            timeout_s=15.0,
            max_items=500,
        )
    )
    registry.register(
        ToolSpec(
            name="stats_compute",
            description=(
                "对当前用户的跑步活动计算可复算统计（只读）："
                "metric=summary 返回区间总量/次数/时长/加权平均配速/加权平均心率，"
                "metric=volume 返回按周期的分桶变化"
            ),
            parameters=STATS_COMPUTE_PARAMS,
            handler=_stats_compute,
            permission_scope="user:read",
            timeout_s=15.0,
            max_items=500,
        )
    )

    registry.register(ToolSpec(
        name="activity_stream", handler=_activity_stream, permission_scope="user:read",
        description=("读取活动采样。mode=summary 一次返回所有流的次数/最小/最大/均值/时间跨度（推荐先看）；"
                     "mode=samples 按 stream_type 分页读逐点数据。空列表表示没有该采样，不代表零。"),
        timeout_s=15.0, max_items=100,
        parameters={
            "type": "object", "required": ["activity_id"],
            "properties": {
                "activity_id": ACTIVITY_DETAIL_PARAMS["properties"]["activity_id"],
                "mode": {"type": "string", "enum": ["samples", "summary"], "default": "samples",
                         "description": "summary=一次返回所有采样流的聚合（推荐先看这个）"},
                "stream_type": {"type": "string", "enum": ["hr", "cadence", "pace", "elev"],
                                "description": "mode=samples 时必填；在 summary 模式下可选，用于过滤"},
                "page_size": {"type": "integer", "minimum": 1, "maximum": 100},
                "after_index": {"type": "integer", "minimum": 0},
            },
        },
    ))
    register_professional_tools(registry)


__all__ = [
    "register_builtin_tools",
    "ACTIVITIES_QUERY_PARAMS",
    "ACTIVITY_DETAIL_PARAMS",
    "STATS_COMPUTE_PARAMS",
]
