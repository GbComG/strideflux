"""Persistence operations scoped to the authenticated owner."""

from sqlalchemy import and_, case, exists, or_, select, update
from sqlalchemy.orm import Session

from app.models.model_profile import ModelProfile, ModelRouteAssignment
from app.models.user import User


def serialize_writes(user_id: int, db: Session) -> None:
    # A no-op UPDATE locks the owner row on MySQL and begins the SQLite write transaction.
    db.execute(update(User).where(User.id == user_id).values(updated_at=User.updated_at))


def list_profiles(user_id: int, db: Session) -> list[ModelProfile]:
    return list(db.scalars(select(ModelProfile).where(ModelProfile.user_id == user_id).order_by(ModelProfile.id)))


def has_profiles(user_id: int, db: Session) -> bool:
    return bool(db.scalar(select(exists().where(ModelProfile.user_id == user_id))))


def has_enabled_profile(user_id: int, db: Session) -> bool:
    return bool(db.scalar(select(exists().where(
        ModelProfile.user_id == user_id, ModelProfile.enabled.is_(True),
    ))))


def get_profile(user_id: int, db: Session, profile_id: int) -> ModelProfile | None:
    return db.scalar(select(ModelProfile).where(ModelProfile.user_id == user_id, ModelProfile.id == profile_id))


def routes(user_id: int, db: Session) -> list[ModelRouteAssignment]:
    return list(db.scalars(select(ModelRouteAssignment).where(ModelRouteAssignment.user_id == user_id)))


def route(user_id: int, db: Session, scope: str, agent: str = "", task: str = "") -> ModelRouteAssignment | None:
    return db.scalar(select(ModelRouteAssignment).where(
        ModelRouteAssignment.user_id == user_id, ModelRouteAssignment.scope == scope,
        ModelRouteAssignment.agent_key == agent, ModelRouteAssignment.task_key == task,
    ))


def system_profile(user_id: int, db: Session) -> ModelProfile | None:
    return db.scalar(
        select(ModelProfile).join(ModelRouteAssignment, ModelRouteAssignment.profile_id == ModelProfile.id)
        .where(ModelProfile.user_id == user_id, ModelRouteAssignment.user_id == user_id,
               ModelRouteAssignment.scope == "system", ModelRouteAssignment.agent_key == "",
               ModelRouteAssignment.task_key == "")
    )


def assign(user_id: int, db: Session, profile_id: int, scope: str = "system", agent: str = "", task: str = "") -> None:
    existing = route(user_id, db, scope, agent, task)
    if existing is None:
        db.add(ModelRouteAssignment(user_id=user_id, scope=scope, agent_key=agent, task_key=task, profile_id=profile_id))
    else:
        existing.profile_id = profile_id
    db.flush()


def connection_result(user_id: int, db: Session, profile_id: int, revision: int, status: str, tested_at) -> None:
    db.execute(update(ModelProfile).where(
        ModelProfile.user_id == user_id, ModelProfile.id == profile_id, ModelProfile.revision == revision,
    ).values(connection_status=status, tested_at=tested_at))



def resolve_route(user_id: int, db: Session, agent: str, task: str):
    assignment = ModelRouteAssignment
    scope = or_(
        and_(assignment.scope == "task", assignment.agent_key == agent, assignment.task_key == task),
        and_(assignment.scope == "agent", assignment.agent_key == agent, assignment.task_key == ""),
        and_(assignment.scope == "system", assignment.agent_key == "", assignment.task_key == ""),
    )
    return db.execute(
        select(assignment, ModelProfile)
        .outerjoin(ModelProfile, and_(ModelProfile.id == assignment.profile_id, ModelProfile.user_id == user_id))
        .where(assignment.user_id == user_id, scope)
        .order_by(case((assignment.scope == "task", 0), (assignment.scope == "agent", 1), else_=2))
        .limit(1)
    ).one_or_none()
