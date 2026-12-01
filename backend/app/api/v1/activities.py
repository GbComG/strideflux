"""训练记录端点（Phase 1 最小 CRUD + 分页 + 统一错误结构）。"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import APIRouter, Query, Request, Response, status
from fastapi.routing import APIRoute

from app.schemas.activity_link import LinkCandidatePage, LinkDecision, LinkHistory, LinkHistoryItem
from app.services import activity_link
from app.api.v1.deps import CurrentUser, DbSession
from app.repository import activities as repo
from app.schemas.activity import (
    ActivityCreate,
    ActivityDetailOut,
    ActivityOut,
    ActivityPatch,
    ActivityQuery,
    LapOut,
)
from app.models.activity import Activity
from app.schemas.common import Page
from app.services.activities import (
    activity_source_metrics,
    coros_lap_groups,
    garmin_lap_metrics,
    get_activity_service,
)
from app.services.hr_zones import compute_hr_zones, display_zones

router = APIRouter(tags=["activities"])


class _ActivityWriteRequest(Request):
    async def json(self) -> Any:
        payload = await super().json()
        if not isinstance(payload, dict):
            return payload

        decimal_fields = [name for name in ("avg_hr", "max_hr") if isinstance(payload.get(name), float)]
        if decimal_fields:
            # Use the original literals for HR and keep Starlette's decoding for other fields.
            source = json.loads(await self.body(), parse_float=str)
            for name in decimal_fields:
                literal = source[name]
                if isinstance(literal, str):
                    try:
                        payload[name] = Decimal(literal)
                    except InvalidOperation:
                        # An exponent outside Decimal's range also fails field validation.
                        payload[name] = Decimal("NaN")
        return payload


class _ActivityWriteRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            return await handler(_ActivityWriteRequest(request.scope, request.receive))

        return handle


_write_router = APIRouter(route_class=_ActivityWriteRoute)


def _to_out(activity, sources: list[str], source_count: int) -> ActivityOut:
    started_at = activity.started_at
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=UTC)
    return ActivityOut(
        id=activity.id,
        activity_type=activity.activity_type,
        started_at=started_at.astimezone(UTC),
        duration_s=int(activity.duration_s),
        moving_duration_s=int(activity.moving_duration_s) if activity.moving_duration_s is not None else None,
        distance_m=float(activity.distance_m),
        avg_pace_s_per_km=float(activity.avg_pace_s_per_km) if activity.avg_pace_s_per_km is not None else None,
        best_pace_s_per_km=(
            float(activity.best_pace_s_per_km) if activity.best_pace_s_per_km is not None else None
        ),
        avg_hr=activity.avg_hr,
        max_hr=activity.max_hr,
        elevation_gain_m=(
            float(activity.elevation_gain_m) if activity.elevation_gain_m is not None else None
        ),
        title=activity.title,
        source_count=source_count,
        sources=sources,
        is_simulated=bool(activity.is_simulated),
        is_manual_edited=bool(activity.is_manual_edited),
    )


@router.get("/activities", response_model=Page[ActivityOut], summary="训练记录列表（分页 + 多维筛选）")
def list_activities(
    user: CurrentUser,
    db: DbSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    end_exclusive: bool = Query(default=False),
    activity_type: str | None = Query(default=None),
    distance_min: float | None = Query(default=None, ge=0),
    distance_max: float | None = Query(default=None, ge=0),
    pace_min: float | None = Query(default=None, ge=0),
    pace_max: float | None = Query(default=None, ge=0),
    hr_min: int | None = Query(default=None, ge=0),
    hr_max: int | None = Query(default=None, ge=0),
    q: str | None = Query(default=None, max_length=128),
    include_simulated: bool = Query(default=False),
) -> Page[ActivityOut]:
    query = ActivityQuery(
        page=page,
        page_size=page_size,
        start=start,
        end=end,
        end_exclusive=end_exclusive,
        activity_type=activity_type,
        distance_min=distance_min,
        distance_max=distance_max,
        pace_min=pace_min,
        pace_max=pace_max,
        hr_min=hr_min,
        hr_max=hr_max,
        q=q,
        include_simulated=include_simulated,
    )
    rows, total = get_activity_service().list(user.user_id, db, query)
    items = []
    for row in rows:
        srcs = repo.list_sources_of_activity(user.user_id, db, row.id)
        items.append(_to_out(row, sorted({s.source_type for s in srcs}), len(srcs)))
    return Page[ActivityOut](page=page, page_size=page_size, total=total, items=items)


@_write_router.post(
    "/activities",
    response_model=ActivityOut,
    status_code=status.HTTP_201_CREATED,
    summary="手动新增训练记录",
)
def create_activity(user: CurrentUser, db: DbSession, payload: ActivityCreate) -> ActivityOut:
    activity = get_activity_service().create(user.user_id, db, payload)
    return _to_out(activity, [], 0)



@router.get("/activities/link-candidates", response_model=LinkCandidatePage,
            summary="读取本人待确认的跨来源重复活动候选")
def link_candidates(user: CurrentUser, db: DbSession,
                    offset: int = Query(default=0, ge=0), limit: int = Query(default=30, ge=1, le=50)):
    return activity_link.list_candidates(db, user.user_id, offset, limit)


@router.get("/activities/link-history", response_model=LinkHistory, summary="读取本人活动关联状态")
def link_history(user: CurrentUser, db: DbSession, all_events: bool = False,
                 offset: int = Query(default=0, ge=0), limit: int = Query(default=30, ge=1, le=50)):
    return activity_link.list_history(db, user.user_id, offset, limit, all_events)


@router.post("/activities/{activity_id}/link-decisions", response_model=LinkHistoryItem,
             summary="人工确认、拒绝、撤销、恢复或切换主来源")
def link_decision(user: CurrentUser, db: DbSession, activity_id: int, payload: LinkDecision):
    response = activity_link.decide(db, user.user_id, activity_id, payload)
    db.commit()
    return response


@router.get("/activities/{activity_id}", response_model=ActivityDetailOut, summary="训练详情")
def get_activity(user: CurrentUser, db: DbSession, activity_id: int) -> ActivityDetailOut:
    service = get_activity_service()
    activity = service.get(user.user_id, db, activity_id)
    srcs = repo.list_sources_of_activity(user.user_id, db, activity_id)
    available, missing = service.available_fields(user.user_id, db, activity)
    base = _to_out(activity, sorted({s.source_type for s in srcs}), len(srcs))
    hr_zones = None
    from app.repository import users as users_repo

    profile = users_repo.get_profile(user.user_id, db)
    if profile is not None:
        try:
            hr_zones = display_zones(compute_hr_zones(profile))
        except ValueError:
            hr_zones = None
    return ActivityDetailOut(
        **base.model_dump(),
        calories=activity.calories,
        elevation_loss_m=(
            float(activity.elevation_loss_m) if activity.elevation_loss_m is not None else None
        ),
        note=activity.note,
        **activity_source_metrics(activity),
        available_fields=available,
        missing_fields=missing,
        hr_zones=hr_zones,
    )


@_write_router.patch("/activities/{activity_id}", response_model=ActivityOut, summary="编辑训练记录")
def patch_activity(user: CurrentUser, db: DbSession, activity_id: int, payload: ActivityPatch) -> ActivityOut:
    activity = get_activity_service().update(user.user_id, db, activity_id, payload)
    srcs = repo.list_sources_of_activity(user.user_id, db, activity_id)
    return _to_out(activity, sorted({s.source_type for s in srcs}), len(srcs))


@router.delete("/activities/{activity_id}", status_code=status.HTTP_204_NO_CONTENT, summary="软删除训练记录")
def delete_activity(user: CurrentUser, db: DbSession, activity_id: int) -> Response:
    get_activity_service().delete(user.user_id, db, activity_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _lap_item(lap) -> dict:  # noqa: ANN001
    payload = LapOut(
        lap_index=lap.lap_index,
        distance_m=float(lap.distance_m),
        duration_s=int(lap.duration_s),
        avg_pace_s_per_km=float(lap.avg_pace_s_per_km) if lap.avg_pace_s_per_km is not None else None,
        avg_hr=lap.avg_hr,
        max_hr=lap.max_hr,
    ).model_dump()
    return payload


@router.get("/activities/{activity_id}/laps", response_model=dict, summary="分段数据")
def list_laps(user: CurrentUser, db: DbSession, activity_id: int) -> dict:
    laps = repo.list_laps(user.user_id, db, activity_id)
    if laps is None:
        from app.core.errors import NotFoundError

        raise NotFoundError(f"训练记录 {activity_id} 不存在或不属于当前用户")
    activity = db.get(Activity, activity_id)
    items = [{**_lap_item(lap), **garmin_lap_metrics(activity, lap)} for lap in laps]
    return {"items": items, **coros_lap_groups(activity)}


@router.get("/activities/{activity_id}/streams", response_model=dict, summary="采样曲线/轨迹（自动抽稀）")
def list_streams(
    user: CurrentUser,
    db: DbSession,
    activity_id: int,
    type_: str = Query(default="gps", alias="type"),
    max_points: int = Query(default=500, ge=1, le=2000),
) -> dict:
    rows = repo.list_streams(user.user_id, db, activity_id, type_, max_points)
    if rows is None:
        from app.core.errors import NotFoundError

        raise NotFoundError(f"训练记录 {activity_id} 不存在或不属于当前用户")
    return {
        "activity_id": activity_id,
        "stream_type": type_,
        "sampled": True,
        "original_points": len(rows),
        "points": [
            {
                "t": int(row.t_offset_s or 0),
                "v": float(row.value) if row.value is not None else None,
                "lat": float(row.lat) if row.lat is not None else None,
                "lon": float(row.lon) if row.lon is not None else None,
            }
            for row in rows
        ],
    }


router.include_router(_write_router)
