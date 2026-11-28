"""ImportService（P2-T1）：手动导入的"解析 → 映射 → 预览"编排。

边界（docs/design/P2-T1_import_parse_preview_design.md §1.3 / §6）：
- **只读**：只查 `user_profiles`（时区）与 `sync_jobs`（任务查询），不写任何表；
- 预览**不调用 SyncService**、不生成 SyncJob、不产出 rows 之外的任何持久化副作用；
- 单位/时区不确认时不猜：单位未确认直接拒绝逐行换算，只在文件级给出 error 问题。

正式入库（去重、写 activities/activity_sources、SyncJob、imported_files）由 P2-T3
``ImportExecutor`` 实现；本类的 ``preview`` 仍保持只读。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import NotFoundError
from app.repository import sync as sync_repo
from app.repository import users as users_repo
from app.schemas.imports import ImportHealthOut, ImportIssue, ImportPreviewOut, ImportTaskOut
from app.services.import_execution import ExecutionResult, get_import_executor
from app.services.import_mapping import parse_mapping_param, resolve_mapping
from app.services.import_parser import ParsedTable, json_preview_value, parse_upload
from app.services.normalization import (
    NormalizationError,
    RawRecord,
    get_normalization_service,
    has_distance_unit,
    meters_from_distance,
)

_FALLBACK_TZ_OFFSET_MIN = 480  # 未配置档案时区时的显式默认（会以 info 问题告知用户）


class ImportService:
    """手动导入服务（本轮只有预览与任务查询）。"""

    # -- 预览 --------------------------------------------------------------
    def preview(
        self,
        user_id: int,
        db: Session,
        *,
        data: bytes,
        filename: str | None,
        format_hint: str | None,
        mapping_raw: str | None,
    ) -> ImportPreviewOut:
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

        tz_offset_min, tz_source = self._resolve_tz_offset(user_id, db, resolved.tz_offset_min)

        issues: list[ImportIssue] = []
        for note in table.notes:
            issues.append(ImportIssue(row=0, field="file", level="info", message=note))
        issues.extend(resolved.issues)
        issues.append(
            ImportIssue(
                row=0,
                field="started_at",
                level="info",
                message=(
                    f"时间按 {tz_source} 解释为 UTC{self._format_offset(tz_offset_min)}"
                    if tz_source != "fallback"
                    else f"未配置档案时区，按默认 UTC{self._format_offset(tz_offset_min)} 解释；"
                    "如不符请在「系统设置 → 身体指标」补充时区"
                ),
            )
        )

        scan_rows = table.rows[: settings.IMPORT_PREVIEW_SCAN_ROWS]
        unit = resolved.units.get("distance")
        distance_column = resolved.mapping.get("distance_m")
        needs_unit = bool(distance_column) and any(
            self._is_bare_distance(row.get(distance_column)) for row in scan_rows
        )

        if needs_unit and not unit:
            # 不猜单位：整份文件不做逐行换算，避免给出"看起来对"的错误数值
            issues.append(
                ImportIssue(
                    row=0,
                    field="distance_m",
                    level="error",
                    message=(
                        "距离单位未确认（米 / 公里 / 英里）：请在导入前选择单位；"
                        "未确认前不显示换算结果，也不会导入任何距离数值"
                    ),
                )
            )
        elif distance_column:
            if unit:
                sample = next(
                    (row.get(distance_column) for row in scan_rows if not self._is_empty(row.get(distance_column))),
                    None,
                )
                message = f"距离按「{'米' if unit == 'm' else '公里' if unit == 'km' else '英里'}」换算（用户确认）"
                if sample is not None:
                    try:
                        message += f"：示例 {sample} → {meters_from_distance(sample, unit)} 米"
                    except (NormalizationError, TypeError, ValueError):
                        message += "；示例值无法换算，见行级问题"
                issues.append(ImportIssue(row=0, field="distance_m", level="info", message=message))
            else:
                issues.append(
                    ImportIssue(
                        row=0,
                        field="distance_m",
                        level="info",
                        message="距离单位来自单元格自带后缀，无需额外确认",
                    )
                )

        if not (needs_unit and not unit):
            issues.extend(
                self._row_issues(table, scan_rows, resolved.mapping, unit, tz_offset_min)
            )

        if len(table.rows) > len(scan_rows):
            issues.append(
                ImportIssue(
                    row=0,
                    field="file",
                    level="info",
                    message=(
                        f"本次仅校验前 {len(scan_rows)} 行（文件共 {table.total_rows} 行）；"
                        "执行导入时会全量处理"
                    ),
                )
            )

        issues.append(
            ImportIssue(
                row=0,
                field="file",
                level="info",
                message="预览未执行数据库查重：执行导入时才会计算新建 / 合并 / 跳过",
            )
        )

        unmapped_columns = [name for name in resolved.unmapped_columns if name != "is_simulated"]
        if unmapped_columns:
            issues.append(
                ImportIssue(
                    row=0,
                    field="file",
                    level="info",
                    message=(
                        "以下列未映射，将作为平台独有字段保留："
                        + "、".join(unmapped_columns)
                    ),
                )
            )

        issues = self._limit_issues(issues, settings.IMPORT_ISSUE_LIMIT)

        sample_rows = table.rows[: settings.IMPORT_PREVIEW_SAMPLE_ROWS]
        return ImportPreviewOut(
            detected_format=table.detected_format,
            encoding=table.encoding,
            total_rows=table.total_rows,
            mapping=resolved.mapping,
            sample_rows=json_preview_value(sample_rows) if table.detected_format == "json" else sample_rows,
            issues=issues,
        )

    # -- 执行导入（P2-T3）----------------------------------------------------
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
        """执行导入：校验 → 标准化 → 幂等入库 → 任务/事件/文件记录。

        编排主体在 ``ImportExecutor``；本方法只做服务定位与参数透传。
        """
        return get_import_executor().execute(
            user_id,
            db,
            data=data,
            filename=filename,
            format_hint=format_hint,
            mapping_raw=mapping_raw,
            dry_run=dry_run,
        )

    # -- 任务查询（只读）-----------------------------------------------------
    def get_task(self, user_id: int, db: Session, task_id: str) -> ImportTaskOut:
        if not task_id.isdigit():
            raise NotFoundError("导入任务不存在", detail={"task_id": task_id})
        job = sync_repo.get_sync_job(user_id, db, int(task_id))
        if job is None:
            raise NotFoundError(f"导入任务 {task_id} 不存在或不属于当前用户")
        checkpoint = job.checkpoint or {}
        health = checkpoint.get("health")
        return ImportTaskOut(
            task_id=str(job.id),
            sync_job_id=job.id,
            trigger_type=job.trigger_type,
            scope=checkpoint.get("scope") or "activities",
            health=ImportHealthOut(**health) if isinstance(health, dict) else None,
            status=job.status,
            fetched=job.fetched,
            created=job.created_count,
            updated=job.updated_count,
            merged=job.merged_count,
            skipped_duplicate=job.skipped_duplicate,
            skipped_invalid=job.skipped_invalid,
            failed_records=job.failed_records,
            pages=job.pages,
            duration_ms=job.duration_ms,
            started_at=job.started_at,
            finished_at=job.finished_at,
            error_code=job.error_code,
            error_message=job.error_message,
        )

    # -- 内部 ---------------------------------------------------------------
    def _row_issues(
        self,
        table: ParsedTable,
        scan_rows: list[dict[str, Any]],
        mapping: dict[str, str],
        distance_unit: str | None,
        tz_offset_min: int,
    ) -> list[ImportIssue]:
        """逐行标准化检查；`tz_offset_min` 为本次导入解析出的回退偏移。

        必须与执行链路传入同一个值，避免 preview/execute 的时区口径分叉。
        """
        service = get_normalization_service()
        unit_hints = {"distance_m": distance_unit} if distance_unit else {}
        issues: list[ImportIssue] = []
        type_column = mapping.get("activity_type")

        for row_number, row in zip(table.row_numbers, scan_rows):
            raw = RawRecord(source_type="manual", source_record_id=str(row_number), payload=row)
            try:
                normalized = service.normalize(
                    raw,
                    field_mapping=mapping,
                    unit_hints=unit_hints,
                    allow_unit_defaults=False,
                    strict_units=True,
                    tz_offset_min=tz_offset_min,
                    synthetic=table.synthetic,
                )
            except NormalizationError as exc:
                issues.append(
                    ImportIssue(
                        row=row_number,
                        field=exc.field_name or "row",
                        level="error",
                        message=str(exc),
                    )
                )
                continue
            except (TypeError, ValueError) as exc:  # 防御：换算函数抛出非预期异常
                issues.append(
                    ImportIssue(row=row_number, field="row", level="error", message=f"该行换算失败：{exc}")
                )
                continue

            if normalized.is_simulated:
                issues.append(ImportIssue(
                    row=row_number, field="is_simulated", level="info",
                    message="将按模拟活动入库，默认统计和 Agent 查询会排除该记录",
                ))

            for field_name, warning in normalized.hr_warnings:
                issues.append(
                    ImportIssue(
                        row=row_number,
                        field=field_name,
                        level="warning",
                        message=warning,
                    )
                )

            for warning in normalized.warnings:
                issues.append(ImportIssue(row=row_number, field="row", level="warning", message=warning))

            if type_column:
                raw_type = row.get(type_column)
                if raw_type not in (None, "") and normalized.activity_type == "other":
                    issues.append(
                        ImportIssue(
                            row=row_number,
                            field="activity_type",
                            level="info",
                            message=(
                                f"类型「{raw_type}」未在现有枚举中，预览按 other 显示；"
                                "入库时原始值会保留在来源记录（P2-T3）"
                            ),
                        )
                    )
        return issues

    def _limit_issues(self, issues: list[ImportIssue], limit: int) -> list[ImportIssue]:
        if len(issues) <= limit:
            return issues
        return issues[: limit - 1] + [
            ImportIssue(
                row=0,
                field="file",
                level="info",
                message=f"问题过多，仅显示前 {limit - 1} 条（共 {len(issues)} 条）；其余问题在执行导入时一并统计",
            )
        ]

    def _resolve_tz_offset(
        self, user_id: int, db: Session, explicit_offset: int | None
    ) -> tuple[int, str]:
        """时区解析：显式 tz_offset_min > 档案 timezone > 默认（并告知用户）。"""
        if explicit_offset is not None:
            return explicit_offset, "导入参数"
        profile = users_repo.get_profile(user_id, db)
        timezone_name = getattr(profile, "timezone", None) if profile is not None else None
        if timezone_name:
            try:
                offset = datetime.now(ZoneInfo(timezone_name)).utcoffset()
                if offset is not None:
                    return int(offset.total_seconds() // 60), f"档案时区 {timezone_name}"
            except (KeyError, ValueError, OSError):
                pass
        return _FALLBACK_TZ_OFFSET_MIN, "fallback"

    @staticmethod
    def _is_empty(value: Any) -> bool:
        return value is None or (isinstance(value, str) and not value.strip())

    @staticmethod
    def _is_bare_distance(value: Any) -> bool:
        if ImportService._is_empty(value):
            return False
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return True
        return not has_distance_unit(str(value))

    @staticmethod
    def _format_offset(offset_min: int) -> str:
        sign = "+" if offset_min >= 0 else "-"
        total = abs(offset_min)
        hours, minutes = divmod(total, 60)
        return f"{sign}{hours:02d}:{minutes:02d}"


_service: ImportService | None = None


def get_import_service() -> ImportService:
    global _service
    if _service is None:
        _service = ImportService()
    return _service


__all__ = ["ImportService", "get_import_service"]
