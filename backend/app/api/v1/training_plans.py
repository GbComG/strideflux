"""Read-only proposal preview and explicitly approved plan actions."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Query, Response

from app.api.v1.deps import CurrentUser, DbSession
from app.repository import training_plans as repo
from app.schemas.training_plans import (
    ApplyPlanAction, PlanAction, PlanApproval, PlanDetail, PlanMatchPreview, PlanPage, PlanPreviewRequest, PlanPreviewResponse, WeekProgress,
)
from app.services.training_plan_matches import preview_plan_matches
from app.services.training_plan_progress import read_week_progress
from app.services.training_plans import (
    apply_plan_action, get_training_plan, issue_plan_approval, list_training_plans, preview_training_plan,
)

router = APIRouter(prefix="/agent/plans", tags=["agent"])
_Id = Annotated[int, Path(ge=1, le=2**63 - 1)]


@router.post("/preview", response_model=PlanPreviewResponse, summary="预览本人训练计划草案")
def preview(user: CurrentUser, db: DbSession, draft: PlanPreviewRequest) -> PlanPreviewResponse:
    return preview_training_plan(user.user_id, db, draft)


@router.post("/approvals", response_model=PlanApproval, status_code=201, summary="为指定计划操作签发一次性授权")
def approve(user: CurrentUser, db: DbSession, response: Response, intent: PlanAction) -> PlanApproval:
    result = issue_plan_approval(user.user_id, db, intent)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/actions", response_model=PlanDetail, summary="消费授权以更新计划或管理实跑匹配")
def apply(user: CurrentUser, db: DbSession, payload: ApplyPlanAction) -> PlanDetail:
    result = apply_plan_action(user.user_id, db, payload.intent, payload.approval_token.get_secret_value())
    db.commit()
    return result


@router.get("", response_model=PlanPage, summary="分页读取本人训练计划")
def list_plans(
    user: CurrentUser, db: DbSession, limit: Annotated[int, Query(ge=1, le=50)] = 20,
    before_id: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
) -> PlanPage:
    return list_training_plans(user.user_id, db, limit, before_id)


@router.get("/by-request/{request_key}", response_model=PlanDetail | None, summary="读取已保存的草案")
def by_request(user: CurrentUser, db: DbSession, request_key: UUID) -> PlanDetail | None:
    plan = repo.plan_by_request(user.user_id, db, str(request_key))
    return get_training_plan(user.user_id, db, plan.id) if plan else None


@router.get("/{plan_id}", response_model=PlanDetail, summary="读取本人计划、周次与课次")
def detail(user: CurrentUser, db: DbSession, plan_id: _Id) -> PlanDetail:
    return get_training_plan(user.user_id, db, plan_id)



@router.get("/{plan_id}/weeks/{week_index}/match-preview", response_model=PlanMatchPreview,
            summary="预览已激活计划周的实跑候选")
def match_preview(
    user: CurrentUser, db: DbSession, plan_id: _Id, week_index: Annotated[int, Path(ge=1, le=52)],
) -> PlanMatchPreview:
    return preview_plan_matches(user.user_id, db, plan_id, week_index)



@router.get("/{plan_id}/weeks/{week_index}/progress", response_model=WeekProgress, summary="读取周计划与课次完成度")
def progress(
    user: CurrentUser, db: DbSession, plan_id: _Id, week_index: Annotated[int, Path(ge=1, le=52)],
) -> WeekProgress:
    return read_week_progress(user.user_id, db, plan_id, week_index)

