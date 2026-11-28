"""Rank candidates and record explicitly approved activity links."""

from collections import Counter
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError, ValidationAppError
from app.models.activity import Activity
from app.models.training_plan import TrainingPlan, TrainingPlanSession
from app.repository import training_plans as repo
from app.repository.activities import get_recorded_activities, list_activities
from app.schemas.activity import ActivityQuery
from app.schemas.training_plans import (
    MatchCandidate, MatchEvidence, MatchPlanAction, PlanMatchPreview, SessionMatchPreview,
)
from app.services.analysis import RUNNING_ACTIVITY_TYPES, resolve_user_timezone

_ACTIVITY_LIMIT = 200
_AMBIGUITY_MARGIN = 5


def _proximity(actual: float | int | None, target: int | None, weight: int) -> int:
    if actual is None or target is None:
        return 0
    difference = abs(float(actual) - target) / target
    return round(weight * max(0.0, 1.0 - difference))


def _candidate(session: TrainingPlanSession, activity: Activity, tz: ZoneInfo) -> MatchCandidate | None:
    local_date = activity.started_at.replace(tzinfo=UTC).astimezone(tz).date()
    days = abs((local_date - session.session_date).days)
    if days > 1:
        return None
    if session.session_type == activity.activity_type:
        type_points = 30
    elif (session.session_type in RUNNING_ACTIVITY_TYPES or session.session_type == "race") and (
        activity.activity_type in RUNNING_ACTIVITY_TYPES
    ):
        type_points = 22
    else:
        return None
    date_points = 30 if days == 0 else 15
    distance_points = _proximity(activity.distance_m, session.target_distance_m, 20)
    duration_points = _proximity(activity.duration_s, session.target_duration_s, 15)
    pace_points = _proximity(activity.avg_pace_s_per_km, session.target_pace_s_per_km, 5)
    return MatchCandidate(
        activity_id=activity.id, local_date=local_date, activity_type=activity.activity_type,
        score=date_points + type_points + distance_points + duration_points + pace_points,
        date_points=date_points, type_points=type_points, distance_points=distance_points,
        duration_points=duration_points, pace_points=pace_points,
    )


def preview_plan_matches(user_id: int, db: Session, plan_id: int, week_index: int) -> PlanMatchPreview:
    plan = repo.get_plan(user_id, db, plan_id)
    week = repo.get_plan_week(user_id, db, plan_id, week_index)
    if plan is None or week is None:
        raise NotFoundError("计划周次不存在")
    if plan.status != "active":
        raise ConflictError("只有已激活计划可预览实跑匹配", code="PLAN_STATE_CONFLICT")

    sessions = [session for session in repo.plan_sessions(user_id, db, [week.id]) if session.session_type != "rest"]
    if not sessions:
        return PlanMatchPreview(plan_id=plan_id, week_index=week_index, sessions=[])
    tz = ZoneInfo(resolve_user_timezone(user_id, db))
    try:
        start = datetime.combine(week.week_start - timedelta(days=1), time.min, tz)
        end = datetime.combine(week.week_end + timedelta(days=1), time.max, tz)
    except OverflowError as exc:
        raise ValidationAppError("计划周次超出活动查询日期范围") from exc
    records, total = list_activities(user_id, db, ActivityQuery(start=start, end=end, page_size=_ACTIVITY_LIMIT))
    if total > _ACTIVITY_LIMIT:
        raise ConflictError("本周活动过多，无法给出完整候选", code="PLAN_ACTIVITY_WINDOW_LIMIT")

    rankings = []
    for session in sessions:
        candidates = sorted(
            (candidate for activity in records if (candidate := _candidate(session, activity, tz)) is not None),
            key=lambda candidate: (-candidate.score, candidate.activity_id),
        )
        rankings.append(candidates[:3])
    top_counts = Counter(candidates[0].activity_id for candidates in rankings if candidates)

    outcomes = []
    for session, candidates in zip(sessions, rankings):
        status = "unmatched"
        if candidates:
            close_scores = len(candidates) > 1 and candidates[0].score - candidates[1].score <= _AMBIGUITY_MARGIN
            status = "ambiguous" if close_scores or top_counts[candidates[0].activity_id] > 1 else "candidate"
        outcomes.append(SessionMatchPreview(session_id=session.id, status=status, candidates=candidates))
    return PlanMatchPreview(plan_id=plan_id, week_index=week_index, sessions=outcomes)


def prepare_match(
    user_id: int, db: Session, plan: TrainingPlan, intent: MatchPlanAction,
) -> tuple[TrainingPlanSession, MatchEvidence | None]:
    session = repo.get_plan_session(user_id, db, plan.id, intent.session_id)
    if session is None:
        raise NotFoundError("训练课次不存在")
    if plan.status != "active" or session.session_type == "rest":
        raise ConflictError("只有已激活计划的训练课次可以匹配", code="PLAN_MATCH_STATE")
    if session.match_revision != intent.match_revision:
        raise ConflictError("课次匹配已经变化，请刷新", code="PLAN_MATCH_STALE")
    if intent.activity_id is None:
        return session, None

    activity = get_recorded_activities(user_id, db, {intent.activity_id}).get(intent.activity_id)
    if activity is None:
        raise NotFoundError("活动不存在")
    occupied = repo.session_by_activity(user_id, db, activity.id)
    if occupied is not None and occupied.id != session.id:
        raise ConflictError("活动已绑定其他课次，请先取消原匹配", code="PLAN_ACTIVITY_ALREADY_MATCHED")
    candidate = _candidate(session, activity, ZoneInfo(resolve_user_timezone(user_id, db)))
    if candidate is None:
        raise ConflictError("活动已不符合候选日期或课型", code="PLAN_MATCH_INELIGIBLE")
    return session, MatchEvidence(
        candidate=candidate, distance_m=activity.distance_m, duration_s=activity.duration_s,
        avg_pace_s_per_km=activity.avg_pace_s_per_km,
    )


def apply_match(
    user_id: int, db: Session, plan: TrainingPlan, intent: MatchPlanAction,
) -> dict | None:
    session, evidence = prepare_match(user_id, db, plan, intent)
    if session.matched_activity_id == intent.activity_id and (intent.activity_id is not None or session.match_evidence is None):
        return None
    before = session.match_evidence
    after = evidence.model_dump(mode="json") if evidence is not None else None
    session.matched_activity_id = intent.activity_id
    session.match_evidence = after
    session.match_revision += 1
    return {"session_id": session.id, "match_revision": session.match_revision, "before": before, "after": after}
