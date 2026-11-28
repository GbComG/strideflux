"""All plan and approval queries are owner scoped."""

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.training_plan import AgentActionConfirmation, TrainingPlan, TrainingPlanSession, TrainingPlanWeek
from app.repository.base import scoped


def get_plan(user_id: int, db: Session, plan_id: int) -> TrainingPlan | None:
    return db.scalar(scoped(user_id, select(TrainingPlan), TrainingPlan).where(TrainingPlan.id == plan_id))


def list_plans(user_id: int, db: Session, limit: int, before_id: int | None) -> list[TrainingPlan]:
    query = scoped(user_id, select(TrainingPlan), TrainingPlan)
    if before_id is not None:
        query = query.where(TrainingPlan.id < before_id)
    return list(db.scalars(query.order_by(TrainingPlan.id.desc()).limit(limit)))


def plans_on_date(user_id: int, db: Session, day: date, *, limit: int) -> list[TrainingPlan]:
    model = TrainingPlan
    query = scoped(user_id, select(model), model).where(
        model.status == "active", model.start_date <= day, model.end_date >= day,
    )
    return list(db.scalars(query.order_by(model.id).limit(limit)))


def plan_by_request(user_id: int, db: Session, request_key: str) -> TrainingPlan | None:
    query = scoped(user_id, select(TrainingPlan), TrainingPlan).where(TrainingPlan.request_key == request_key)
    return db.scalar(query)


def approval_by_digest(user_id: int, db: Session, digest: str) -> AgentActionConfirmation | None:
    model = AgentActionConfirmation
    return db.scalar(scoped(user_id, select(model), model).where(model.token_sha256 == digest))


def plan_weeks(user_id: int, db: Session, plan_id: int) -> list[TrainingPlanWeek]:
    model = TrainingPlanWeek
    query = scoped(user_id, select(model), model).where(model.plan_id == plan_id)
    return list(db.scalars(query.order_by(model.week_index)))


def plan_sessions(user_id: int, db: Session, week_ids: list[int]) -> list[TrainingPlanSession]:
    model = TrainingPlanSession
    query = scoped(user_id, select(model), model).where(model.week_id.in_(week_ids))
    return list(db.scalars(query.order_by(model.week_id, model.session_index)))



def get_plan_week(user_id: int, db: Session, plan_id: int, week_index: int) -> TrainingPlanWeek | None:
    model = TrainingPlanWeek
    return db.scalar(scoped(user_id, select(model), model).where(model.plan_id == plan_id, model.week_index == week_index))


def get_plan_session(user_id: int, db: Session, plan_id: int, session_id: int) -> TrainingPlanSession | None:
    model = TrainingPlanSession
    query = select(model).join(
        TrainingPlanWeek, (TrainingPlanWeek.id == model.week_id) & (TrainingPlanWeek.user_id == model.user_id),
    )
    return db.scalar(scoped(user_id, query, model).where(TrainingPlanWeek.plan_id == plan_id, model.id == session_id))


def session_by_activity(user_id: int, db: Session, activity_id: int) -> TrainingPlanSession | None:
    model = TrainingPlanSession
    return db.scalar(scoped(user_id, select(model), model).where(model.matched_activity_id == activity_id))

