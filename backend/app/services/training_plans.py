"""Project planned values without treating them as completed activity data."""

import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import compare_digest, token_urlsafe
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError
from app.models.training_plan import (
    AgentActionConfirmation, AgentActionEvent, TrainingPlan, TrainingPlanSession, TrainingPlanWeek,
)
from app.repository import training_plans as repo
from app.repository.training_memory import get_confirmed_goal, lock_owner
from app.schemas.training_plans import (
    ChangePlanAction, MatchPlanAction, PlanAction, PlanApproval, PlanDetail, PlanPage, PlanPreviewRequest, PlanPreviewResponse,
    PlanSummary, PlanWeekPreview, SavePlanAction, SavedPlanSession, SavedPlanWeek,
)
from app.services.analysis import RUNNING_ACTIVITY_TYPES, resolve_user_timezone
from app.services.training_plan_matches import apply_match, prepare_match


def preview_training_plan(user_id: int, db: Session, draft: PlanPreviewRequest) -> PlanPreviewResponse:
    goal_version = _goal_version(user_id, db, draft)

    weeks = []
    for index, week in enumerate(draft.weeks, start=1):
        rest_count = sum(session.session_type == "rest" for session in week.sessions)
        # Race targets are running distances. Other sports do not count toward running volume.
        distances = [
            session.target_distance_m for session in week.sessions
            if session.session_type in RUNNING_ACTIVITY_TYPES or session.session_type == "race"
        ]
        running_distance = None if None in distances else sum(n for n in distances if n is not None)
        difference = None
        if running_distance is not None and week.volume_target_m is not None:
            difference = week.volume_target_m - running_distance
        weeks.append(PlanWeekPreview(
            week_index=index, week_start=week.week_start, week_end=week.week_end,
            scheduled_sessions=len(week.sessions) - rest_count, rest_sessions=rest_count,
            volume_target_m=week.volume_target_m, planned_running_distance_m=running_distance,
            difference_to_volume_target_m=difference,
        ))
    return PlanPreviewResponse(
        draft=draft, goal_version=goal_version,
        start_date=draft.weeks[0].week_start, end_date=draft.weeks[-1].week_end, weeks=weeks,
    )



_EXPECTED_STATE = {"confirm": "draft", "activate": "confirmed"}
_NEXT_STATE = {"confirm": "confirmed", "activate": "active"}
_APPROVAL_TTL = timedelta(seconds=120)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def _digest(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def _intent_digest(intent: PlanAction) -> str:
    payload = json.dumps(intent.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return _digest(payload)


def _owned_plan(user_id: int, db: Session, plan_id: int) -> TrainingPlan:
    plan = repo.get_plan(user_id, db, plan_id)
    if plan is None:
        raise NotFoundError("训练计划不存在")
    return plan


def _owner_lock(user_id: int, db: Session) -> None:
    if not lock_owner(user_id, db):
        raise NotFoundError("训练计划不存在")


def _goal_version(user_id: int, db: Session, draft: PlanPreviewRequest) -> int | None:
    if draft.goal_id is None:
        return None
    goal = get_confirmed_goal(user_id, db, draft.goal_id)
    if goal is None:
        raise NotFoundError("训练目标不存在或未生效")
    return goal.version


def _validate_transition(user_id: int, db: Session, plan: TrainingPlan, action: str, now: datetime) -> None:
    if plan.status != _EXPECTED_STATE[action]:
        raise ConflictError("训练计划状态已变化", code="PLAN_STATE_CONFLICT")
    if plan.goal_version is not None:
        goal = get_confirmed_goal(user_id, db, plan.goal_id) if plan.goal_id is not None else None
        if goal is None or goal.version != plan.goal_version:
            raise ConflictError("关联的训练目标版本已变化", code="PLAN_GOAL_CHANGED")
    if action == "activate":
        local_date = now.replace(tzinfo=UTC).astimezone(ZoneInfo(resolve_user_timezone(user_id, db))).date()
        if plan.end_date < local_date:
            raise ConflictError("训练计划已结束，无法激活", code="PLAN_EXPIRED")


def issue_plan_approval(user_id: int, db: Session, intent: PlanAction) -> PlanApproval:
    _owner_lock(user_id, db)
    now = _now()
    if isinstance(intent, SavePlanAction):
        expected_version = _goal_version(user_id, db, intent.draft)
    else:
        plan = _owned_plan(user_id, db, intent.plan_id)
        if isinstance(intent, MatchPlanAction):
            prepare_match(user_id, db, plan, intent)
        else:
            _validate_transition(user_id, db, plan, intent.action, now)
        expected_version = plan.version

    token = token_urlsafe(32)
    expiry = now + _APPROVAL_TTL
    db.add(AgentActionConfirmation(
        user_id=user_id, action=intent.action, token_sha256=_digest(token), payload_sha256=_intent_digest(intent),
        expected_version=expected_version, expires_at=expiry,
    ))
    return PlanApproval(approval_token=token, expires_at=expiry.replace(tzinfo=UTC))


def _save(user_id: int, db: Session, intent: SavePlanAction, approval: AgentActionConfirmation, now: datetime) -> tuple[TrainingPlan, bool]:
    key = str(intent.request_key)
    existing = repo.plan_by_request(user_id, db, key)
    if existing is not None:
        if existing.request_sha256 != approval.payload_sha256:
            raise ConflictError("请求标识已用于不同草案", code="PLAN_REQUEST_CONFLICT")
        return existing, False

    draft = intent.draft
    try:
        goal_version = _goal_version(user_id, db, draft)
    except NotFoundError as exc:
        raise ConflictError("训练目标版本已变化", code="PLAN_GOAL_CHANGED") from exc
    if goal_version != approval.expected_version:
        raise ConflictError("训练目标版本已变化", code="PLAN_GOAL_CHANGED")
    plan = TrainingPlan(
        user_id=user_id, goal_id=draft.goal_id, goal_version=approval.expected_version, plan_group_key=str(uuid4()),
        version=1, request_key=key, request_sha256=approval.payload_sha256, title=draft.title,
        cycle_phase=draft.cycle_phase, status="draft", start_date=draft.weeks[0].week_start,
        end_date=draft.weeks[-1].week_end, created_at=now,
    )
    db.add(plan)
    db.flush()
    weeks = [
        TrainingPlanWeek(user_id=user_id, plan_id=plan.id, week_index=index, **week.model_dump(exclude={"sessions"}))
        for index, week in enumerate(draft.weeks, start=1)
    ]
    db.add_all(weeks)
    db.flush()
    db.add_all([
        TrainingPlanSession(user_id=user_id, week_id=week.id, session_index=index, **session.model_dump())
        for week, source in zip(weeks, draft.weeks)
        for index, session in enumerate(source.sessions, start=1)
    ])
    return plan, True


def _apply_transition(
    user_id: int, db: Session, intent: ChangePlanAction, approval: AgentActionConfirmation, now: datetime,
) -> tuple[TrainingPlan, str]:
    plan = _owned_plan(user_id, db, intent.plan_id)
    old = plan.status
    if plan.version != approval.expected_version:
        raise ConflictError("训练计划版本已变化", code="PLAN_STATE_CONFLICT")
    _validate_transition(user_id, db, plan, intent.action, now)
    plan.status = _NEXT_STATE[intent.action]
    if intent.action == "confirm":
        plan.confirmed_at = now
    else:
        plan.activated_at = now
    return plan, old


def apply_plan_action(user_id: int, db: Session, intent: PlanAction, token: str) -> PlanDetail:
    _owner_lock(user_id, db)
    approval = repo.approval_by_digest(user_id, db, _digest(token))
    if approval is None:
        raise NotFoundError("计划操作授权不存在")
    if approval.action != intent.action or not compare_digest(approval.payload_sha256, _intent_digest(intent)):
        raise ConflictError("计划操作与授权不匹配", code="PLAN_APPROVAL_MISMATCH")
    if approval.consumed_at is not None:
        if approval.result_plan_id is None:
            raise NotFoundError("训练计划不存在")
        return get_training_plan(user_id, db, approval.result_plan_id)

    now = _now()
    if approval.expires_at <= now:
        raise ConflictError("计划操作授权已过期", code="PLAN_APPROVAL_EXPIRED")
    details = None
    if isinstance(intent, SavePlanAction):
        plan, changed = _save(user_id, db, intent, approval, now)
        previous = None
    elif isinstance(intent, MatchPlanAction):
        plan = _owned_plan(user_id, db, intent.plan_id)
        if plan.version != approval.expected_version:
            raise ConflictError("训练计划版本已变化", code="PLAN_STATE_CONFLICT")
        details = apply_match(user_id, db, plan, intent)
        changed = details is not None
        previous = plan.status
    else:
        plan, previous = _apply_transition(user_id, db, intent, approval, now)
        changed = True
    approval.consumed_at = now
    approval.result_plan_id = plan.id
    if changed:
        db.add(AgentActionEvent(
            user_id=user_id, plan_id=plan.id, confirmation_id=approval.id, action=intent.action,
            from_status=previous, to_status=plan.status, created_at=now, details_json=details,
        ))
    db.flush()
    return get_training_plan(user_id, db, plan.id)


def _summary(plan: TrainingPlan) -> PlanSummary:
    values = {name: getattr(plan, name) for name in PlanSummary.model_fields}
    for key in ("created_at", "confirmed_at", "activated_at"):
        if values[key] is not None:
            values[key] = values[key].replace(tzinfo=UTC)
    return PlanSummary(**values)


def get_training_plan(user_id: int, db: Session, plan_id: int) -> PlanDetail:
    plan = _owned_plan(user_id, db, plan_id)
    weeks = repo.plan_weeks(user_id, db, plan.id)
    by_week: dict[int, list[SavedPlanSession]] = {}
    for session in repo.plan_sessions(user_id, db, [week.id for week in weeks]):
        by_week.setdefault(session.week_id, []).append(SavedPlanSession.model_validate(session, from_attributes=True))
    detail = [
        SavedPlanWeek(**{name: getattr(week, name) for name in SavedPlanWeek.model_fields if name != "sessions"},
                      sessions=by_week.get(week.id, []))
        for week in weeks
    ]
    return PlanDetail(**_summary(plan).model_dump(), weeks=detail)


def list_training_plans(user_id: int, db: Session, limit: int, before_id: int | None) -> PlanPage:
    rows = repo.list_plans(user_id, db, limit + 1, before_id)
    return PlanPage(items=[_summary(row) for row in rows[:limit]],
                    next_before_id=rows[limit - 1].id if len(rows) > limit else None)

