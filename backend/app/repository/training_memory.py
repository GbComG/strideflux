"""Owner-scoped queries for Agent training memory."""

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models.training_memory import TrainingGoal, TrainingProfileFact, TrainingReview
from app.models.user import User
from app.repository.base import scoped
from app.schemas.training_memory import MemoryKind

MemoryRow = TrainingProfileFact | TrainingGoal | TrainingReview
_MODEL = {"fact": TrainingProfileFact, "goal": TrainingGoal, "review": TrainingReview}
_ACCEPTED = ("confirmed", "superseded", "deleted")


def lock_owner(user_id: int, db: Session) -> bool:
    # A first write avoids SQLite read-to-write upgrades and locks the user row on MySQL.
    changed = db.execute(update(User).where(User.id == user_id).values(updated_at=User.updated_at)).rowcount
    return bool(changed)


def page(
    user_id: int, db: Session, kind: MemoryKind, limit: int, before_id: int | None,
) -> list[MemoryRow]:
    model = _MODEL[kind]
    stmt = scoped(user_id, select(model), model)
    if before_id is not None:
        stmt = stmt.where(model.id < before_id)
    return list(db.scalars(stmt.order_by(model.id.desc()).limit(limit)))


def record_for_update(user_id: int, db: Session, kind: MemoryKind, row_id: int) -> MemoryRow | None:
    model = _MODEL[kind]
    return db.scalar(scoped(user_id, select(model), model).where(model.id == row_id).with_for_update())


def active_for_update(user_id: int, db: Session, kind: MemoryKind, key: str) -> MemoryRow | None:
    model = _MODEL[kind]
    return db.scalar(scoped(user_id, select(model), model).where(
        model.memory_key == key, model.status == "confirmed", model.active_slot == 1,
    ).with_for_update())


def last_version_for_update(user_id: int, db: Session, kind: MemoryKind, key: str) -> int | None:
    model = _MODEL[kind]
    stmt = scoped(user_id, select(model.version), model).where(model.memory_key == key)
    return db.scalar(stmt.order_by(model.version.desc()).limit(1).with_for_update())


def latest_accepted_for_update(user_id: int, db: Session, kind: MemoryKind, key: str) -> MemoryRow | None:
    model = _MODEL[kind]
    stmt = scoped(user_id, select(model), model).where(model.memory_key == key, model.status.in_(_ACCEPTED))
    # InnoDB must see the latest memory after taking the owner lock.
    return db.scalar(stmt.order_by(model.version.desc()).limit(1).with_for_update())


def accepted_fact_versions(user_id: int, db: Session) -> dict[str, int]:
    model = TrainingProfileFact
    stmt = scoped(user_id, select(model.memory_key, func.max(model.version)), model).where(
        model.status.in_(_ACCEPTED),
    ).group_by(model.memory_key)
    return {key: version for key, version in db.execute(stmt)}


def pending_facts_for_update(
    user_id: int, db: Session, key: str, base_version: int | None, limit: int,
) -> list[TrainingProfileFact]:
    model = TrainingProfileFact
    return list(db.scalars(scoped(user_id, select(model), model).where(
        model.memory_key == key, model.status == "proposed", model.base_version == base_version,
    ).order_by(model.version.desc()).limit(limit).with_for_update()))


def confirmed_rows(user_id: int, db: Session, kind: MemoryKind, limit: int) -> list[MemoryRow]:
    model = _MODEL[kind]
    return list(db.scalars(scoped(user_id, select(model), model).where(
        model.status == "confirmed", model.active_slot == 1,
    ).order_by(model.decided_at.desc(), model.id.desc()).limit(limit)))

def new_row(user_id: int, kind: MemoryKind, **fields: object) -> MemoryRow:
    return _MODEL[kind](user_id=user_id, **fields)


def get_confirmed_goal(user_id: int, db: Session, goal_id: int) -> TrainingGoal | None:
    return db.scalar(scoped(user_id, select(TrainingGoal), TrainingGoal).where(
        TrainingGoal.id == goal_id, TrainingGoal.status == "confirmed", TrainingGoal.active_slot == 1,
    ))
