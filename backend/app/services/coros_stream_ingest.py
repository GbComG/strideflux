"""Ingest COROS activity streams (FIT) with an explicit, auditable budget.

Why a separate entry instead of hooking ``enrich_activities``: FIT downloads count
against a **daily vendor quota**, so bulk-fetching 493 activities inside a normal
sync would exhaust it silently.  This entry is therefore:

* opt-in and bounded (``limit`` per call);
* idempotent — activities that already have any stream are skipped, so re-running
  never re-spends quota;
* transparent — every call returns per-activity outcomes and the reason for skips.

Fail-closed: a FIT that cannot be decoded, or whose distance disagrees with the
stored activity by more than the tolerance, is recorded as an error and nothing is
written for that activity.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.adapters.coros_fit import FitError, fit_to_stream_points, parse_fit
from app.models import Activity, SyncJob
from app.services.activity_substructures import persist_substructures
from app.services.normalization import NormalizationError, get_normalization_service

SOURCE_ID = 2
#: 距离一致性容差：FIT 自报总量与库里活动距离的允许差（米）。
DISTANCE_TOLERANCE_M = 60.0
#: FIT 的 cadence 对跑步是单腿步频，需要 ×2 才等于 spm（实测 87.9 → 详情卡 176）。
#: 骑行 rpm 不翻倍，所以只对跑类生效。
RUNNING_SPORTS = frozenset({100, 101, 102, 103})

#: 一旦命中这些信号就停止本批：继续跑只会把剩余活动全刷成失败。
QUOTA_SIGNALS = ("429", "QUOTA", "RATE_LIMIT", "TOOL_GATE_REJECTED")
QUOTA_WORDS = ("上限", "配额", "quota", "limit reached", "daily limit", "too many", "try again later")

#: 检查点里单条活动的状态机（任务书 §4.3）。值一旦是 persisted/unsupported 就不再请求。
ITEM_STATUSES = ("pending", "downloading", "downloaded", "validated", "persisted",
                 "unsupported", "failed", "quota_paused")
TERMINAL_ITEM_STATUSES = frozenset({"persisted", "unsupported"})
#: 厂商日配额重置点未知，按保守假设取"本地次日 00:00"再试；这不是额度声明。
QUOTA_RESET_TZ = ZoneInfo("Asia/Shanghai")
FIT_PHASE = "fit_streams"


def _looks_like_quota(code: str | None, message: str) -> bool:
    """判断这次失败是不是"配额/限流"，而不是单条活动的问题。"""
    upper_code = (code or "").upper()
    if any(signal in upper_code for signal in QUOTA_SIGNALS):
        return True
    lowered = message.lower()
    return any(word in lowered for word in QUOTA_WORDS)


def next_quota_reset(now: datetime | None = None) -> str:
    """配额暂停到期时间：本地次日 00:00（ISO 字符串，带时区）。"""
    local = (now or datetime.now(timezone.utc)).astimezone(QUOTA_RESET_TZ)
    return (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()


def cadence_multiplier_for(sport_type: int) -> float:
    return 2.0 if sport_type in RUNNING_SPORTS else 1.0



@dataclass(slots=True)
class StreamIngestResult:
    attempted: int = 0
    written: int = 0
    skipped_has_streams: int = 0
    no_candidate: int = 0
    failures: list[dict[str, Any]] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)
    stopped_by_quota: bool = False
    stop_reason: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "attempted": self.attempted,
            "written": self.written,
            "skipped_has_streams": self.skipped_has_streams,
            "no_candidate": self.no_candidate,
            "stopped_by_quota": self.stopped_by_quota,
            "stop_reason": self.stop_reason,
            "failures": self.failures,
            "items": self.items,
        }


def _candidates(db: Session, user_id: int, *, limit: int) -> list[tuple[int, str, int, float]]:
    rows = db.execute(text(
        """select a.id, s.source_record_id, cast(a.distance_m as float)
           from activity_sources s join activities a on a.id = s.activity_id
           where s.data_source_id = :source and a.user_id = :user
             and not exists (select 1 from activity_streams st where st.activity_id = a.id)
           order by a.started_at desc
           limit :limit"""),
        {"source": SOURCE_ID, "user": user_id, "limit": limit}).fetchall()
    out: list[tuple[int, str, int, float]] = []
    for activity_id, record_id, distance in rows:
        label, _, sport = str(record_id).partition(":")
        if not sport.isdigit():
            continue
        out.append((int(activity_id), label, int(sport), float(distance or 0.0)))
    return out


#: 查找既有 FIT 检查点时最多回看的未完成任务数。
#: 不能用很小的值：正式库长期运行后 unfinished（partial）任务会积累，
#: 实测按 limit(10) 查找时，FIT 任务被 10 条更晚的 partial 任务挡住，
#: 于是每次运行都新建一条任务、丢掉配额冷却与逐条状态（2026-12-01 实测）。
FIT_JOB_SCAN_LIMIT = 500


def open_fit_job(db: Session, user_id: int, *, source_id: int = SOURCE_ID) -> SyncJob:
    """FIT 批次的持久化检查点载体。

    复用 ``sync_jobs.checkpoint``（本来就声明为"游标+水位，用于续跑"），
    不新增表、不新增第二套任务系统：一条未完成的 FIT 任务就是一个 phase=fit_streams 的 job。
    """
    from sqlalchemy import select

    rows = db.execute(
        select(SyncJob).where(
            SyncJob.user_id == user_id,
            SyncJob.data_source_id == source_id,
            SyncJob.status.in_(("pending", "running", "partial")),
        ).order_by(SyncJob.id.desc()).limit(FIT_JOB_SCAN_LIMIT)).scalars().all()
    for job in rows:
        state = job.checkpoint or {}
        if isinstance(state, dict) and state.get("phase") == FIT_PHASE:
            return job
    job = SyncJob(user_id=user_id, data_source_id=source_id, trigger_type="manual",
                  status="pending", checkpoint={"phase": FIT_PHASE, "items": {}})
    db.add(job)
    db.flush()
    return job


def _checkpoint_state(job: SyncJob | None) -> dict[str, Any]:
    state = dict(job.checkpoint or {}) if job is not None else {}
    if not isinstance(state.get("items"), dict):
        state["items"] = {}
    state["phase"] = FIT_PHASE
    return state


def _save_checkpoint(db: Session, job: SyncJob | None, state: dict[str, Any], *,
                     result: StreamIngestResult | None = None) -> None:
    """每处理完一条活动就落盘，中断后不会从头重下。"""
    if job is None:
        return
    if result is not None:
        state["attempted_total"] = int(state.get("attempted_total") or 0) + result.attempted
        state["written_total"] = int(state.get("written_total") or 0) + result.written
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    job.checkpoint = state
    db.commit()


def _paused_until(state: Mapping[str, Any]) -> datetime | None:
    raw = state.get("quota_paused_until")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def ingest_streams(
    db: Session,
    user_id: int,
    *,
    limit: int = 10,
    fetch: Callable[[str, int], bytes],
    job: SyncJob | None = None,
    now: datetime | None = None,
) -> StreamIngestResult:
    """为缺少流数据的 COROS 活动抓取 FIT 并落库。

    ``fetch(label_id, sport_type)`` 由调用方注入（生产用适配器，测试用 fixture），
    避免本模块直接依赖网络与审批上下文。

    ``job`` 给出时，每条活动的状态写进 ``sync_jobs.checkpoint``；
    配额暂停后本进程不再请求，直到 ``quota_paused_until`` 到期。
    """
    result = StreamIngestResult()
    state = _checkpoint_state(job)
    items: dict[str, Any] = state["items"]
    moment = now or datetime.now(timezone.utc)

    paused = _paused_until(state)
    if paused is not None and paused > moment:
        result.stopped_by_quota = True
        result.stop_reason = f"quota cooldown until {paused.isoformat()}"
        if job is not None:
            job.error_code = "COROS_FIT_QUOTA_PAUSED"
            job.error_message = str(state.get("quota_message") or result.stop_reason)[:512]
            db.commit()
        return result

    total_streams = db.execute(text("select count(*) from activity_streams")).scalar() or 0
    if total_streams and not _candidates(db, user_id, limit=1):
        result.no_candidate = 1
    for activity_id, label, sport, stored_distance in _candidates(db, user_id, limit=limit):
        if result.attempted >= limit:
            break
        key = f"{label}:{sport}"
        previous = items.get(key)
        if isinstance(previous, dict) and previous.get("status") in TERMINAL_ITEM_STATUSES:
            result.skipped_has_streams += 1
            continue
        result.attempted += 1
        items[key] = {"activity_id": activity_id, "status": "downloading",
                      "attempted_at": moment.isoformat(),
                      "attempts": int((previous or {}).get("attempts") or 0) + 1}
        _save_checkpoint(db, job, state)
        try:
            data = fetch(label, sport)
            items[key].update({"status": "downloaded",
                               "fit_sha256": hashlib.sha256(data).hexdigest(),
                               "fit_bytes": len(data)})
            outcome = parse_fit(data)
            multiplier = cadence_multiplier_for(sport)
            points, meta = fit_to_stream_points(outcome, cadence_multiplier=multiplier)
            session_distance = meta.get("session_distance_m")
            if (session_distance is not None and stored_distance > 0
                    and abs(float(session_distance) - stored_distance) > DISTANCE_TOLERANCE_M):
                raise FitError("FIT_DISTANCE_MISMATCH")
            streams, stream_meta = get_normalization_service().build_streams(points)
            activity = db.get(Activity, activity_id)
            if activity is None:
                raise FitError("ACTIVITY_DISAPPEARED")
            written = persist_substructures(db, activity, None, streams)
            db.commit()
            result.written += 1
            items[key].update({
                "status": "persisted",
                "rows": written.streams_written,
                "stream_types": list(meta["stream_types"]),
                "session_distance_m": session_distance,
                "stored_distance_m": stored_distance,
                "cadence_multiplier": multiplier,
                "error": None,
            })
            result.items.append({
                "activity_id": activity_id, "source_record_id": f"{label}:{sport}",
                "rows": written.streams_written, "stream_types": meta["stream_types"],
                "session_distance_m": session_distance,
                "stored_distance_m": stored_distance,
                "downsampled": stream_meta.get("sample_stride"),
                "cadence_multiplier": multiplier,
            })
        except (FitError, NormalizationError) as exc:
            db.rollback()
            kind = "fit" if isinstance(exc, FitError) else "normalize"
            # 厂商明确不提供 / 格式不受支持的活动记 unsupported：以后不再重复请求。
            unsupported = str(exc) in {"FIT_NO_RECORDS", "FIT_UNDEFINED_LOCAL_TYPE"}
            items[key].update({"status": "unsupported" if unsupported else "failed",
                               "error": str(exc), "error_kind": kind})
            result.failures.append({
                "activity_id": activity_id, "source_record_id": f"{label}:{sport}",
                "error": str(exc),
                "kind": kind,
            })
        except Exception as exc:  # noqa: BLE001 - 传输/审批失败也要记账而不是中断整批
            db.rollback()
            code = getattr(exc, "code", None)
            message = f"{type(exc).__name__}: {exc}"
            quota = _looks_like_quota(code, message)
            items[key].update({
                "status": "quota_paused" if quota else "failed",
                "error": message, "error_code": code, "error_kind": "transport",
            })
            if quota:
                state["quota_paused_until"] = next_quota_reset(moment)
                state["quota_message"] = str(exc)[:300]
            result.failures.append({
                "activity_id": activity_id, "source_record_id": f"{label}:{sport}",
                "error": message,
                "kind": "transport",
            })
            if quota:
                # 配额/限流：立刻停止本批，剩余活动留给下一次运行。
                result.stopped_by_quota = True
                result.stop_reason = code or message[:120]
                _save_checkpoint(db, job, state, result=result)
                return result
        _save_checkpoint(db, job, state, result=result)

    if job is not None:
        failed = sum(1 for item in items.values()
                     if isinstance(item, dict) and item.get("status") == "failed")
        job.status = "partial" if (failed or result.stopped_by_quota) else "succeeded"
        job.error_code = "COROS_FIT_QUOTA_EXHAUSTED" if result.stopped_by_quota else None
        job.error_message = (result.stop_reason or "")[:512] or None
        _save_checkpoint(db, job, state)
    return result


__all__ = ["DISTANCE_TOLERANCE_M", "FIT_PHASE", "ITEM_STATUSES", "QUOTA_RESET_TZ",
           "RUNNING_SPORTS", "SOURCE_ID", "StreamIngestResult", "cadence_multiplier_for",
           "ingest_streams", "next_quota_reset", "open_fit_job"]
