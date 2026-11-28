"""P1-T11 manual activity linking. ActivitySource identity and vendor metrics stay intact."""

from collections import Counter
from datetime import UTC, datetime, timedelta
from math import asin, cos, radians, sin, sqrt

from sqlalchemy import delete, func, insert, literal, select
from sqlalchemy.orm import Session, lazyload

from app.core.errors import ConflictError, NotFoundError, ValidationAppError
from app.models.activity import Activity, ActivityLap, ActivitySource, ActivityStream
from app.models.source import DataSource, SyncEvent, SyncJob
from app.models.training_plan import TrainingPlanSession
from app.repository import activity_links as audit
from app.schemas.activity_link import (
    LinkCandidate, LinkCandidatePage, LinkDecision, LinkEvidence, LinkHistory, LinkHistoryItem, LinkRecord,
)
from app.services.sync_persist import SOURCE_FIELDS, apply_source_fields

WINDOW = timedelta(minutes=90)
DISTANCE_LIMIT = 0.10
DURATION_LIMIT = 0.15
DEVICE_FIELDS = (*SOURCE_FIELDS, "moving_duration_s", "best_pace_s_per_km",
                 "elevation_gain_m", "elevation_loss_m", "calories", "raw_extras")


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _view(activity: Activity, source: ActivitySource) -> LinkRecord:
    return LinkRecord(
        activity_id=activity.id, source_id=source.id,
        source_type=source.source_type, started_at=_utc(source.started_at), activity_type=activity.activity_type,
        distance_m=float(activity.distance_m), duration_s=activity.duration_s,
    )


def _delta(a: float, b: float) -> float:
    return abs(a - b) / max(a, b)


def _gps_start(db: Session, activity_id: int):
    return db.execute(select(ActivityStream.lat, ActivityStream.lon).where(
        ActivityStream.activity_id == activity_id, ActivityStream.stream_type == "gps",
        ActivityStream.lat.is_not(None), ActivityStream.lon.is_not(None),
    ).order_by(ActivityStream.sample_index).limit(1)).first()


def _gps_distance(left, right) -> float | None:
    if left is None or right is None:
        return None
    lat_a, lon_a = map(lambda n: radians(float(n)), left)
    lat_b, lon_b = map(lambda n: radians(float(n)), right)
    d = sin((lat_b - lat_a) / 2) ** 2 + cos(lat_a) * cos(lat_b) * sin((lon_b - lon_a) / 2) ** 2
    return round(2 * 6_371_000 * asin(sqrt(min(d, 1))), 1)


def _match(db: Session, a: LinkRecord, b: LinkRecord, gps: dict) -> LinkCandidate | None:
    if a.source_type == b.source_type or a.activity_type != b.activity_type:
        return None
    if min(a.distance_m, b.distance_m, a.duration_s, b.duration_s) <= 0:
        return None
    seconds = abs((a.started_at - b.started_at).total_seconds())
    distance = _delta(a.distance_m, b.distance_m)
    duration = _delta(a.duration_s, b.duration_s)
    if seconds > WINDOW.total_seconds() or distance > DISTANCE_LIMIT or duration > DURATION_LIMIT:
        return None
    strong = seconds <= 60 and distance <= 0.02 and duration <= 0.03
    gps_delta = None
    if not strong:
        for record in (a, b):
            if record.activity_id not in gps:
                gps[record.activity_id] = _gps_start(db, record.activity_id)
        gps_delta = _gps_distance(gps[a.activity_id], gps[b.activity_id])
    score = 1.0 if strong else round(max(0.5, 0.9 - 0.15 * (
        seconds / WINDOW.total_seconds() + distance / DISTANCE_LIMIT + duration / DURATION_LIMIT
    ) + (0.04 if gps_delta is not None and gps_delta <= 200 else 0)), 2)
    return LinkCandidate(target=a, duplicate=b, confidence=min(score, 0.9) if not strong else score,
                         evidence=LinkEvidence(start_delta_s=round(seconds), distance_ratio=round(distance, 4),
                                               duration_ratio=round(duration, 4), gps_start_delta_m=gps_delta,
                                               fingerprint="strong" if strong else "partial"), ambiguous=not strong)


def _single_records(user_id: int):
    return (select(Activity, ActivitySource).join(ActivitySource, ActivitySource.activity_id == Activity.id)
            .where(Activity.user_id == user_id, ActivitySource.user_id == user_id,
                   Activity.deleted_at.is_(None), Activity.is_simulated == 0, Activity.merge_status == "single",
                   ActivitySource.is_primary == 1).options(lazyload(Activity.sources)))


def list_candidates(db: Session, user_id: int, offset=0, limit=30, activity_ids: list[int] | None = None):
    query = _single_records(user_id)
    if activity_ids is not None:
        if not activity_ids:
            return LinkCandidatePage(items=[], next_offset=None)
        query = query.where(Activity.id.in_(activity_ids))
    anchors = db.execute(query.order_by(ActivitySource.started_at.desc(), Activity.id.desc())
                         .offset(offset).limit(limit + 1)).all()
    if not anchors:
        return LinkCandidatePage(items=[], next_offset=None)
    times = [row[1].started_at for row in anchors[:limit]]
    comparison = db.execute(_single_records(user_id).where(
        ActivitySource.started_at.between(min(times) - WINDOW, max(times) + WINDOW)
    )).all()
    reviewed = set(db.scalars(audit.events(user_id, db).where(SyncEvent.code.in_(("reject", "unlink")))
                              .with_only_columns(SyncEvent.record_ref)).all())
    gps: dict = {}
    pairs = {}
    for anchor, anchor_source in anchors[:limit]:
        if activity_ids is None:
            possible = (row for row in comparison if (anchor_source.started_at, anchor.id) >
                        (row[1].started_at, row[0].id))
        else:
            possible = (row for row in comparison if anchor.id != row[0].id)
        for other, other_source in possible:
            if abs(anchor_source.started_at - other_source.started_at) > WINDOW:
                continue
            # Sort by stable activity identity regardless of source timestamps.
            a, b = sorted((_view(anchor, anchor_source), _view(other, other_source)), key=lambda r: r.activity_id)
            ref = f"{a.activity_id}:{b.activity_id}"
            if ref in pairs or ref in reviewed:
                continue
            candidate = _match(db, a, b, gps)
            if candidate:
                pairs[ref] = candidate
    counts = Counter(record.activity_id for pair in pairs.values() for record in (pair.target, pair.duplicate))
    for pair in pairs.values():
        pair.ambiguous |= counts[pair.target.activity_id] > 1 or counts[pair.duplicate.activity_id] > 1
    return LinkCandidatePage(items=sorted(pairs.values(), key=lambda p: (-p.confidence, p.target.activity_id)),
                             next_offset=offset + limit if len(anchors) > limit else None)


def _history(event: SyncEvent) -> LinkHistoryItem:
    return LinkHistoryItem(revision=event.id, action=event.code, created_at=_utc(event.created_at), **event.payload)


def list_history(db: Session, user_id: int, offset: int, limit: int, all_events=False) -> LinkHistory:
    query = audit.events(user_id, db)
    if not all_events:
        heads = query.with_only_columns(func.max(SyncEvent.id)).group_by(SyncEvent.record_ref)
        query = select(SyncEvent).where(SyncEvent.id.in_(heads))
    rows = list(db.scalars(query.order_by(SyncEvent.id.desc()).offset(offset).limit(limit + 1)))
    return LinkHistory(items=[_history(event) for event in rows[:limit]],
                       next_offset=offset + limit if len(rows) > limit else None)


def _copy_children(db: Session, origin: Activity, target: Activity) -> None:
    for model in (ActivityLap, ActivityStream):
        columns = [c for c in model.__table__.columns if c.name not in {"id", "activity_id"}]
        db.execute(delete(model).where(model.activity_id == target.id))
        db.execute(insert(model).from_select(
            ["activity_id", *[c.name for c in columns]],
            select(literal(target.id), *columns).where(model.activity_id == origin.id),
        ))


def _replay(db: Session, origin: Activity, target: Activity) -> None:
    apply_source_fields(target, {field: getattr(origin, field) for field in DEVICE_FIELDS}, fields=DEVICE_FIELDS)
    _copy_children(db, origin, target)


def _source_snapshot(db: Session, target: Activity, now: datetime) -> Activity:
    snapshot = Activity(user_id=target.user_id, deleted_at=now, merge_status="single",
                        **{field: getattr(target, field) for field in DEVICE_FIELDS})
    db.add(snapshot)
    db.flush()
    _copy_children(db, target, snapshot)
    return snapshot


def _owned_pair(db: Session, user_id: int, target_id: int, duplicate_id: int) -> tuple[Activity, Activity]:
    if target_id >= duplicate_id:
        raise ValidationAppError("活动关联要求使用候选给出的顺序。")
    audit.lock_owner(user_id, db)
    rows = list(db.scalars(select(Activity).where(Activity.user_id == user_id,
                          Activity.id.in_((target_id, duplicate_id))).order_by(Activity.id)
                          .options(lazyload(Activity.sources)).with_for_update()))
    if len(rows) != 2 or any(row.is_simulated for row in rows):
        raise NotFoundError("未找到需要处理的活动。")
    return rows[0], rows[1]


def _source_rows(db: Session, user_id: int, target: Activity, duplicate: Activity) -> list[ActivitySource]:
    return list(db.scalars(select(ActivitySource).where(
        ActivitySource.user_id == user_id, ActivitySource.activity_id.in_((target.id, duplicate.id))
    ).order_by(ActivitySource.id).with_for_update()))


def _change_primary(db: Session, target: Activity, sources: list[ActivitySource],
                    primary: ActivitySource, origin: Activity) -> None:
    for source in sources:
        source.is_primary = 0
    db.flush()  # SQLite partial unique index requires demotion before promotion.
    primary.is_primary = 1
    target.display_source = primary.source_type
    _replay(db, origin, target)


def _audit_change(db: Session, user_id: int, ref: str, intent: LinkDecision, payload: dict,
                  sources: list[ActivitySource]) -> LinkHistoryItem:
    ids = {source.data_source_id for source in sources if source.data_source_id is not None}
    source_id = db.scalar(select(DataSource.id).where(DataSource.id.in_(ids), DataSource.user_id == user_id)
                          .order_by(DataSource.id).limit(1))
    if source_id is None:
        raise ConflictError("关联记录没有可用的数据源审计归属。")
    now = datetime.now(UTC).replace(tzinfo=None)
    job = SyncJob(user_id=user_id, data_source_id=source_id, trigger_type="manual", status="succeeded",
                  checkpoint={"operation": "activity_link"}, started_at=now, finished_at=now,
                  merged_count=int(intent.action in ("confirm", "restore")))
    db.add(job)
    db.flush()
    event = SyncEvent(sync_job_id=job.id, event_type=audit.EVENT_TYPE, code=intent.action,
                      record_ref=ref, message=f"Activity link: {intent.action}",
                      payload={**payload, "actor_user_id": user_id, "request": intent.model_dump()})
    db.add(event)
    db.flush()
    return _history(event)


def decide(db: Session, user_id: int, target_id: int, intent: LinkDecision) -> LinkHistoryItem:
    target, duplicate = _owned_pair(db, user_id, target_id, intent.duplicate_id)
    previous = audit.latest(user_id, db, target.id, duplicate.id, lock=True)
    revision = previous.id if previous else 0
    if revision != intent.expected_revision:
        if previous and previous.payload["request"] == intent.model_dump():
            return _history(previous)
        raise ConflictError("关联状态已变化，请刷新后重试。")
    if (intent.primary_source_id is None) == (intent.action == "switch_primary"):
        raise ValidationAppError("仅在切换主来源时指定主来源。")

    sources = _source_rows(db, user_id, target, duplicate)
    if len(sources) != 2 or sources[0].source_type == sources[1].source_type or target.deleted_at:
        raise ConflictError("此候选已发生变化或与其他关联冲突。")

    previous_state = previous.payload["state"] if previous else None
    now = datetime.now(UTC).replace(tzinfo=None)
    if intent.action in ("confirm", "reject", "restore"):
        required_state = "unlinked" if intent.action == "restore" else None
        if (previous_state != required_state or duplicate.deleted_at
                or target.merge_status != "single" or duplicate.merge_status != "single"):
            raise ConflictError("此候选已处理，或已有其他来源关联。")
        main = next((s for s in sources if s.activity_id == target.id and s.is_primary), None)
        other = next((s for s in sources if s.activity_id == duplicate.id and s.is_primary), None)
        if main is None or other is None:
            raise ConflictError("候选的主来源已变化。")
        candidate = _match(db, _view(target, main), _view(duplicate, other), {})
        if candidate is None:
            raise ConflictError("更新后的活动已不符合匹配条件。")
        payload = candidate.model_dump(mode="json")
        payload.update(state="rejected", primary_source_id=main.id)
        if intent.action == "reject":
            other.match_status = "rejected"
            other.match_confidence = candidate.confidence
            other.match_method = "manual"
        else:
            if db.scalar(select(TrainingPlanSession.id).where(
                TrainingPlanSession.user_id == user_id, TrainingPlanSession.matched_activity_id == duplicate.id
            ).limit(1)) is not None:
                raise ConflictError("请先处理待关联活动的训练计划匹配，再确认关联。")
            if previous and str(main.id) in previous.payload.get("origins", {}):
                snapshot = db.scalar(select(Activity).where(
                    Activity.id == previous.payload["origins"][str(main.id)], Activity.user_id == user_id,
                    Activity.deleted_at.is_not(None)).with_for_update())
                if snapshot is None:
                    raise ConflictError("用于恢复关联的原活动不可用。")
                _replay(db, target, snapshot)
            else:
                snapshot = _source_snapshot(db, target, now)
            payload.update(state="linked", origins={str(main.id): snapshot.id, str(other.id): duplicate.id})
            other.is_primary = 0
            db.flush()
            other.activity_id = target.id
            other.match_status = main.match_status = "confirmed"
            other.match_confidence = main.match_confidence = candidate.confidence
            other.match_method = main.match_method = "manual"
            target.merge_status = "linked"
            duplicate.deleted_at = now
    else:
        if previous_state != "linked" or not duplicate.deleted_at or target.merge_status != "linked":
            raise ConflictError("当前活动关联无法执行此操作。")
        payload = dict(previous.payload)
        by_id = {s.id: s for s in sources}
        original_main = by_id[payload["target"]["source_id"]]
        original_other = by_id[payload["duplicate"]["source_id"]]
        if intent.action == "switch_primary":
            primary = by_id.get(intent.primary_source_id)
            if primary is None:
                raise NotFoundError("未找到该来源。")
            if primary.is_primary:
                return _history(previous)
            origin = db.scalar(select(Activity).where(
                Activity.id == payload["origins"][str(primary.id)], Activity.user_id == user_id,
                Activity.deleted_at.is_not(None)).with_for_update())
            if origin is None:
                raise ConflictError("此来源的原活动不可用。")
            _change_primary(db, target, sources, primary, origin)
            payload["primary_source_id"] = primary.id
        else:
            snapshot = db.scalar(select(Activity).where(
                Activity.id == payload["origins"][str(original_main.id)], Activity.user_id == user_id,
                Activity.deleted_at.is_not(None)).with_for_update())
            if snapshot is None:
                raise ConflictError("用于撤销的原活动不可用。")
            # Keep the original activity IDs for user edits and downstream references.
            _change_primary(db, target, sources, original_main, snapshot)
            original_other.activity_id = duplicate.id
            db.flush()
            original_other.is_primary = 1
            duplicate.deleted_at = None
            target.merge_status = duplicate.merge_status = "single"
            for source in sources:
                source.match_status = "single"
                source.match_method = source.match_confidence = None
            payload.update(state="unlinked", primary_source_id=original_main.id)

    return _audit_change(db, user_id, f"{target.id}:{duplicate.id}", intent, payload, sources)
