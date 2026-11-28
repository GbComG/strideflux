"""手动导入适配器（manual）：无网络、无认证，必须离线可用。

Phase 1 只提供分页取数骨架与能力声明；文件解析、映射预览与导入执行由
ImportService 在 Phase 2 实现，并复用统一标准化/去重/入库/任务日志管线。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.adapters.base import (
    CapabilitySet,
    ConnectionResult,
    PageCursor,
    PageResult,
    SourceConfig,
    ToolInfo,
)
from app.services.normalization import NormalizedRecord, RawRecord, get_normalization_service


class ManualAdapter:
    source_type = "manual"

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        """rows 由 ImportService 解析文件后注入；为空时表示尚无数据。"""
        self._rows: list[dict[str, Any]] = list(rows or [])

    def load_rows(self, rows: list[dict[str, Any]]) -> None:
        self._rows = list(rows)

    def test_connection(self, cfg: SourceConfig) -> ConnectionResult:
        return ConnectionResult(
            reachable=True,
            authenticated=True,
            message="手动导入无需外部连接",
            details={"rows_loaded": len(self._rows)},
        )

    def list_capabilities(self, cfg: SourceConfig) -> CapabilitySet:
        return CapabilitySet(
            tools=[ToolInfo(name="csv_rows", description="CSV 行集合", verified=True),
                   ToolInfo(name="json_rows", description="JSON 记录数组", verified=True)],
            supports_incremental=True,
            supports_pagination=True,
            page_size_max=500,
            supported_sport_types=[],
            notes=["按内容指纹去重，等价增量效果", "离线可用，不依赖任何 MCP"],
        )

    def fetch_page(
        self,
        cfg: SourceConfig,
        cursor: PageCursor | None,
        since: datetime | None,
        until: datetime | None,
    ) -> PageResult:
        cursor = cursor or PageCursor()
        page_size = 500
        start = cursor.offset
        chunk = self._rows[start : start + page_size]
        has_more = start + page_size < len(self._rows)
        next_cursor = PageCursor(token=None, page=cursor.page + 1, offset=start + page_size) if has_more else None
        return PageResult(
            records=chunk,
            next_cursor=next_cursor,
            has_more=has_more,
            server_meta={"total_rows": len(self._rows), "page_size": page_size},
        )

    def normalize(self, raw: dict[str, Any]) -> NormalizedRecord:
        record_id = str(raw.get("source_record_id") or raw.get("id") or "")
        return get_normalization_service().normalize(
            RawRecord(source_type=self.source_type, source_record_id=record_id, payload=raw)
        )
