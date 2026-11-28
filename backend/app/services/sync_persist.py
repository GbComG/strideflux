"""幂等入库：把 ``NormalizedRecord`` 写成 ``Activity`` + ``ActivitySource``。

设计要点（Phase 3）：
1. **幂等键**：``activity_sources`` 上的唯一约束 ``uk_src(user_id, source_type,
   source_record_id)``（迁移 32787f496365 已建），不新造第二套键。
2. **两个版本区分**：
   - 来源版本 = ``payload_hash``（由来源字段算出的 SHA-256），
   - 用户版本 = ``Activity`` 上被用户改过的字段 + ``manual_override_fields``。
   来源版本变化 → 只更新**未被用户覆盖**的字段。
3. **原始载荷**：来源显式提供 ``NormalizedRecord.source_payload`` 时写入
   ``activity_sources.raw_payload``；只追加来源元数据，不参与幂等哈希，不含 Token。
4. **单条隔离**：调用方用 SAVEPOINT 包住每条记录，一条失败不拖垮整批。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.activity import Activity, ActivitySource
from app.repository.activity_links import linked_origin, lock_owner
from app.services.normalization import NormalizedRecord

UpsertKind = Literal["created", "updated", "duplicate", "protected", "skipped_non_primary"]

#: 参与"来源版本"比较的字段（与 ``Activity`` 上可被来源更新的列一一对应）。
SOURCE_FIELDS: tuple[str, ...] = (
    "activity_type", "started_at", "tz_offset_min", "duration_s",
    "distance_m", "avg_hr", "max_hr", "avg_pace_s_per_km",
)

#: 主来源优先级。与 0003 迁移的历史回填口径一致：manual > garmin_mcp > coros_mcp，
#: 同级取 id 最小者。仅用于「活动尚无主来源」时的确定性补选，不参与日常更新判断。
SOURCE_PRIORITY: tuple[str, ...] = ("manual", "garmin_mcp", "coros_mcp")


@dataclass(slots=True)
class UpsertResult:
    kind: UpsertKind
    activity_id: int
    changed_fields: list[str]
    #: 本次落点是否为该活动的主来源；T08 以此作为 Lap/Streams 写入门禁。
    is_primary: bool = False
    origin_activity_id: int | None = None


def _canonical(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


COROS_DETAIL_COLUMNS = (
    "avg_hr", "max_hr", "avg_pace_s_per_km", "best_pace_s_per_km",
    "calories", "elevation_gain_m", "elevation_loss_m",
)


GARMIN_DETAIL_COLUMNS = (*COROS_DETAIL_COLUMNS, "moving_duration_s")
GARMIN_TIME_COLUMNS = ("started_at", "tz_offset_min")


def source_payload_hash(record: NormalizedRecord) -> str:
    """来源版本指纹：只含水位的业务字段，不含抓取时间等易变信息。"""
    payload = {
        "activity_type": record.activity_type,
        "started_at": record.started_at.isoformat(),
        "tz_offset_min": record.tz_offset_min,
        "duration_s": record.duration_s,
        "distance_m": round(float(record.distance_m), 2),
        "avg_hr": record.avg_hr,
        "max_hr": record.max_hr,
        "avg_pace_s_per_km": (round(float(record.avg_pace_s_per_km), 2)
                              if record.avg_pace_s_per_km is not None else None),
    }
    summary = record.source_summary_metrics
    if record.source_type in {"coros_mcp", "garmin_mcp"} and summary is not None:
        payload["avg_hr"] = summary["avg_hr"]
        payload["max_hr"] = summary["max_hr"]
        pace = summary["avg_pace_s_per_km"]
        payload["avg_pace_s_per_km"] = round(float(pace), 2) if pace is not None else None
    if record.source_type == "garmin_mcp":
        meta = (record.source_payload or {}).get("_runnerdata") or {}
        payload["started_at"] = meta.get("summary_started_at", payload["started_at"])
        payload["tz_offset_min"] = meta.get("summary_tz_offset_min", payload["tz_offset_min"])
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def _primary_rank(source: ActivitySource) -> tuple[int, int]:
    """主来源候选排序键：来源优先级高者优先，同级取 id 小者（与迁移回填同口径）。"""
    try:
        priority = len(SOURCE_PRIORITY) - SOURCE_PRIORITY.index(source.source_type)
    except ValueError:
        priority = 0
    return (priority, -(source.id or 0))


def _ensure_primary_source(db: Session, activity: Activity) -> ActivitySource | None:
    """保证一个活动恰有一个有效主来源，并让 ``display_source`` 与之同步。

    - 已有主来源：保持不变（MySQL 无部分唯一索引时若出现多条，保留优先级最高的一条）；
    - 没有主来源：按 ``SOURCE_PRIORITY`` 补选，补选结果确定可复现；
    - 无任何来源：返回 ``None``，由调用方按新建路径处理。
    """
    sources = db.execute(
        select(ActivitySource).where(ActivitySource.activity_id == activity.id)
    ).scalars().all()
    if not sources:
        return None

    primaries = [row for row in sources if row.is_primary]
    if len(primaries) > 1:
        chosen = max(primaries, key=_primary_rank)
        for row in primaries:
            if row is not chosen:
                row.is_primary = 0
        db.flush()
    elif primaries:
        chosen = primaries[0]
    else:
        chosen = max(sources, key=_primary_rank)
        chosen.is_primary = 1
        db.flush()

    if activity.display_source != chosen.source_type:
        activity.display_source = chosen.source_type
        db.flush()
    return chosen


def can_write_substructures(result: UpsertResult) -> bool:
    """T08 写入门禁：只有主来源落点允许写 lap/streams。

    duplicate 也可能是「活动字段没变、但本次才带上 streams」，因此仍放行；
    protected（用户手动保护）即使 is_primary 也必须禁止覆盖。
    """
    return bool(result.is_primary) and result.kind != "protected"


def substructure_targets(result: UpsertResult) -> list[int]:
    targets = [result.activity_id] if can_write_substructures(result) else []
    if result.origin_activity_id is not None:
        targets.append(result.origin_activity_id)
    return targets


def _record_values(record: NormalizedRecord) -> dict[str, Any]:
    pace = record.avg_pace_s_per_km
    if pace is None and record.distance_m > 0:
        pace = round(record.duration_s / (record.distance_m / 1000.0), 2)
    return {
        "activity_type": record.activity_type,
        "started_at": record.started_at,
        "tz_offset_min": record.tz_offset_min,
        "duration_s": record.duration_s,
        "distance_m": round(float(record.distance_m), 2),
        "avg_hr": record.avg_hr,
        "max_hr": record.max_hr,
        "avg_pace_s_per_km": round(pace, 2) if pace is not None else None,
        # F-3：title/note 是展示字段，只随实体创建写入；不进入 SOURCE_FIELDS，
        # 不参与 source_payload_hash / record_hash，因此不影响幂等与来源版本语义。
        "title": record.title,
        "note": record.note,
        **({
            "calories": record.calories,
            "elevation_gain_m": record.elevation_gain_m,
            "elevation_loss_m": record.elevation_loss_m,
            "best_pace_s_per_km": record.best_pace_s_per_km,
        } if record.source_type in {"coros_mcp", "garmin_mcp"} else {}),
        **({"moving_duration_s": record.moving_duration_s} if record.source_type == "garmin_mcp" else {}),
    }


def _lap_payload(lap, extra: dict | None = None) -> dict[str, Any]:  # noqa: ANN001
    payload = {
        "lap_index": lap.lap_index,
        "distance_m": round(float(lap.distance_m), 2),
        "duration_s": int(lap.duration_s),
        "avg_pace_s_per_km": (round(float(lap.avg_pace_s_per_km), 2)
                              if lap.avg_pace_s_per_km is not None else None),
        "avg_hr": lap.avg_hr,
        "max_hr": lap.max_hr,
        "elevation_gain_m": lap.elevation_gain_m,
    }
    payload.update({k: v for k, v in (extra or {}).items() if v is not None})
    return payload


def _activity_extras(record: NormalizedRecord) -> dict[str, Any] | None:
    """来源专属字段 + 多套圈分组；不复制 Activity 的通用列。"""
    extras = dict(record.raw_extras or {})
    metrics = {
        "avg_cadence_spm": record.avg_cadence_spm,
        "avg_power_w": record.avg_power_w,
        "avg_stride_m": record.avg_stride_m,
        "training_load": record.training_load,
    }
    values = {key: value for key, value in metrics.items() if value is not None}
    if values:
        key = "garmin_metrics" if record.source_type == "garmin_mcp" else "coros_metrics"
        extras[key] = {**(extras.get(key) or {}), **values}
    if record.lap_groups is not None:
        rendered: dict[str, list[dict[str, Any]]] = {}
        for key, laps in record.lap_groups.items():
            rows_extra = (record.lap_group_extras or {}).get(key) or []
            rendered[key] = [
                _lap_payload(lap, rows_extra[index] if index < len(rows_extra) else None)
                for index, lap in enumerate(laps)
            ]
        extras["coros_lap_groups"] = rendered
        extras["lap_group_primary"] = record.lap_group_primary
        extras["lap_group_counts"] = {key: len(laps) for key, laps in record.lap_groups.items()}
    return extras or None


def _write_coros_enrichment(activity: Activity, values: dict, extras: dict | None) -> list[str]:
    # Missing enrichment is not evidence that previously observed metrics disappeared.
    fields = [key for key in COROS_DETAIL_COLUMNS if values.get(key) is not None]
    if extras:
        activity.raw_extras = {**(activity.raw_extras or {}), **extras}
    return apply_source_fields(activity, values, fields=fields)


def _write_garmin_enrichment(activity: Activity, values: dict, extras: dict | None) -> list[str]:
    fields = [key for key in GARMIN_DETAIL_COLUMNS if values.get(key) is not None]
    if extras:
        current = activity.raw_extras or {}
        merged = {**current, **extras}
        if "garmin_metrics" in extras:
            merged["garmin_metrics"] = {**(current.get("garmin_metrics") or {}), **extras["garmin_metrics"]}
        activity.raw_extras = merged
    return apply_source_fields(activity, values, fields=fields)


def _source_payload(record: NormalizedRecord, normalized_hash: str) -> dict[str, Any] | None:
    if not record.source_payload:
        return None
    payload = dict(record.source_payload)
    meta = dict(payload.get("_runnerdata") or {})
    meta.update({
        "source_record_id": record.source_record_id,
        "normalized_payload_hash": normalized_hash,
    })
    payload["_runnerdata"] = meta
    return payload


def find_source(db: Session, user_id: int, source_type: str,
                source_record_id: str, *, lock=False) -> ActivitySource | None:
    stmt = select(ActivitySource).where(
        ActivitySource.user_id == user_id,
        ActivitySource.source_type == source_type,
        ActivitySource.source_record_id == source_record_id,
    )
    return db.execute(stmt.with_for_update() if lock else stmt).scalar_one_or_none()


def upsert_normalized(
    db: Session,
    *,
    user_id: int,
    data_source_id: int | None,
    source_type: str,
    record: NormalizedRecord,
) -> UpsertResult:
    """按幂等键写入或更新一条记录；不做事务控制（由调用方 SAVEPOINT/commit）。"""
    now = datetime.now(UTC).replace(tzinfo=None)
    new_hash = source_payload_hash(record)
    values = _record_values(record)
    extras = _activity_extras(record)
    raw_payload = _source_payload(record, new_hash)

    lock_owner(user_id, db)
    existing = find_source(db, user_id, source_type, record.source_record_id, lock=True)
    if existing is not None:
        activity = db.get(Activity, existing.activity_id, with_for_update=True)
        if activity is None:
            # 训练记录被硬删除：重建实体并重新指向（来源行保持唯一键不变）
            activity = _create_activity(db, user_id, values, record)
            existing.activity_id = activity.id
            existing.is_primary = 1
            activity.display_source = source_type

        _ensure_primary_source(db, activity)
        origin = linked_origin(user_id, db, activity, existing.id)
        origin_id = origin.id if origin is not None else None
        verified_garmin_time = False
        preserve_garmin_time = False
        if source_type == "garmin_mcp" and raw_payload:
            previous = existing.raw_payload or {}
            meta = raw_payload["_runnerdata"]
            verified_garmin_time = meta.get("detail_time_verified") is True
            preserve_garmin_time = (
                not verified_garmin_time
                and (previous.get("_runnerdata") or {}).get("detail_time_verified") is True
                and (previous.get("summary") or {}).get("start_time") == (raw_payload.get("summary") or {}).get("start_time")
            )
            if preserve_garmin_time:
                meta["detail_time_verified"] = True
            raw_payload = {**previous, **raw_payload}
        if existing.payload_hash == new_hash:
            existing.fetched_at = now
            if source_type == "garmin_mcp":
                payload_changed = raw_payload is not None and raw_payload != existing.raw_payload
                if payload_changed:
                    existing.raw_payload = raw_payload
                if verified_garmin_time:
                    existing.started_at = record.started_at
                changed = []
                for target in (activity if existing.is_primary else None, origin):
                    if target is not None:
                        changed.extend(_write_garmin_enrichment(target, values, extras))
                        if verified_garmin_time:
                            changed.extend(apply_source_fields(target, values, fields=GARMIN_TIME_COLUMNS))
                kind = "updated" if changed or payload_changed else "duplicate"
                return UpsertResult(kind, existing.activity_id, changed,
                                    is_primary=bool(existing.is_primary), origin_activity_id=origin_id)
            if source_type == "coros_mcp" and raw_payload:
                existing.raw_payload = {**(existing.raw_payload or {}), **raw_payload}
            elif existing.raw_payload is None and raw_payload:
                existing.raw_payload = raw_payload
            if source_type == "coros_mcp":
                for target in (activity if existing.is_primary else None, origin):
                    if target is not None:
                        _write_coros_enrichment(target, values, extras)
            elif activity.raw_extras is None and extras:
                activity.raw_extras = extras
            return UpsertResult(
                "duplicate", existing.activity_id, [],
                is_primary=bool(existing.is_primary), origin_activity_id=origin_id,
            )

        if not preserve_garmin_time:
            existing.started_at = record.started_at
        existing.payload_hash = new_hash
        existing.fetched_at = now
        if raw_payload:
            if source_type == "coros_mcp":
                raw_payload = {**(existing.raw_payload or {}), **raw_payload}
            existing.raw_payload = raw_payload
        fields = SOURCE_FIELDS
        if source_type in {"coros_mcp", "garmin_mcp"}:
            fields = tuple(key for key in SOURCE_FIELDS if key not in COROS_DETAIL_COLUMNS)
        if preserve_garmin_time:
            fields = tuple(key for key in fields if key not in GARMIN_TIME_COLUMNS)
        if origin is not None:
            apply_source_fields(origin, values, fields=fields)
            if source_type == "coros_mcp":
                _write_coros_enrichment(origin, values, extras)
            elif source_type == "garmin_mcp":
                _write_garmin_enrichment(origin, values, extras)
        if not existing.is_primary:
            # 非主来源：只更新来源行；不写 canonical、不改 display_source、不碰主来源。
            return UpsertResult("skipped_non_primary", activity.id, [], is_primary=False,
                                origin_activity_id=origin_id)

        changed = apply_source_fields(activity, values, fields=fields)
        if source_type == "coros_mcp":
            changed.extend(_write_coros_enrichment(activity, values, extras))
        elif source_type == "garmin_mcp":
            changed.extend(_write_garmin_enrichment(activity, values, extras))
        elif extras:
            activity.raw_extras = extras
        return UpsertResult("updated", activity.id, changed, is_primary=True, origin_activity_id=origin_id)

    activity = _create_activity(db, user_id, values, record)
    activity.display_source = source_type
    source = ActivitySource(
        activity_id=activity.id,
        user_id=user_id,
        data_source_id=data_source_id,
        source_type=source_type,
        source_record_id=record.source_record_id,
        source_name=None,
        raw_payload=raw_payload,
        payload_hash=new_hash,
        started_at=record.started_at,
        fetched_at=now,
        is_primary=1,
    )
    db.add(source)
    db.flush()
    return UpsertResult("created", activity.id, list(SOURCE_FIELDS), is_primary=True)


def _create_activity(db: Session, user_id: int, values: dict[str, Any],
                     record: NormalizedRecord) -> Activity:
    activity = Activity(
        user_id=user_id,
        is_simulated=int(record.is_simulated),
        raw_extras=_activity_extras(record),
        **values,
    )
    db.add(activity)
    db.flush()
    return activity


def _same_value(current: Any, incoming: Any) -> bool:
    """比较"库内值"与"来源值"是否等价。

    DECIMAL 列取回的是 ``Decimal``，来源值是 ``float``；Python 的 Decimal↔float
    比较是精确比较，``Decimal("319.39") != 319.39`` 恒为真，会把完全相同的
    重复同步误判成"字段变化"（每次重跑都计为 updated 并写一次库）。
    这里按十进制字面量对齐后再比较，消除该伪差异。
    """
    if current is None or incoming is None:
        return current is None and incoming is None
    if isinstance(current, Decimal) and isinstance(incoming, (int, float)) and not isinstance(incoming, bool):
        return current == Decimal(str(incoming))
    if isinstance(incoming, Decimal) and isinstance(current, (int, float)) and not isinstance(current, bool):
        return Decimal(str(current)) == incoming
    return current == incoming


def apply_source_fields(activity: Activity, values: dict[str, Any], *, fields=SOURCE_FIELDS) -> list[str]:
    """把来源字段写到 ``Activity``，跳过用户手工覆盖的字段。"""
    overrides = set(activity.manual_override_fields or [])
    if activity.is_manual_edited and not overrides:
        return []  # 整条记录被用户编辑且未声明具体字段：一律不覆盖
    changed: list[str] = []
    for field in fields:
        if field in overrides:
            continue
        if not _same_value(getattr(activity, field), values[field]):
            setattr(activity, field, values[field])
            changed.append(field)
    return changed


__all__ = [
    "SOURCE_FIELDS",
    "SOURCE_PRIORITY",
    "UpsertKind",
    "UpsertResult",
    "can_write_substructures",
    "find_source",
    "source_payload_hash",
    "upsert_normalized",
]
