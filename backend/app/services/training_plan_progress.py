"""Plan completion derived from confirmed links to the owner's available activities."""

from collections import Counter
from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError
from app.models.activity import Activity
from app.models.training_plan import TrainingPlanSession
from app.repository import training_plans as repo
from app.repository.activities import get_recorded_activities
from app.schemas.training_plans import SessionProgress, WeekProgress
from app.services.analysis import RUNNING_ACTIVITY_TYPES, resolve_user_timezone


def _today(tz: ZoneInfo) -> date:
    return datetime.now(tz).date()


def _within_target(actual: Decimal | int, target: int | None) -> bool:
    return target is None or abs(actual - target) * 5 <= target


def _session_status(session: TrainingPlanSession, activity: Activity | None, today: date, tz: ZoneInfo) -> str:
    if session.session_type == "rest":
        return "rest"
    if activity is None:
        return "missed" if session.session_date < today else "pending"
    local_date = activity.started_at.replace(tzinfo=UTC).astimezone(tz).date()
    type_matches = session.session_type == activity.activity_type or (
        session.session_type == "race" and activity.activity_type in RUNNING_ACTIVITY_TYPES
    )
    if (
        local_date == session.session_date and type_matches
        and _within_target(Decimal(str(activity.distance_m)), session.target_distance_m)
        and _within_target(activity.duration_s, session.target_duration_s)
    ):
        return "completed"
    return "adjusted"


def read_week_progress(user_id: int, db: Session, plan_id: int, week_index: int) -> WeekProgress:
    plan = repo.get_plan(user_id, db, plan_id)
    week = repo.get_plan_week(user_id, db, plan_id, week_index)
    if plan is None or week is None:
        raise NotFoundError("计划周次不存在")
    if plan.status not in {"active", "completed", "archived"}:
        raise ConflictError("计划生效后才可查询执行进度", code="PLAN_STATE_CONFLICT")
    sessions = repo.plan_sessions(user_id, db, [week.id])
    ids = {session.matched_activity_id for session in sessions if session.matched_activity_id is not None}
    activities = get_recorded_activities(user_id, db, ids)
    tz = ZoneInfo(resolve_user_timezone(user_id, db))
    today = _today(tz)
    outcomes = []
    distance = Decimal(0)
    for session in sessions:
        activity = activities.get(session.matched_activity_id) if session.matched_activity_id is not None else None
        if activity is not None and activity.activity_type in RUNNING_ACTIVITY_TYPES:
            distance += Decimal(str(activity.distance_m))
        outcomes.append(SessionProgress(
            session_id=session.id, session_date=session.session_date,
            status=_session_status(session, activity, today, tz),
            matched_activity_id=session.matched_activity_id, match_revision=session.match_revision,
            activity_available=activity is not None, match_evidence=session.match_evidence,
        ))
    counts = Counter(item.status for item in outcomes)
    assessed = counts["completed"] + counts["adjusted"] + counts["missed"]
    return WeekProgress(
        week_index=week_index, as_of_date=today, planned_sessions=len(outcomes) - counts["rest"],
        completed_sessions=counts["completed"], adjusted_sessions=counts["adjusted"],
        missed_sessions=counts["missed"], pending_sessions=counts["pending"],
        completion_rate=counts["completed"] / assessed if assessed else None,
        confirmed_running_distance_m=float(distance), volume_target_m=week.volume_target_m,
        volume_attainment_rate=float(distance / week.volume_target_m) if week.volume_target_m else None,
        sessions=outcomes,
    )

