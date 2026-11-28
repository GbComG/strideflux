"""P2-T3 手动导入执行管线：校验 → 标准化 → 幂等入库 → 任务/事件/文件记录。

边界（docs/development/P2_T3_IMPORT_EXECUTION_DESIGN.md）：
- 只处理离线手动 CSV/JSON，不发起任何外部请求；
- 落库复用 ``sync_persist.upsert_normalized``，不重复建设幂等/手动编辑保护逻辑；
- 规则引擎（``services/validation``）本轮冻结，只调用公开接口，不修改其实现；
- 所有写入带 ``user_id``；单行 SAVEPOINT 隔离；dry_run 不产生任何持久写入。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import ConflictError
from app.models.activity import Activity
from app.models.source import ImportedFile, SyncJob
from app.repository import sync as sync_repo
from app.repository import users as users_repo
from app.services.activity_substructures import persist_substructures
from app.services.import_mapping import parse_mapping_param, resolve_mapping
from app.services.import_parser import parse_upload
from app.services.normalization import (
    NormalizationError,
    NormalizedRecord,
    RawRecord,
    get_normalization_service,
)
from app.services.sync_persist import (
    substructure_targets,
    find_source,
    upsert_normalized,
)
from app.services.validation import ValidatableRow, validate_batch

MANUAL_SOURCE_NAME = "手动导入"
BATCH_SIZE = 50
MAX_EVENTS_PER_JOB = 200
MAX_ERROR_ITEMS = 2000
_FALLBACK_TZ_OFFSET_MIN = 480


class JobVisibilityError(RuntimeError):
    """任务行提交后仍不可见：属持久化/可见性故障，不是越权访问。

    与仓储层的内置 ``PermissionError`` 区分：后者经全局兜底处理器会被映射成
    「HTTP 500 服务内部错误」，语义上会误导为权限问题（C-5）。
    """


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(value: datetime) -> str:
    return value.replace(tzinfo=None).isoformat(timespec="seconds")


def _json_safe(value: Any) -> Any:
    """把 Decimal / 非 JSON 类型往返成可入库的 JSON 结构；不改写原始对象。"""
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def resolve_tz_offset(user_id: int, db: Session, explicit_offset: int | None) -> tuple[int, str]:
    """时区解析：显式 tz_offset_min > 档案 timezone > 默认（与预览口径一致）。"""
    if explicit_offset is not None:
        return explicit_offset, "导入参数"
    profile = users_repo.get_profile(user_id, db)
    timezone_name = getattr(profile, "timezone", None) if profile is not None else None
    if timezone_name:
        try:
            from zoneinfo import ZoneInfo

            offset = datetime.now(ZoneInfo(timezone_name)).utcoffset()
            if offset is not None:
                return int(offset.total_seconds() // 60), f"档案时区 {timezone_name}"
        except (KeyError, ValueError, OSError):
            pass
    return _FALLBACK_TZ_OFFSET_MIN, "fallback"


@dataclass(slots=True)
class _Candidate:
    row_number: int
    raw: dict[str, Any]
    record: NormalizedRecord


@dataclass(slots=True)
class ExecutionResult:
    """执行结果（内存计数 + 行级错误），由端点投影为契约 ImportResult。

    计数口径（P2-1 修复后）：
    - ``internal_duplicate``：同一文件内完全重复行（引擎 `skipped_duplicate`），正常跳过；
    - ``skipped_duplicate``：与库内既有记录命中唯一键的重复（db 侧 duplicate/protected）；
    - ``skipped_invalid``：规则阻断或标准化失败，不入库；
    - ``failed_records``：落库阶段异常。
    响应契约无独立字段，``skipped = internal_duplicate + skipped_duplicate + skipped_invalid``。
    """

    sync_job_id: int
    status: str
    total: int
    created: int = 0
    updated: int = 0
    internal_duplicate: int = 0
    skipped_duplicate: int = 0
    skipped_invalid: int = 0
    failed_records: int = 0
    errors: list[dict[str, Any]] = field(default_factory=list)

    @property
    def merged(self) -> int:
        return self.updated

    def to_result(self) -> dict[str, Any]:
        return {
            "sync_job_id": self.sync_job_id,
            "status": self.status,
            "total": self.total,
            "created": self.created,
            "merged": self.merged,
            "skipped": self.internal_duplicate + self.skipped_duplicate + self.skipped_invalid,
            "failed": self.failed_records,
            "errors": self.errors[:MAX_ERROR_ITEMS],
        }


class ImportExecutor:
    """手动导入执行编排（解析/映射/校验/标准化之外的写库主体在本类）。"""

    def execute(
        self,
        user_id: int,
        db: Session,
        *,
        data: bytes,
        filename: str | None,
        format_hint: str | None,
        mapping_raw: str | None,
        dry_run: bool,
    ) -> ExecutionResult:
        settings = get_settings()
        table = parse_upload(
            data,
            filename=filename,
            format_hint=format_hint,
            max_file_bytes=settings.IMPORT_MAX_FILE_MB * 1024 * 1024,
            max_rows=settings.IMPORT_MAX_ROWS,
        )

        spec = parse_mapping_param(mapping_raw)
        aliases = get_normalization_service().field_aliases("manual")
        resolved = resolve_mapping(table.headers, spec, aliases)

        tz_offset_min, _tz_source = resolve_tz_offset(user_id, db, resolved.tz_offset_min)
        unit = resolved.units.get("distance")
        unit_hints = {"distance_m": unit} if unit else {}

        rows = [
            ValidatableRow(
                row_number=row_number,
                source_type="manual",
                raw=row,
                mapping=resolved.mapping,
                unit_hints=unit_hints,
                tz_offset_min=tz_offset_min,
            )
            for row_number, row in zip(table.row_numbers, table.rows)
        ]
        batch = validate_batch(rows, headers=table.headers)

        errors: list[dict[str, Any]] = []
        internal_duplicate = 0
        skipped_invalid = 0
        candidates: list[_Candidate] = []
        warning_messages: list[dict[str, Any]] = []
        info_messages: list[dict[str, Any]] = []

        for row_number, row, result in zip(table.row_numbers, table.rows, batch.rows):
            if result.skipped_duplicate:
                internal_duplicate += 1
                continue

            if result.blocking:
                skipped_invalid += 1
                blocking = [i.message for i in result.issues if i.level == "error"]
                errors.append({"row": row_number, "message": "; ".join(blocking) or "该行校验未通过"})
                continue

            for issue in result.issues:
                entry = {"row": row_number, "field": issue.field, "rule_id": issue.rule_id,
                          "message": issue.message}
                if issue.level == "warning":
                    warning_messages.append(entry)
                elif issue.level == "info":
                    info_messages.append(entry)

            record = self._normalize_row(
                row, row_number, resolved.mapping, unit_hints, tz_offset_min, errors,
                synthetic=table.synthetic,
            )
            if record is None:
                skipped_invalid += 1
                continue
            record.source_record_id = record.record_hash
            candidates.append(_Candidate(row_number=row_number, raw=row, record=record))

        if dry_run:
            # dry_run 不连库，库内重复（db 侧 duplicate）无法判定，记 0；
            # total / 内部重复 / 无效行口径与实跑一致。
            return ExecutionResult(
                sync_job_id=0,
                status="dry_run",
                total=len(table.rows),
                created=len(candidates),
                internal_duplicate=internal_duplicate,
                skipped_invalid=skipped_invalid,
                errors=errors,
            )

        return self._persist(
            user_id,
            db,
            table=table,
            data=data,
            filename=filename,
            resolved_mapping=resolved.mapping,
            resolved_units=resolved.units,
            tz_offset_min=tz_offset_min,
            candidates=candidates,
            errors=errors,
            warning_messages=warning_messages,
            info_messages=info_messages,
            internal_duplicate=internal_duplicate,
            skipped_invalid=skipped_invalid,
        )

    # ------------------------------------------------------------------ 标准化
    def _normalize_row(
        self,
        row: dict[str, Any],
        row_number: int,
        mapping: dict[str, str],
        unit_hints: dict[str, str],
        tz_offset_min: int,
        errors: list[dict[str, Any]],
        *,
        synthetic: bool,
    ) -> NormalizedRecord | None:
        service = get_normalization_service()
        raw = RawRecord(source_type="manual", source_record_id=str(row_number), payload=row)
        try:
            return service.normalize(
                raw,
                field_mapping=mapping,
                unit_hints=unit_hints,
                allow_unit_defaults=False,
                strict_units=True,
                tz_offset_min=tz_offset_min,
                synthetic=synthetic,
            )
        except NormalizationError as exc:
            errors.append({"row": row_number, "message": str(exc)})
            return None
        except (TypeError, ValueError) as exc:  # 防御：换算函数抛出非预期异常
            errors.append({"row": row_number, "message": f"该行换算失败：{exc}"})
            return None

    # ------------------------------------------------------------------ 落库
    def _persist(
        self,
        user_id: int,
        db: Session,
        *,
        table: Any,
        data: bytes,
        filename: str | None,
        resolved_mapping: dict[str, str],
        resolved_units: dict[str, str],
        tz_offset_min: int,
        candidates: list[_Candidate],
        errors: list[dict[str, Any]],
        warning_messages: list[dict[str, Any]],
        info_messages: list[dict[str, Any]],
        internal_duplicate: int,
        skipped_invalid: int,
    ) -> ExecutionResult:
        data_source = self._ensure_manual_source(user_id, db)

        running = db.execute(
            select(SyncJob.id).where(
                SyncJob.data_source_id == data_source.id,
                SyncJob.status == "running",
            )
        ).scalar_one_or_none()
        if running is not None:
            raise ConflictError(
                f"手动导入已有进行中的任务（job={running}）",
                detail={"reason": "running_job_conflict", "data_source_id": data_source.id},
            )

        job = sync_repo.create_sync_job(
            user_id, db, data_source_id=data_source.id, trigger_type="manual_import",
        )
        sync_repo.mark_job_running(user_id, db, job)
        job.checkpoint = {"heartbeat_at": _iso(_utcnow()), "phase": "started"}
        db.commit()

        event_budget = {"left": MAX_EVENTS_PER_JOB}
        self._event(user_id, db, job.id, "connect",
                    f"手动导入任务已创建：{len(table.rows)} 行", budget=event_budget)

        counters = {"created": 0, "updated": 0, "duplicate": 0, "failed": 0}

        for start in range(0, len(candidates), BATCH_SIZE):
            chunk = candidates[start:start + BATCH_SIZE]
            for cand in chunk:
                try:
                    with db.begin_nested():
                        result = upsert_normalized(
                            db,
                            user_id=user_id,
                            data_source_id=data_source.id,
                            source_type="manual",
                            record=cand.record,
                        )
                        # T08：手动导入与同步共用同一子结构门禁与替换逻辑。
                        if cand.record.laps is not None or cand.record.streams is not None:
                            for target_id in substructure_targets(result):
                                activity = db.get(Activity, target_id)
                                persist_substructures(db, activity, cand.record.laps, cand.record.streams)
                        self._attach_raw_payload(db, user_id, cand.record.source_record_id, cand.raw)
                except Exception as exc:  # noqa: BLE001 - 单条失败隔离，计入失败继续
                    counters["failed"] += 1
                    errors.append({"row": cand.row_number, "message": f"入库失败：{type(exc).__name__}"})
                    self._event(
                        user_id, db, job.id, "error",
                        f"入库失败（行 {cand.row_number}）：{type(exc).__name__}",
                        level="error", code="PERSIST_FAILED",
                        record_ref=cand.record.source_record_id, budget=event_budget,
                    )
                    continue

                if result.kind == "created":
                    counters["created"] += 1
                elif result.kind in ("updated", "skipped_non_primary"):
                    # §E.9：非主来源只刷来源行，统计上计入 updated_count。
                    counters["updated"] += 1
                else:  # duplicate / protected
                    counters["duplicate"] += 1

            job.created_count = counters["created"]
            job.updated_count = counters["updated"]
            job.skipped_duplicate = internal_duplicate + counters["duplicate"]
            job.skipped_invalid = skipped_invalid
            job.failed_records = counters["failed"]
            db.commit()

        persisted = counters["created"] + counters["updated"] + counters["duplicate"]
        failed = counters["failed"]
        if persisted == 0 and (skipped_invalid or failed):
            status, error_code = "failed", "NO_RECORDS_PERSISTED"
        elif skipped_invalid or failed:
            status, error_code = "partial", None
        else:
            status, error_code = "succeeded", None

        job.fetched = len(table.rows)
        job.pages = 1
        job.skipped_duplicate = internal_duplicate + counters["duplicate"]
        job.skipped_invalid = skipped_invalid
        job.failed_records = failed
        job.checkpoint = {
            "heartbeat_at": _iso(_utcnow()),
            "phase": "finished",
            "duplicates": {"internal": internal_duplicate, "db": counters["duplicate"]},
        }
        sync_repo.mark_job_finished(
            user_id, db, job, status=status, error_code=error_code, error_message=None,
        )

        db.add(ImportedFile(
            user_id=user_id,
            sync_job_id=job.id,
            file_name=filename or "import.csv",
            file_size=len(data),
            file_hash=hashlib.sha256(data).hexdigest(),
            file_format=table.detected_format,
            mapping_json=_json_safe({
                "fields": resolved_mapping,
                "units": resolved_units,
                "tz_offset_min": tz_offset_min,
            }),
            total_rows=len(table.rows),
            success_rows=counters["created"] + counters["updated"],
            failed_rows=skipped_invalid + failed,
            skipped_rows=internal_duplicate + counters["duplicate"],
            error_summary={
                "errors": errors[:MAX_ERROR_ITEMS],
                "warnings": warning_messages[:MAX_ERROR_ITEMS],
                "infos": info_messages[:MAX_ERROR_ITEMS],
                "duplicates": {"internal": internal_duplicate, "db": counters["duplicate"]},
            },
        ))

        self._event(
            user_id, db, job.id, "insert",
            f"导入结束：{status}（新增 {counters['created']}，更新 {counters['updated']}，"
            f"文件内重复 {internal_duplicate}，库内重复 {counters['duplicate']}，"
            f"拒绝 {skipped_invalid}，失败 {failed}）",
            level="info" if status == "succeeded" else "warning", code=error_code,
            budget=event_budget,
        )
        db.commit()

        return ExecutionResult(
            sync_job_id=job.id,
            status=status,
            total=len(table.rows),
            created=counters["created"],
            updated=counters["updated"],
            internal_duplicate=internal_duplicate,
            skipped_duplicate=counters["duplicate"],
            skipped_invalid=skipped_invalid,
            failed_records=failed,
            errors=errors,
        )

    # ------------------------------------------------------------------ 内部
    def _ensure_manual_source(self, user_id: int, db: Session) -> Any:
        for source in sync_repo.list_data_sources(user_id, db):
            if source.source_type == "manual" and source.name == MANUAL_SOURCE_NAME:
                return source
        return sync_repo.create_data_source(
            user_id, db,
            source_type="manual", name=MANUAL_SOURCE_NAME,
            status="connected", is_enabled=1,
            config_json={"purpose": "manual_import"},
        )

    @staticmethod
    def _attach_raw_payload(
        db: Session, user_id: int, source_record_id: str, raw: dict[str, Any],
    ) -> None:
        source = find_source(db, user_id, "manual", source_record_id)
        if source is not None:
            source.raw_payload = _json_safe(raw)

    def _event(
        self,
        user_id: int,
        db: Session,
        job_id: int,
        event_type: str,
        message: str,
        *,
        level: str = "info",
        code: str | None = None,
        record_ref: str | None = None,
        budget: dict[str, int] | None = None,
    ) -> None:
        """写审计事件；对「任务行提交后不可见」这一可见性抖动做一次有界重试。

        ``sync_repo.add_sync_event`` 会按 ``user_id`` 重查任务行来校验归属。在
        journal-OFF / 陈旧空闲读事务等条件下，刚提交的任务行可能对本会话仍不可见，
        于是被误判为越权并抛内置 ``PermissionError``，再被全局兜底处理器转成 500（C-5）。
        这里先结束当前事务快照再重试一次；仅当任务行确实不存在时才上报可见性故障，
        绝不把真实越权（行存在但属于他人）吞掉。
        """
        if budget is not None and budget["left"] <= 0:
            return
        if budget is not None:
            budget["left"] -= 1

        call = lambda: sync_repo.add_sync_event(  # noqa: E731 - 保持两处调用完全同参
            user_id, db, sync_job_id=job_id, event_type=event_type, message=message,
            level=level, code=code, record_ref=record_ref,
        )

        try:
            call()
            db.commit()
            return
        except PermissionError:
            # 释放当前事务（含陈旧快照）后再试一次；本身不丢弃已提交的数据。
            db.commit()

        try:
            call()
            db.commit()
            return
        except PermissionError as exc:
            # 注意：get_sync_job 按 user_id 过滤，无法区分「行不存在」与「行属于他人」，
            # 这里用主键直查做诊断，避免把真实越权误判成可见性故障。
            if db.get(SyncJob, job_id) is not None:
                raise  # 任务行存在但归属不符：真实越权，保持原语义
            db.commit()
            self._mark_job_failed(user_id, db, job_id, code="EVENT_WRITE_FAILED")
            raise JobVisibilityError(
                f"sync_job {job_id} 提交后仍不可见，审计事件（{event_type}）无法写入"
            ) from exc

    @staticmethod
    def _mark_job_failed(user_id: int, db: Session, job_id: int, *, code: str) -> None:
        """尽力把任务置为失败终态，避免残留 running 任务长期阻塞后续导入。"""
        try:
            job = sync_repo.get_sync_job(user_id, db, job_id)
            if job is None or job.status != "running":
                return
            sync_repo.mark_job_finished(
                user_id, db, job, status="failed", error_code=code, error_message=None,
            )
            db.commit()
        except Exception:  # noqa: BLE001 - 收尾为尽力而为，不得掩盖主异常
            db.rollback()


_executor: ImportExecutor | None = None


def get_import_executor() -> ImportExecutor:
    global _executor
    if _executor is None:
        _executor = ImportExecutor()
    return _executor


__all__ = ["ExecutionResult", "ImportExecutor", "JobVisibilityError", "get_import_executor", "resolve_tz_offset"]
