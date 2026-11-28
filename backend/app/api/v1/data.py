"""数据管理端点（P2-T1 起：导入预览 / 导入执行 / 导入任务 / 导出 / 质量报告）。

契约：`docs/contracts/openapi.yaml`
- `POST /data/import/preview`：multipart（file / format / mapping）
- `POST /data/import`：执行入库（去重幂等，202）
- `GET /data/import/{task}`：任务状态只读投影
- `GET /data/export`：CSV / JSON 文件流
- `GET /data/quality`：只读质量计数
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, File, Form, Query, Response, UploadFile, status

from app.api.v1.deps import CurrentUser, DbSession
from app.core.config import get_settings
from app.core.errors import PayloadTooLargeError, ValidationAppError
from app.schemas.imports import ImportPreviewOut, ImportResultOut, ImportTaskOut
from app.schemas.quality import QualityReportOut
from app.services.export_service import export_activities
from app.services.import_service import get_import_service
from app.services.quality_service import quality_report

router = APIRouter(tags=["data"])

_READ_CHUNK = 1024 * 1024


@router.post("/data/import/preview", response_model=ImportPreviewOut, summary="导入前预览（解析 + 映射 + 问题行）")
async def import_preview(
    user: CurrentUser,
    db: DbSession,
    file: UploadFile = File(...),
    format: str | None = Form(default=None),  # noqa: A002 - 与契约字段名一致
    mapping: str | None = Form(default=None),
) -> ImportPreviewOut:
    """只读预览：解析文件、自动/手动映射、逐行换算并汇总问题；不写任何表。

    分块读取并即时判超限，避免超大文件把内存打满（上限 `IMPORT_MAX_FILE_MB`）。
    """
    limit_bytes = get_settings().IMPORT_MAX_FILE_MB * 1024 * 1024
    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            chunk = await file.read(_READ_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > limit_bytes:
                raise PayloadTooLargeError(
                    f"文件超过上限 {get_settings().IMPORT_MAX_FILE_MB} MB",
                    detail={"size_bytes": total, "max_bytes": limit_bytes},
                )
            chunks.append(chunk)
    finally:
        await file.close()

    return get_import_service().preview(
        user.user_id,
        db,
        data=b"".join(chunks),
        filename=file.filename,
        format_hint=format,
        mapping_raw=mapping,
    )


@router.post(
    "/data/import",
    response_model=ImportResultOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="执行导入（生成 manual_import 类型 SyncJob）",
)
async def import_execute(
    user: CurrentUser,
    db: DbSession,
    file: UploadFile = File(...),
    format: str | None = Form(default=None),  # noqa: A002 - 与契约字段名一致
    mapping: str | None = Form(default=None),
    dry_run: bool = Form(default=False),
) -> ImportResultOut:
    """执行导入：解析 → 映射 → 规则校验 → 标准化 → 幂等入库。

    `dry_run=true` 只在内存中跑完整管线并返回统计，不产生任何持久写入。
    """
    limit_bytes = get_settings().IMPORT_MAX_FILE_MB * 1024 * 1024
    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            chunk = await file.read(_READ_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > limit_bytes:
                raise PayloadTooLargeError(
                    f"文件超过上限 {get_settings().IMPORT_MAX_FILE_MB} MB",
                    detail={"size_bytes": total, "max_bytes": limit_bytes},
                )
            chunks.append(chunk)
    finally:
        await file.close()

    result = get_import_service().execute(
        user.user_id,
        db,
        data=b"".join(chunks),
        filename=file.filename,
        format_hint=format,
        mapping_raw=mapping,
        dry_run=dry_run,
    )
    return ImportResultOut(**result.to_result())


@router.get("/data/import/{task}", response_model=ImportTaskOut, summary="导入任务状态")
def import_status(user: CurrentUser, db: DbSession, task: str) -> ImportTaskOut:
    return get_import_service().get_task(user.user_id, db, task)


@router.get("/data/export", summary="导出 CSV/JSON")
def export(
    user: CurrentUser,
    db: DbSession,
    format: str = Query(default="csv"),  # noqa: A002 - 与契约字段名一致
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    include_simulated: bool = Query(default=False),
) -> Response:
    """导出当前用户的训练记录（只读、按用户隔离）。

    CSV 表头与导入别名表一致（距离列带 `(m)` 单位），可原样导回本系统；
    JSON 为逐条完整字段，便于备份。
    """
    if format not in ("csv", "json"):
        raise ValidationAppError(f"不支持的导出格式：{format}（可用 csv / json）")
    content, media_type, filename = export_activities(
        user.user_id,
        db,
        format=format,  # type: ignore[arg-type]
        start=start,
        end=end,
        include_simulated=include_simulated,
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/data/quality", response_model=QualityReportOut, summary="数据质量报告")
def quality(
    user: CurrentUser,
    db: DbSession,
    include_simulated: bool = Query(default=False),
) -> QualityReportOut:
    """只读质量计数：缺心率 / 脏心率 / 零距离 / 类型分布；不修改任何数据。"""
    return quality_report(user.user_id, db, include_simulated=include_simulated)
