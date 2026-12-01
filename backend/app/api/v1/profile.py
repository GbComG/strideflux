"""身体指标档案端点：集中在系统设置中维护（D-18）。"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.deps import CurrentUser, DbSession
from app.repository import users as users_repo
from app.schemas.user import HrZone, ProfileIn, ProfileOut
from app.services.hr_zones import DEFAULT_HR_ZONE_MODEL, zone_model

router = APIRouter(tags=["profile"])


def _to_out(row) -> ProfileOut:
    zones = None
    if row is not None and row.hr_zones_json:
        zones = [HrZone(**z) for z in row.hr_zones_json] if isinstance(row.hr_zones_json, list) else None
    return ProfileOut(
        display_name=row.display_name if row else None,
        weight_kg=float(row.weight_kg) if row is not None and row.weight_kg is not None else None,
        height_cm=row.height_cm if row else None,
        birth_year=row.birth_year if row else None,
        hr_max=row.hr_max if row else None,
        hr_rest=row.hr_rest if row else None,
        hr_lthr=row.hr_lthr if row else None,
        timezone=row.timezone if row else "Asia/Shanghai",
        hr_zone_model=zone_model(row) if row else DEFAULT_HR_ZONE_MODEL,
        hr_zones=zones,
        preferred_units=row.preferred_units if row else "metric",
        week_start=row.week_start if row else 1,
        exclude_simulated=bool(row.exclude_simulated) if row else True,
        custom_activity_types=row.custom_activity_types if row else None,
    )


@router.get("/profile/me", response_model=ProfileOut, summary="读取身体指标与偏好")
def get_profile(user: CurrentUser, db: DbSession) -> ProfileOut:
    return _to_out(users_repo.get_profile(user.user_id, db))


@router.put("/profile/me", response_model=ProfileOut, summary="更新身体指标（心率区间前置条件）")
def put_profile(user: CurrentUser, db: DbSession, payload: ProfileIn) -> ProfileOut:
    data = payload.model_dump(exclude_unset=True, exclude_none=True)
    zones = data.pop("hr_zones", None)
    if zones is not None:
        data["hr_zones_json"] = [z if isinstance(z, dict) else z.model_dump() for z in zones]
    row = users_repo.upsert_profile(user.user_id, db, data)
    return _to_out(row)
