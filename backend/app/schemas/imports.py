"""导入解析与预览的响应模型（P2-T1）。

字段以 `docs/contracts/openapi.yaml` 的 `ImportPreview` 为唯一事实源：
- 不新增契约未声明的字段；
- `issues` 的 `field` 恒为字符串（文件级问题用 `file`，行级问题用 canonical 字段名）；
- `sample_rows` 为前 N 行**原始值**（原列名），归一化结果在 `mapping` 与 `issues` 中体现。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

IssueLevel = Literal["error", "warning", "info"]


class ImportIssue(BaseModel):
    """一条预览问题（row=0 表示文件级）。"""

    row: int = Field(ge=0, description="数据行序号，1 起（不含表头）；0 表示文件级")
    field: str = Field(description="canonical 字段名，或 file/row")
    level: IssueLevel
    message: str


class ImportPreviewOut(BaseModel):
    """`POST /data/import/preview` 的响应（对应契约 ImportPreview）。"""

    detected_format: str
    encoding: str
    total_rows: int
    mapping: dict[str, str]
    sample_rows: list[dict[str, Any]]
    issues: list[ImportIssue]


class ImportErrorItem(BaseModel):
    """执行导入时一条行级失败记录（对齐契约 ImportResult.errors[]）。"""

    row: int = Field(ge=0, description="数据行序号，1 起（不含表头）")
    message: str


class ImportResultOut(BaseModel):
    """`POST /data/import` 的 202 响应（对齐契约 `ImportResult`）。

    字段口径见 `docs/development/P2_T3_IMPORT_EXECUTION_DESIGN.md` §10；
    不追加契约外字段。
    """

    sync_job_id: int
    status: str
    total: int
    created: int
    merged: int
    skipped: int
    failed: int
    errors: list[ImportErrorItem] = Field(default_factory=list)


class ImportHealthOut(BaseModel):
    """健康同步范围投影（读 `sync_jobs.checkpoint["health"]`，对应当前契约的 `health` 对象）。"""

    start_date: date | None = None
    end_date: date | None = None
    created: int = 0
    updated: int = 0
    duplicate: int = 0
    rejected: int = 0
    issues: dict[str, str] = Field(default_factory=dict)


class ImportTaskOut(BaseModel):
    """`GET /data/import/{task}` 的响应：sync_job 的只读投影（T3 起填充 manual_import 任务）。"""

    task_id: str
    sync_job_id: int
    trigger_type: str
    scope: str = "activities"
    health: ImportHealthOut | None = None
    status: str
    fetched: int = 0
    created: int = 0
    updated: int = 0
    merged: int = 0
    skipped_duplicate: int = 0
    skipped_invalid: int = 0
    failed_records: int = 0
    pages: int = 0
    duration_ms: int | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error_code: str | None = None
    error_message: str | None = None


__all__ = ["ImportHealthOut", "ImportIssue", "ImportPreviewOut", "ImportTaskOut", "IssueLevel"]
