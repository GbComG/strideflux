"""Activity-link state projected from the existing user-scoped sync audit."""

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.activity import Activity
from app.models.source import SyncEvent, SyncJob
from app.models.user import User

EVENT_TYPE = "activity_link"


def events(user_id: int, db: Session):
    return (
        select(SyncEvent)
        .join(SyncJob, SyncJob.id == SyncEvent.sync_job_id)
        .where(SyncJob.user_id == user_id, SyncEvent.event_type == EVENT_TYPE)
    )


def latest(user_id: int, db: Session, activity_id: int, duplicate_id: int | None = None, *, lock=False):
    ref = SyncEvent.record_ref
    condition = ref.like(f"{activity_id}:%") if duplicate_id is None else ref == f"{activity_id}:{duplicate_id}"
    query = events(user_id, db).where(condition).order_by(SyncEvent.id.desc()).limit(1)
    return db.scalar(query.with_for_update() if lock else query)


def linked_origin(user_id: int, db: Session, activity: Activity, source_id: int) -> Activity | None:
    if activity.user_id != user_id or activity.merge_status != "linked":
        return None
    event = latest(user_id, db, activity.id, lock=True)
    if not event or event.payload["state"] != "linked":
        return None
    origin_id = event.payload["origins"].get(str(source_id))
    if origin_id is None:
        return None
    return db.scalar(select(Activity).where(
        Activity.id == origin_id, Activity.user_id == activity.user_id, Activity.deleted_at.is_not(None)
    ).with_for_update())


def lock_owner(user_id: int, db: Session) -> None:
    """Serialize link decisions and source upserts for this user."""
    if db.get_bind().dialect.name == "sqlite":
        db.execute(update(User).where(User.id == user_id)
                   .values(id=User.id, updated_at=User.updated_at)
                   .execution_options(synchronize_session=False))
    else:
        db.execute(select(User.id).where(User.id == user_id).with_for_update())
