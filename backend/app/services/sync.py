"""SyncService：唯一同步入口（Phase 3：取数 → 标准化 → 幂等入库）。

事务与状态设计（Phase 3）：

- **短事务**：任务创建/心跳/每批入库/收尾各自提交，网络等待期间不持有写事务；
- **心跳**：写 ``sync_jobs.checkpoint['heartbeat_at']``，不新增列、不改迁移；
- **回收**：只有心跳过期（> ``STALE_AFTER_S``）的 running 任务才会被判僵尸，
  回收前二次确认状态，并写 ``retry`` 事件；
- **并发**：MySQL 用 ``SELECT ... FOR UPDATE``，SQLite 用 ``uk_job_running`` 局部唯一索引，
  冲突统一 ``ConflictError(409)``；只有 ``database is locked`` 才映射 409，其余
  ``OperationalError`` 保持内部错误；
- **单条隔离**：每条记录一个 SAVEPOINT，失败只影响该条（计入 ``failed_records``）。

铁律：手动 / Agent / 定时三种触发只能调用本服务。
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.adapters.base import AdapterError, PageResult, SourceAdapter, SourceConfig
from app.core.errors import ConflictError, ErrorCode, NotFoundError, ValidationAppError
from app.core.logging import get_logger, redact
from app.models.activity import Activity
from app.models.source import TRIGGER_TYPES, DataSource, SyncJob
from app.repository import sync as sync_repo
from app.services.activity_substructures import persist_substructures
from app.services.analysis import resolve_user_timezone
from app.services.coros_oauth import get_coros_oauth_service
from app.services.mcp_owner_approval import ApprovalStopped, DESKTOP_RUN, active_flow
from app.services.normalization import NormalizationError, NormalizedRecord
from app.services.sync_window import (
    WindowError,
    next_watermark,
    normalize_mode,
    resolve_window,
)
from app.services.sync_persist import (
    UpsertResult,
    substructure_targets,
    upsert_normalized,
)
from app.services import training_metrics, vendor_health

logger = get_logger("runnerdata.sync")

#: 心跳超过该秒数视为僵尸任务（不是"running 超过 10 分钟"就一律回收）。
STALE_AFTER_S = 600
#: 单批入库条数：控制 SQLite 写锁持有时间。
BATCH_SIZE = 50
#: 单个任务最多写多少条明细事件（超出后聚合，避免日志爆炸）。
MAX_EVENTS_PER_JOB = 200
#: 默认回溯窗口（产品决策：首次同步最近 30 天）。
DEFAULT_WINDOW_DAYS = 30
#: T10 训练指标默认窗口（自然日，含首尾）。
TRAINING_WINDOW_DAYS = 28
#: 稳态同步时训练指标只回看最近 N 天（厂商会对最近几天做修正）。
METRICS_RECENT_DAYS = 7
#: 每 N 天做一次 28 天全量刷新，保证更早的日子也会被覆盖。
METRICS_FULL_REFRESH_INTERVAL = timedelta(days=7)

#: 「窗口取全了，但这几条记录本身不可用」的拒绝原因。
#:
#: 语义区分（2026-12-01 增量审计）：``skipped_invalid`` 里混着两类东西：
#:
#: * **取数不完整**——截断、传输失败、我方解析器缺字段：重试还有机会救回来，
#:   绝不能让水位前进，否则这批数据永久丢失。
#: * **厂商内容不可用**——没有距离、运动码未收录、数值越界、边界日跨窗记录：
#:   厂商给的就是这样，重试一万次也一样。卡住水位只会让日常增量永远重跑整段窗口。
#:
#: 因此后者不再阻塞水位，但仍如实计入 ``skipped_invalid`` 与事件，并在检查点里
#: 单独记 ``content_rejected``，方便日后补齐运动码时做定向补录。
VENDOR_CONTENT_REASONS = frozenset({
    "DISTANCE_UNAVAILABLE",
    "SPORT_CODE_UNKNOWN",
    "VALUE_OUT_OF_RANGE",
    "ACTIVITY_OUT_OF_WINDOW",
    "COROS_DISTANCE_UNAVAILABLE",
    "COROS_SPORT_CODE_UNKNOWN",
    "COROS_VALUE_OUT_OF_RANGE",
})


def _is_vendor_content_reject(item: dict) -> bool:
    reason = str(item.get("reason") or "")
    return reason in VENDOR_CONTENT_REASONS


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _training_window(
    user_id: int,
    db: Session,
    until: datetime | None = None,
    days: int = TRAINING_WINDOW_DAYS,
) -> tuple[date, date]:
    """训练指标 28 天窗口：业务日期取用户 Profile 时区，而不是 UTC 当天。

    显式 ``until`` 若带时区，按用户业务时区换算日期；历史 API 的 naive
    ``until`` 仍保留其日期语义。窗口含首尾，固定 28 个自然日。
    """
    tz_name = resolve_user_timezone(user_id, db)
    tz = ZoneInfo(tz_name)
    if until is not None:
        if until.tzinfo is None:
            end_day = until.date()
        else:
            end_day = until.astimezone(tz).date()
    else:
        now = _utcnow()
        now_utc = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
        end_day = now_utc.astimezone(tz).date()
    return end_day - timedelta(days=days - 1), end_day


def _mark_metrics_full_refresh(db: Session, data_source: DataSource) -> None:
    """记录"上次 28 天全量刷新时间"，只动自己这一个键，不覆盖其它配置。"""
    config = dict(data_source.config_json or {})
    config["metrics_full_refreshed_at"] = _iso(_utcnow())
    data_source.config_json = config
    try:
        db.flush()
    except Exception:  # noqa: BLE001 - 标记失败只影响下次是否全量，不能拖垮同步
        db.rollback()


def _utc_naive(value: datetime) -> datetime:
    """把入口时间统一成 naive UTC。

    R4-C1（M2）：带偏移的 ``since/until`` 必须先 ``astimezone(UTC)`` 再去 tzinfo；
    直接 ``replace(tzinfo=None)`` 会把 +08:00 的本地墙钟当成 UTC，导致窗口右端多一天。
    """
    if value.tzinfo is not None:
        value = value.astimezone(UTC)
    return value.replace(tzinfo=None)


def _iso(value: datetime) -> str:
    return value.replace(tzinfo=None).isoformat(timespec="seconds")


def _parse_iso(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _coverage_start(data_source: DataSource) -> datetime | None:
    """Provider 实际可用的最早日期（存在 ``data_sources.config_json``，不新增列/迁移）。"""
    config = data_source.config_json or {}
    return _parse_iso(config.get("coverage_start"))


def _record_coverage_start(user_id: int, db: Session, data_source: DataSource, value: datetime,
                           *, reason: str = "observed_records") -> None:
    """记录/修正 Provider 覆盖起点，供后续窗口钳制。

    只用**观测证据**更新：
    * 没有值 → 写入本次观测到的最早记录日期；
    * 已有值但本次观测到更早的记录 → 下移（覆盖范围被证伪/扩大）；
    * 观测到的更晚 → **不**上移（重叠窗口里本来就可能取不到更早的记录）。
    """
    config = dict(data_source.config_json or {})
    previous = _parse_iso(config.get("coverage_start"))
    if previous is not None and previous <= value:
        return
    config["coverage_start"] = _iso(value)
    data_source.config_json = config
    db.commit()
    logger.info("sync_coverage_start_recorded", extra={
        "user_id": user_id, "data_source_id": data_source.id, "coverage_start": _iso(value),
        "previous": _iso(previous) if previous else None, "reason": reason,
    })


@dataclass(slots=True)
class SyncRequest:
    data_source_id: int
    trigger_type: str
    since: datetime | None = None
    until: datetime | None = None
    full: bool = False
    options: dict = field(default_factory=dict)
    include_training_metrics: bool = True
    scope: str = "activities"


@dataclass(slots=True)
class SyncOutcome:
    job_id: int
    status: str
    fetched: int = 0
    created: int = 0
    updated: int = 0
    merged: int = 0
    skipped_duplicate: int = 0
    skipped_invalid: int = 0
    failed_records: int = 0
    truncated: bool = False
    error_code: str | None = None
    error_message: str | None = None
    training_metrics: dict = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)


class SyncService:
    """唯一同步入口。"""

    # ------------------------------------------------------------------ 入口
    def run_sync(
        self,
        user_id: int,
        db: Session,
        request: SyncRequest,
        *,
        adapter: SourceAdapter | None = None,
    ) -> SyncOutcome:
        if request.scope not in {"activities", "health"}:
            raise ValidationAppError("未知同步范围")
        if request.trigger_type not in TRIGGER_TYPES:
            raise ValidationAppError(
                f"trigger_type 必须是 {TRIGGER_TYPES} 之一", detail={"given": request.trigger_type}
            )
        if request.since and request.until and _utc_naive(request.since) > _utc_naive(request.until):
            raise ValidationAppError("since 不能晚于 until")
        # 模式校验前移到创建任务之前：非法模式（如缺 since 的历史补齐）直接 422，不产生 failed 任务。
        try:
            request_mode = normalize_mode(
                (request.options or {}).get("mode"),
                requested_since=request.since, full=request.full,
            )
        except WindowError as exc:
            raise ValidationAppError(str(exc)) from exc
        request.options = {**(request.options or {}), "mode": request_mode}

        data_source = sync_repo.get_data_source(user_id, db, request.data_source_id)
        if data_source is None:
            raise NotFoundError(f"数据源 {request.data_source_id} 不存在或不属于当前用户")
        if not data_source.is_enabled and request.trigger_type == "scheduled":
            raise ValidationAppError("数据源未启用，定时同步不会执行")

        # 1) 回收心跳过期的僵尸任务（否则唯一索引会永久挡住后续同步）
        flow = active_flow.get()
        if flow and (flow.user_id, flow.source_id, flow.provider, flow.scope) != (
            user_id, data_source.id, data_source.source_type.removesuffix("_mcp"), request.scope,
        ):
            raise ValidationAppError("同步确认与当前数据源不匹配")
        self._reap_stale_jobs(user_id, db, data_source, desktop_run=DESKTOP_RUN if flow else None)

        # 2) 并发互斥（MySQL 行锁 / SQLite 唯一索引）
        try:
            self._acquire_lock(user_id, db, data_source)
        except OperationalError as exc:
            self._raise_if_locked(db, exc)

        # 3) TX-1：创建任务并置 running，立即提交 → 让"运行中"对其它请求可见
        try:
            job = sync_repo.create_sync_job(
                user_id, db,
                data_source_id=data_source.id,
                trigger_type=request.trigger_type,
                requested_since=request.since,
                requested_until=request.until,
            )
            sync_repo.mark_job_running(user_id, db, job)
            job.checkpoint = {"heartbeat_at": _iso(_utcnow()), "phase": "started", "scope": request.scope}
            if flow:
                job.checkpoint = {**job.checkpoint, "mcp_desktop_run": DESKTOP_RUN, "mcp_dispatched_reads": 0}
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise ConflictError(
                f"数据源 {data_source.id} 已有进行中的同步任务（并发冲突）",
                detail={"reason": "running_job_conflict", "data_source_id": data_source.id},
            ) from exc
        except OperationalError as exc:
            db.rollback()
            self._raise_if_locked(db, exc)

        events: list[dict] = []
        event_budget = {"left": MAX_EVENTS_PER_JOB}
        self._event(user_id, db, job.id, "connect",
                    f"任务已创建（{request.trigger_type} / {request.scope}），数据源={data_source.name}",
                    events=events, budget=event_budget)

        outcome = SyncOutcome(job_id=job.id, status="running")
        if flow:
            def audit(code, binding):
                phase = "approval_required" if code == "MCP_APPROVAL_REQUESTED" else code.lower()
                job.checkpoint = {**(job.checkpoint or {}), "mcp_dispatched_reads": flow.dispatched_reads}
                sync_repo.add_sync_event(user_id, db, sync_job_id=job.id, event_type="mcp_approval",
                                        message=code, code=code, payload=binding)
                self._heartbeat(db, job, phase=phase)

            flow.audit = audit
        try:
            is_coros = data_source.source_type == "coros_mcp"
            connection_guard = get_coros_oauth_service().connection_update() if is_coros else nullcontext()
            # A reauthorization must not replace credentials while this sync is using them.
            with connection_guard:
                if flow:
                    flow.check()
                if is_coros:
                    db.refresh(data_source, attribute_names=["status", "is_enabled"])
                    if data_source.status != "connected" or not data_source.is_enabled:
                        code = ("AUTH_REQUIRED" if data_source.status in {"unconfigured", "configured"}
                                else "COROS_CONNECTION_REQUIRED")
                        raise AdapterError("COROS 尚未通过连接测试，请先连接或重试", code=code, retryable=False)
                if request.scope == "health":
                    self._run_health(user_id, db, job, data_source, request, adapter, outcome, events, event_budget)
                else:
                    stats = self._execute(user_id, db, job, data_source, request, adapter, events, event_budget)
                    outcome.truncated = bool(stats.get("truncated"))
                    # T10 runs only for activity sync and after committed activity writes.
                    training = self._run_training_metrics(
                        user_id, db, job, data_source, request, adapter, events, event_budget
                    )
                    stats["training"] = training
                    outcome.training_metrics = training
                    if flow and (stop := flow.seal()):
                        raise ApprovalStopped(stop)
                    self._finish(user_id, db, job, stats, outcome)
        except ApprovalStopped as exc:
            db.rollback()
            if flow:
                flow.seal()
            self._mark_failed(user_id, db, job, exc.code, str(exc), level="warning", status="cancelled")
            outcome.status = "cancelled"
            outcome.error_code = exc.code
            outcome.error_message = str(exc)
        except ConflictError:
            db.rollback()
            self._mark_failed(user_id, db, job, "DB_LOCKED", "数据库繁忙，无法完成同步")
            raise
        except OperationalError as exc:
            db.rollback()
            if self._is_locked(db, exc):
                self._mark_failed(user_id, db, job, "DB_LOCKED", "数据库繁忙，无法完成同步")
                raise ConflictError(
                    "数据库繁忙（SQLite 写锁竞争），请稍后重试",
                    detail={"reason": "db_locked", "retry_after_s": 2},
                ) from exc
            self._mark_failed(user_id, db, job, ErrorCode.INTERNAL_ERROR, str(exc)[:512])
            raise
        except AdapterError as exc:
            db.rollback()
            stop = flow.seal() if flow else None
            outcome.status = "cancelled" if stop else "failed"
            outcome.error_code = stop or exc.code
            outcome.error_message = str(ApprovalStopped(stop)) if stop else str(exc)
            self._mark_failed(user_id, db, job, outcome.error_code, outcome.error_message,
                              level="warning" if stop else "error", status=outcome.status)
            if request.scope == "activities" and not stop:
                outcome.training_metrics = self._skip_training_after_activity_failure(
                    user_id, db, job, events, event_budget
                )
        except Exception as exc:  # noqa: BLE001 - 兜底：任务必须落到终态
            db.rollback()
            self._mark_failed(user_id, db, job, ErrorCode.INTERNAL_ERROR, str(exc)[:512])
            outcome.status = "failed"
            outcome.error_code = ErrorCode.INTERNAL_ERROR
            outcome.error_message = str(exc)
            if request.scope == "activities":
                outcome.training_metrics = self._skip_training_after_activity_failure(
                    user_id, db, job, events, event_budget
                )
            logger.exception("sync_pipeline_error", extra={"user_id": user_id})

        self._collect(outcome, job)
        data_source.last_synced_at = _utcnow()
        data_source.last_sync_result = outcome.status
        # 只有完整成功才推进数据源级水位；partial/failed 保留旧值，下次自动重试该窗口。
        if outcome.status == "succeeded":
            data_source.watermark_at = job.requested_until or _utcnow()
        db.commit()
        outcome.events = events
        return outcome

    # ------------------------------------------------------------- 管线主体
    def _execute(
        self,
        user_id: int,
        db: Session,
        job: SyncJob,
        data_source: DataSource,
        request: SyncRequest,
        adapter: SourceAdapter | None,
        events: list[dict],
        budget: dict,
    ) -> dict:
        if adapter is None:
            raise AdapterError("数据源未配置适配器，无法取数", code="ADAPTER_NOT_CONFIGURED", retryable=False)

        now = _utcnow()
        # 增量窗口：默认从「上次完整成功的水位 − 重叠窗口」续跑，不再每次回溯 30 天。
        # 首次同步/无水位时保留原有 30 天回看（产品基线）；历史补齐必须显式 since。
        try:
            mode = normalize_mode(
                (request.options or {}).get("mode"),
                requested_since=request.since, full=request.full,
            )
            window = resolve_window(
                mode=mode,
                now=now,
                requested_since=_utc_naive(request.since) if request.since else None,
                requested_until=_utc_naive(request.until) if request.until else None,
                last_success_until=sync_repo.last_success_until(user_id, db, data_source.id),
                coverage_start=_coverage_start(data_source),
                lookback_days=DEFAULT_WINDOW_DAYS,
            )
        except WindowError as exc:
            raise ValidationAppError(str(exc)) from exc
        since, until = window.since, window.until
        job.requested_since = since
        job.requested_until = until
        job.checkpoint = {
            **(job.checkpoint or {}),
            "window": window.as_dict(),
            "stages": {"activities": "fetching"},
        }
        db.commit()
        self._event(
            user_id, db, job.id, "window",
            f"取数窗口 {since.date()}~{until.date()}（{mode}：{window.reason}）"
            f"{'，已按 Provider 可用起始日截断' if window.limited_by_coverage else ''}",
            events=events, budget=budget, payload=window.as_dict(),
        )
        # 记录 Provider 覆盖起点必须发生在取数之后：空窗口不能证明"Provider 从这里开始有数据"。
        # 旧逻辑在取数前就用窗口下界写入 coverage_start，实测把一个只有 30 天回看的首次
        # 同步写成了真实覆盖起点，之后所有更早的历史都被钳制掉（COROS 因此永远补不回 9 月）。
        self._heartbeat(db, job, phase="fetch")

        cfg = SourceConfig(
            source_type=data_source.source_type,
            data_source_id=data_source.id,
            name=data_source.name,
            options=dict(data_source.config_json or {}),
            has_credentials=bool(data_source.credentials_enc),
        )
        page: PageResult = adapter.fetch_page(cfg, None, since, until)
        meta = dict(page.server_meta or {})
        records: list[dict] = list(page.records or [])
        truncated = bool(meta.get("truncated"))
        # R4-C1（P1-03 防御层）：适配器已在取数过程中执行条数上限；这里再断言一次，
        # 任何适配器实现都无法把超过上限的记录送进入库流程。
        limit = meta.get("limit")
        if isinstance(limit, int) and not isinstance(limit, bool) and len(records) > limit:
            raise AdapterError(
                f"取数 {len(records)} 条超过来源侧上限 {limit}，拒绝入库",
                code="ACTIVITY_LIMIT_EXCEEDED",
            )
        # R4-C1（P1-02）：窗口外记录由适配器剔除，这里计入拒绝数，绝不静默丢弃。
        excluded: list[dict] = list(meta.get("excluded") or [])
        # 厂商返回了、但这条记录自身不完整/不可识别：逐条拒绝并保留原因，不影响其它记录。
        provider_rejected: list[dict] = list(meta.get("provider_rejected") or [])
        job.fetched = len(records)
        job.pages = int(meta.get("pages") or 1)
        self._event(user_id, db, job.id, "page",
                    f"取数完成：{len(records)} 条（窗口 {since.date()}~{until.date()}）",
                    events=events, budget=budget,
                    payload={"truncated": truncated, "limit": limit,
                             "limit_reached": bool(meta.get("limit_reached")),
                             "excluded_out_of_window": len(excluded),
                             "verification": meta.get("verification"),
                             "pagination": meta.get("pagination_warnings") or []})
        if truncated:
            self._event(user_id, db, job.id, "page",
                        "命中 limit 上限，结果可能被截断；本次不宣称数据完整",
                        level="warning", code="RESULT_TRUNCATED", events=events, budget=budget)
        elif not records:
            # 空窗口是"请求成功、该区间确实没有记录"，必须和"取数失败"分开说，
            # 否则用户会以为是解析器坏了（实测 COROS 曾把空结果报成 GATE_HEADER_INVALID）。
            self._event(user_id, db, job.id, "page",
                        f"该区间没有记录：{since.date()}~{until.date()}（空结果，不是取数失败）",
                        code="RESULT_EMPTY", events=events, budget=budget,
                        payload={"window": {"since": since.date().isoformat(),
                                           "until": until.date().isoformat()},
                                 "empty": True})
        if records:
            # 用"本次真的取到的最早一条记录"作为覆盖证据：既能在首次同步写入，
            # 也能在历史被证伪（观测到更早的数据）时把错误的旧值下移。
            earliest = self._earliest_record_start(records)
            if earliest is not None:
                _record_coverage_start(user_id, db, data_source, earliest,
                                       reason="observed_earliest_record")
        if excluded:
            self._event(user_id, db, job.id, "page",
                        f"授权窗口外记录 {len(excluded)} 条已被剔除，未写入业务表",
                        level="warning", code="ACTIVITY_OUT_OF_WINDOW",
                        events=events, budget=budget)
        if provider_rejected:
            self._event(user_id, db, job.id, "page",
                        f"厂商记录中有 {len(provider_rejected)} 条自身不完整，已逐条拒绝（原因见下）",
                        level="warning", code="PROVIDER_RECORD_REJECTED",
                        events=events, budget=budget)
        self._heartbeat(db, job, phase="normalize")

        normalized, rejected = self._normalize_all(adapter, records)
        if page.enforce_requested_window:
            # A date-only query can include additional activities on either
            # boundary day. Filter canonical times before deduplication and writes.
            in_window = []
            for record in normalized:
                if since <= _utc_naive(record.started_at) <= until:
                    in_window.append(record)
                else:
                    rejected.append({"reason": "ACTIVITY_OUT_OF_WINDOW", "field": "started_at"})
            normalized = in_window
        # 窗口外剔除与标准化拒绝合并计数，保证"不完整"不会被报告成完整成功。
        rejected = [*rejected, *excluded, *provider_rejected]
        content_rejected = [item for item in rejected if _is_vendor_content_reject(item)]
        blocking_rejected = [item for item in rejected if not _is_vendor_content_reject(item)]
        stats = {
            "created": 0, "updated": 0, "duplicate": 0,
            "skipped_invalid": len(rejected), "failed_records": 0,
            "dedup_payload": 0, "truncated": truncated,
            # 只有"取数不完整/我方还救得回来"的拒绝才阻塞覆盖水位。
            "blocking_rejected": len(blocking_rejected),
            "content_rejected": len(content_rejected),
        }
        self._event(user_id, db, job.id, "normalize",
                    f"标准化：通过 {len(normalized)} 条，拒绝 {len(rejected)} 条"
                    f"（其中厂商内容不可用 {len(content_rejected)} 条）",
                    events=events, budget=budget)
        for item in rejected:
            observed = item.get("observed")
            self._event(user_id, db, job.id, "error",
                        f"记录被拒绝：{item['reason']}（字段 {item.get('field') or '-'}"
                        f"{'' if observed is None else f'，观测值 {observed}'}）",
                        level="warning", code=item["reason"], events=events, budget=budget,
                        payload={"observed": observed} if observed is not None else None)

        unique, dedup = self._dedupe(normalized)
        stats["dedup_payload"] = dedup
        if dedup:
            self._event(user_id, db, job.id, "dedup",
                        f"同一次响应内重复记录 {dedup} 条，已按幂等键折叠",
                        events=events, budget=budget)

        enrich = getattr(adapter, "enrich_activities", None)
        if unique and callable(enrich):
            failures = enrich(unique)
            stats["enrichment_failed"] = bool(failures)
            for code, count in failures.items():
                self._event(user_id, db, job.id, "error",
                            f"活动详情或圈数据未完整同步（{count} 项）",
                            level="warning", code=code, events=events, budget=budget)

        if flow := active_flow.get():
            flow.check()
        self._persist(user_id, db, job, data_source, unique, stats, events, budget)
        return stats

    # ------------------------------------------------------------- 子步骤
    def _normalize_all(self, adapter: SourceAdapter,
                       records: Iterable[dict]) -> tuple[list[NormalizedRecord], list[dict]]:
        normalize_many = getattr(adapter, "normalize_records", None)
        if callable(normalize_many):
            outcome = normalize_many(list(records))
            return list(outcome.records or []), list(outcome.rejected or [])
        normalized: list[NormalizedRecord] = []
        rejected: list[dict] = []
        for index, raw in enumerate(records):
            try:
                normalized.append(adapter.normalize(raw))
            except (AdapterError, NormalizationError) as exc:
                rejected.append({"index": index, "reason": getattr(exc, "code", None) or "NORMALIZE_ERROR"})
        return normalized, rejected

    @staticmethod
    def _dedupe(records: Iterable[NormalizedRecord]) -> tuple[list[NormalizedRecord], int]:
        seen: set[str] = set()
        unique: list[NormalizedRecord] = []
        duplicates = 0
        for record in records:
            if record.source_record_id in seen:
                duplicates += 1
                continue
            seen.add(record.source_record_id)
            unique.append(record)
        return unique, duplicates

    def _persist(self, user_id: int, db: Session, job: SyncJob, data_source: DataSource,
                 records: list[NormalizedRecord], stats: dict,
                 events: list[dict], budget: dict) -> None:
        for start in range(0, len(records), BATCH_SIZE):
            if flow := active_flow.get():
                flow.check()
            chunk = records[start:start + BATCH_SIZE]
            for record in chunk:
                try:
                    with db.begin_nested():
                        result: UpsertResult = upsert_normalized(
                            db, user_id=user_id, data_source_id=data_source.id,
                            source_type=data_source.source_type, record=record,
                        )
                        # T08：只有主来源结果可以替换子结构；duplicate 也放行（重拉可能首次带来
                        # Lap/Streams，而 T06 已把子结构从 source_payload_hash 解耦）。
                        if record.laps is not None or record.streams is not None:
                            for target_id in substructure_targets(result):
                                activity = db.get(Activity, target_id)
                                persist_substructures(db, activity, record.laps, record.streams)
                except Exception as exc:  # noqa: BLE001 - 单条失败隔离
                    stats["failed_records"] += 1
                    self._event(user_id, db, job.id, "error",
                                f"入库失败：{type(exc).__name__}",
                                level="error", code="PERSIST_FAILED",
                                record_ref=record.source_record_id, events=events, budget=budget)
                    continue
                # 统计口径（规划 §E.9）：skipped_non_primary 计入 updated_count，不新增列。
                counter = {"created": "created", "updated": "updated",
                           "duplicate": "duplicate", "protected": "duplicate",
                           "skipped_non_primary": "updated"}[result.kind]
                stats[counter] += 1
            job.created_count = stats["created"]
            job.updated_count = stats["updated"]
            job.skipped_duplicate = stats["duplicate"] + stats["dedup_payload"]
            job.skipped_invalid = stats["skipped_invalid"]
            job.failed_records = stats["failed_records"]
            db.commit()
            self._heartbeat(db, job, phase="persist",
                            last_key=chunk[-1].source_record_id if chunk else None)
        self._event(user_id, db, job.id, "insert",
                    f"入库完成：新增 {stats['created']}，更新 {stats['updated']}，"
                    f"重复 {stats['duplicate'] + stats['dedup_payload']}，"
                    f"拒绝 {stats['skipped_invalid']}，失败 {stats['failed_records']}",
                    events=events, budget=budget)

    def _run_health(
        self, user_id: int, db: Session, job: SyncJob, data_source: DataSource,
        request: SyncRequest, adapter: SourceAdapter | None, outcome: SyncOutcome,
        events: list[dict], budget: dict,
    ) -> None:
        fetch = getattr(adapter, "fetch_health", None)
        if not callable(fetch):
            raise AdapterError("数据源没有可用的健康工具", code="HEALTH_NOT_SUPPORTED")

        since, until = _training_window(user_id, db, request.until, days=7 if request.since else 1)
        if request.since is not None:
            _, requested_day = _training_window(user_id, db, request.since, days=1)
            if requested_day < since:
                raise AdapterError("健康同步最多允许七个自然日", code="HEALTH_WINDOW_TOO_LARGE")
            since = requested_day
        self._heartbeat(db, job, phase="health")
        fetched = fetch(since, until, latest=request.since is None and request.until is None)
        if (flow := active_flow.get()) and (stop := flow.seal()):
            raise ApprovalStopped(stop)
        counts = vendor_health.persist_health(user_id, db, data_source.source_type, data_source.id, fetched)
        job.checkpoint = {
            **(job.checkpoint or {}),
            "health": {**counts, "issues": fetched.issues, "start_date": since.isoformat(),
                       "end_date": until.isoformat()},
        }
        if active_flow.get() and data_source.source_type == "coros_mcp":
            snapshot = fetched.snapshots.get("queryFitnessAssessmentOverview")
            if snapshot:
                # The vendor supplies no date. Keep the observed values outside dated metrics.
                job.checkpoint = {**job.checkpoint, "coros_fitness_snapshot": snapshot}
        saved = counts["created"] + counts["updated"] + counts["duplicate"]
        problem = bool(fetched.issues or counts["rejected"])
        status = ("partial" if saved or job.checkpoint.get("coros_fitness_snapshot") else "failed") if problem else "succeeded"
        reasons = list(fetched.issues.values())
        code = next(iter(reasons), "HEALTH_PERSIST_REJECTED") if problem else None
        if "OWNER_APPROVAL_REQUIRED" in reasons:
            code = "OWNER_APPROVAL_REQUIRED"
        sync_repo.mark_job_finished(user_id, db, job, status=status, error_code=code, error_message=None)
        outcome.status, outcome.error_code = status, code
        db.commit()
        self._event(user_id, db, job.id, "insert" if not problem else "error",
                    f"健康同步结束：{status}，处理指标 {saved} 项",
                    level="warning" if problem else "info", code=code, events=events, budget=budget)

    def _metrics_window_days(self, db: Session, data_source: DataSource,
                             request: SyncRequest) -> int:
        """训练指标窗口：稳态只回看最近 7 天，满 7 天做一次 28 天全量。

        实测（2026-11-30，`_work/p9-sync`）：28 天窗口是**单次 MCP 调用 58 秒**，
        而活动取数只有 ~19 秒 —— 每次同步都重读 28 天是总耗时的主要来源。

        完整性不变差：最近 7 天每次同步都刷新（厂商修正能落到），
        更早的日子靠"每 7 天一次的 28 天全量"覆盖；`full`/`backfill` 模式始终 28 天。
        """
        marker = (data_source.config_json or {}).get("metrics_full_refreshed_at")
        if request.full or request.since is not None:
            _mark_metrics_full_refresh(db, data_source)
            return TRAINING_WINDOW_DAYS
        if not isinstance(marker, str) or not marker:
            _mark_metrics_full_refresh(db, data_source)
            return TRAINING_WINDOW_DAYS
        parsed = _parse_iso(marker)
        if parsed is None or (_utcnow() - parsed) >= METRICS_FULL_REFRESH_INTERVAL:
            _mark_metrics_full_refresh(db, data_source)
            return TRAINING_WINDOW_DAYS
        return METRICS_RECENT_DAYS

    def _run_training_metrics(        self, user_id: int, db: Session, job: SyncJob, data_source: DataSource,
        request: SyncRequest, adapter: SourceAdapter | None,
        events: list[dict], budget: dict,
    ) -> dict:
        """T10 子任务：独立取数、独立事务；绝不向活动同步抛异常。

        顺序：先完成活动入库 → commit 释放写事务 → 网络取趋势 → 单事务持久化。
        失败只写子任务结果与事件，活动记录保持已提交状态。
        """
        if not request.include_training_metrics:
            return self._record_training_summary(
                user_id, db, job, events, budget,
                {"executed": False, "status": "skipped", "reason": "disabled"},
            )
        if adapter is None or not getattr(adapter, "supports_training_metrics", False):
            return self._record_training_summary(
                user_id, db, job, events, budget,
                {"executed": False, "status": "skipped", "reason": "not_applicable"},
            )
        if db.in_transaction():
            db.commit()

        summary: dict = {
            "executed": True,
            "status": "failed",
        }
        try:
            window_days = self._metrics_window_days(db, data_source, request)
            start_day, end_day = _training_window(user_id, db, request.until, days=window_days)
            summary.update({
                "start_date": start_day.isoformat(),
                "end_date": end_day.isoformat(),
                "window_days": window_days,
            })
            trend = adapter.fetch_training_load_trend(  # type: ignore[attr-defined]
                start_day.isoformat(), end_day.isoformat()
            )
            if flow := active_flow.get():
                flow.check()
            outcome = training_metrics.persist_training_load_trend(
                user_id, db, trend, data_source_id=data_source.id,
                fetched_at=_utcnow(),
            )
            db.commit()
            summary.update({
                "status": "partial" if outcome.rejected else "succeeded",
                "fetched_days": len(trend.points),
                "days_with_data": trend.days_with_data,
                "created": outcome.created,
                "updated": outcome.updated,
                "duplicate": outcome.duplicate,
                "rejected": outcome.rejected,
                "failed": 0,
                "last_synced_at": _iso(_utcnow()),
            })
        except ApprovalStopped:
            raise
        except Exception as exc:  # noqa: BLE001 - 子任务失败不能触发活动同步回滚
            db.rollback()
            code = (
                "DATA_SOURCE_AMBIGUITY"
                if isinstance(exc, training_metrics.DataSourceAmbiguity)
                else str(getattr(exc, "code", "TRAINING_METRICS_FAILED"))[:64]
            )
            summary.update({
                "status": "failed",
                "error_code": code,
                "error_message": str(exc)[:512],
                "last_synced_at": _iso(_utcnow()),
            })
        return self._record_training_summary(user_id, db, job, events, budget, summary)

    def _skip_training_after_activity_failure(
        self, user_id: int, db: Session, job: SyncJob,
        events: list[dict], budget: dict,
    ) -> dict:
        summary = {
            "executed": False,
            "status": "skipped",
            "reason": "activity_sync_failed",
            "last_synced_at": _iso(_utcnow()),
        }
        return self._record_training_summary(user_id, db, job, events, budget, summary)

    def _record_training_summary(
        self, user_id: int, db: Session, job: SyncJob,
        events: list[dict], budget: dict, summary: dict,
    ) -> dict:
        checkpoint = dict(job.checkpoint or {})
        checkpoint["training_metrics"] = summary
        # 只有真正执行了训练指标子任务才推进阶段；COROS/禁用等 skipped
        # 不得改写既有活动同步的 checkpoint 语义（兼容旧任务契约）。
        if summary.get("executed"):
            checkpoint["phase"] = "training_metrics"
        job.checkpoint = checkpoint
        try:
            db.commit()
        except Exception:  # noqa: BLE001 - 收尾兜底
            db.rollback()
        status = summary.get("status")
        event_type = "training" if status == "succeeded" else "error"
        level = "info" if status == "succeeded" else "warning"
        message = (
            f"训练指标同步：{status}"
            f"（{summary.get('start_date', '-')}~{summary.get('end_date', '-')}，"
            f"新增 {summary.get('created', 0)}，更新 {summary.get('updated', 0)}，"
            f"跳过 {summary.get('duplicate', 0) + summary.get('rejected', 0)}"
            f"{'，' + str(summary.get('error_message')) if summary.get('error_message') else ''}）"
        )
        try:
            self._event(user_id, db, job.id, event_type, message,
                        level=level, code="TRAINING_METRICS",
                        payload={"training_metrics": summary},
                        events=events, budget=budget)
        except Exception:  # noqa: BLE001 - 日志失败不得改变已提交状态
            db.rollback()
        return summary

    # ------------------------------------------------------------- 状态收尾
    def _finish(self, user_id: int, db: Session, job: SyncJob, stats: dict,
                outcome: SyncOutcome) -> None:
        persisted = stats["created"] + stats["updated"] + stats["duplicate"] + stats["dedup_payload"]
        rejected = stats["skipped_invalid"]
        failed = stats["failed_records"]
        truncated = bool(stats.get("truncated"))
        # 「厂商内容不可用」的拒绝（无距离/运动码未收录/越界/边界日）不是取数缺陷：
        # 它们仍让状态停在 partial（如实反映有记录没入库），但不阻塞覆盖水位。
        blocking = int(stats.get("blocking_rejected", rejected))

        if persisted == 0 and (blocking or failed):
            status, code = "failed", "NO_RECORDS_PERSISTED"
        elif truncated:
            # 截断是"没取全"，必须有自己的错误码，不能和"详情失败"混成一个 partial。
            status, code = "partial", "RESULT_TRUNCATED"
        elif blocking or failed:
            status, code = "partial", None
        elif rejected:
            status, code = "partial", "VENDOR_CONTENT_REJECTED"
        elif stats.get("enrichment_failed"):
            status, code = "partial", "ACTIVITY_ENRICHMENT_PARTIAL"
        else:
            status, code = "succeeded", None

        training = stats.get("training") or {}
        training_status = training.get("status")
        if status == "succeeded" and training_status in {"failed", "partial"}:
            status, code = "partial", "TRAINING_METRICS_PARTIAL"
        elif status == "failed" and training_status == "succeeded":
            # 活动主结果为失败时仍保留失败；训练指标成功不能掩盖活动失败。
            pass
        elif status == "partial" and training_status == "failed":
            code = "TRAINING_METRICS_PARTIAL"

        job.skipped_duplicate = stats["duplicate"] + stats["dedup_payload"]
        job.skipped_invalid = rejected
        job.failed_records = failed
        self._record_stage_checkpoint(job, status=status, stats=stats)
        sync_repo.mark_job_finished(user_id, db, job, status=status, error_code=code,
                                    error_message=None)
        outcome.status = status
        outcome.error_code = code
        event_type = "insert" if status == "succeeded" else "error"
        level = "info" if status == "succeeded" else "warning"
        training_text = ""
        if training:
            training_text = (
                f"，训练指标 {training.get('status')}"
                f"（新增 {training.get('created', 0)}，更新 {training.get('updated', 0)}，"
                f"跳过 {training.get('duplicate', 0) + training.get('rejected', 0)}）"
            )
        self._event(user_id, db, job.id, event_type,
                    f"同步结束：{status}（新增 {stats['created']}，更新 {stats['updated']}，"
                    f"重复 {job.skipped_duplicate}，拒绝 {rejected}，失败 {failed}"
                    f"{'，结果可能截断' if truncated else ''}{training_text}）",
                    level=level, code=code)
        db.commit()

    def _record_stage_checkpoint(self, job: SyncJob, *, status: str, stats: dict) -> None:
        """按阶段记录检查点：只有**摘要取全了**才推进水位。

        四种"不完整"必须分开（2026-11-30 / 12-01 两次审计结论）：

        - ``truncated``：**根本没取全**（命中来源侧条数上限）→ 阻塞水位；
        - ``failed_records``：活动本体写库失败 → 阻塞水位；
        - ``blocking_rejected``：我方解析/契约层拒绝，还可能救回来 → 阻塞水位；
        - ``enrichment_failed`` / ``content_rejected``：摘要已经拿到，缺的只是详情、圈次，
          或厂商自己就没给可用记录 → **不阻塞摘要水位**，只把 ``stages.details`` 标成 pending。
          这正是任务书要求的"摘要、详情、圈次解耦"：详情失败不能让人每天重跑整段窗口。

        以前 ``truncated`` 被当成"详情小瑕疵"，水位照推 → 被截断掉的活动**永远不会再取**，
        属于静默丢数据。现在截断一律不推进水位，并把阶段标成 ``truncated`` 以便诊断。
        """
        checkpoint = dict(job.checkpoint or {})
        window = checkpoint.get("window") or {}
        stages = dict(checkpoint.get("stages") or {})
        truncated = bool(stats.get("truncated"))
        blocking = int(stats.get("blocking_rejected") or 0)
        activities_ok = not stats.get("failed_records") and not blocking
        covered = status == "succeeded" or (
            status == "partial" and activities_ok and not truncated)
        if truncated:
            stages["activities"] = "truncated"
        elif covered:
            stages["activities"] = "complete"
        elif status == "partial":
            stages["activities"] = "partial"
        else:
            stages["activities"] = "failed"
        stages["details"] = "pending" if stats.get("enrichment_failed") else "complete"
        checkpoint["stages"] = stages
        checkpoint["coverage"] = {
            "truncated": truncated,
            "activities_covered": covered,
            "blocking_rejected": blocking,
            # 厂商内容不可用（无距离/运动码未收录/越界/边界日）：如实记录条数，
            # 不阻塞水位，但保留证据，方便日后补齐映射后做定向补录。
            "content_rejected": int(stats.get("content_rejected") or 0),
            "details_pending": bool(stats.get("enrichment_failed")),
            # 兼容旧字段（历史检查点与诊断脚本读的就是这个键）
            "details_ok": not stats.get("enrichment_failed"),
            "complete": covered,
        }
        watermark = next_watermark(
            until=_parse_iso(window.get("until")),
            status="succeeded" if covered else status,
        )
        if watermark is not None and covered:
            checkpoint["watermark"] = _iso(watermark)
        if stats.get("failed_records") or stats.get("enrichment_failed"):
            checkpoint["details_pending"] = True
        job.checkpoint = checkpoint

    def _mark_failed(self, user_id: int, db: Session, job: SyncJob, code: str,
                     message: str, *, level: str = "error", status: str = "failed") -> None:
        try:
            checkpoint = dict(job.checkpoint or {})
            stages = dict(checkpoint.get("stages") or {})
            stages["activities"] = "cancelled" if status == "cancelled" else "failed"
            checkpoint["stages"] = stages
            job.checkpoint = checkpoint
            sync_repo.mark_job_finished(user_id, db, job, status=status,
                                        error_code=str(code)[:64], error_message=message[:512])
            self._event(user_id, db, job.id, "error", f"{code}: {message}", level=level, code=str(code)[:64])
            db.commit()
        except Exception:  # noqa: BLE001 - 普通失败收尾不得掩盖原始异常
            db.rollback()
            if status == "cancelled":
                raise

    def _collect(self, outcome: SyncOutcome, job: SyncJob) -> None:
        outcome.fetched = job.fetched
        outcome.created = job.created_count
        outcome.updated = job.updated_count
        outcome.merged = job.merged_count
        outcome.skipped_duplicate = job.skipped_duplicate
        outcome.skipped_invalid = job.skipped_invalid
        outcome.failed_records = job.failed_records
        checkpoint = job.checkpoint or {}
        if isinstance(checkpoint.get("training_metrics"), dict):
            outcome.training_metrics = dict(checkpoint["training_metrics"])

    # ------------------------------------------------------------- 心跳/回收
    @staticmethod
    def _earliest_record_start(records: list[dict]) -> datetime | None:
        """取本次响应里最早一条记录的开始时间（UTC naive）；取不到返回 None。"""
        candidates: list[datetime] = []
        for record in records:
            if not isinstance(record, dict):
                continue
            for key in ("started_at", "start_time", "startTimestamp", "start_timestamp"):
                value = record.get(key)
                if isinstance(value, datetime):
                    candidates.append(_utc_naive(value) if value.tzinfo else value)
                    break
                if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                    seconds = value / 1000 if value > 10_000_000_000 else value
                    candidates.append(datetime.fromtimestamp(seconds, UTC).replace(tzinfo=None))
                    break
        return min(candidates) if candidates else None

    def _heartbeat(self, db: Session, job: SyncJob, *, phase: str,
                   last_key: str | None = None) -> None:
        checkpoint = dict(job.checkpoint or {})
        checkpoint.update({"heartbeat_at": _iso(_utcnow()), "phase": phase})
        if last_key:
            checkpoint["last_key"] = last_key
        job.checkpoint = checkpoint
        db.commit()

    def _reap_stale_jobs(self, user_id: int, db: Session, data_source: DataSource, *,
                         desktop_run: str | None = None) -> None:
        """只回收**心跳过期**的 running 任务；心跳新鲜的任务交给并发保护处理。"""
        rows = db.execute(
            select(SyncJob).where(
                SyncJob.data_source_id == data_source.id,
                SyncJob.status == "running",
            )
        ).scalars().all()
        now = _utcnow()
        reaped = False
        for job in rows:
            checkpoint = job.checkpoint or {}
            reference = _parse_iso(checkpoint.get("heartbeat_at")) or job.started_at or job.created_at
            if reference is None:
                continue
            previous_run = checkpoint.get("mcp_desktop_run")
            interrupted = desktop_run and previous_run and previous_run != desktop_run
            if not interrupted and (now - reference).total_seconds() <= STALE_AFTER_S:
                continue
            # 回收前二次确认：重新读一次状态，避免与正常收尾竞争
            db.refresh(job)
            if job.status != "running":
                continue
            job.status = "failed"
            job.finished_at = now
            job.error_code = "MCP_APPROVAL_INTERRUPTED" if interrupted else "JOB_STALE"
            job.error_message = ("桌面应用已重启，请重新确认读取" if interrupted else "任务心跳过期，判定为中断并回收")
            sync_repo.add_sync_event(
                user_id, db, sync_job_id=job.id, event_type="retry",
                message=f"回收僵尸任务 {job.id}（心跳 {_iso(reference)} 已过期）",
                level="warning", code=job.error_code,
            )
            reaped = True
        if reaped:
            db.commit()

    # ------------------------------------------------------------- 并发/锁
    def _acquire_lock(self, user_id: int, db: Session, data_source: DataSource) -> None:
        """同步互斥（D-02）。

        - MySQL：``SELECT ... FOR UPDATE`` 由数据库串行化；
        - SQLite：``FOR UPDATE`` 会被静默丢弃，靠 ``uk_job_running`` 兜底。
        """
        if db.get_bind().dialect.name == "mysql":
            locked = db.execute(
                select(DataSource.id).where(DataSource.id == data_source.id).with_for_update()
            ).scalar_one_or_none()
            if locked is None:
                raise ConflictError("数据源已被其他会话锁定")
        running = db.execute(
            select(SyncJob.id).where(
                SyncJob.data_source_id == data_source.id,
                SyncJob.status == "running",
            )
        ).scalar_one_or_none()
        if running is not None:
            raise ConflictError(f"数据源已有进行中的同步任务（job={running}）")

    @staticmethod
    def _is_locked(db: Session, exc: OperationalError) -> bool:
        dialect = db.get_bind().dialect.name
        return dialect == "sqlite" and "database is locked" in str(exc).lower()

    def _raise_if_locked(self, db: Session, exc: OperationalError) -> None:
        if self._is_locked(db, exc):
            raise ConflictError(
                "数据库繁忙（SQLite 写锁竞争），请稍后重试",
                detail={"reason": "db_locked", "retry_after_s": 2},
            ) from exc
        raise exc

    # ------------------------------------------------------------- 日志
    def _event(self, user_id: int, db: Session, job_id: int, event_type: str, message: str,
               *, level: str = "info", code: str | None = None, record_ref: str | None = None,
               payload: dict | None = None, events: list[dict] | None = None,
               budget: dict | None = None) -> dict:
        entry = {"job_id": job_id, "event_type": event_type, "level": level,
                 "message": message, "code": code}
        if budget is not None:
            if budget["left"] <= 0:
                return entry
            budget["left"] -= 1
        logger.info("sync_event", extra={"user_id": user_id, "extra_fields": redact({"message": message})})
        sync_repo.add_sync_event(
            user_id, db, sync_job_id=job_id, event_type=event_type, message=message,
            level=level, code=code, record_ref=record_ref, payload=payload,
        )
        # 日志独立提交：后续失败回滚不能把用户可见的同步日志一起丢掉
        db.commit()
        if events is not None:
            events.append(entry)
        return entry


_service: SyncService | None = None



def get_sync_service() -> SyncService:
    global _service
    if _service is None:
        _service = SyncService()
    return _service


__all__ = [
    "BATCH_SIZE",
    "DEFAULT_WINDOW_DAYS",
    "STALE_AFTER_S",
    "SyncOutcome",
    "SyncRequest",
    "SyncService",
    "get_sync_service",
]
