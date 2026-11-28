"""Mock 适配器：仅用于自动化测试与异常注入，数据必须标记 is_simulated。

禁止作为真实接入验收证据（docs/03 §1）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from app.adapters.base import (
    AdapterError,
    CapabilitySet,
    ConnectionResult,
    PageCursor,
    PageResult,
    SourceConfig,
    ToolInfo,
)


class MockAdapter:
    source_type = "mock"

    def __init__(
        self,
        records: list[dict[str, Any]] | None = None,
        *,
        fail_on_page: int | None = None,
        unreachable: bool = False,
    ) -> None:
        self._records = records if records is not None else _default_records()
        self._fail_on_page = fail_on_page
        self._unreachable = unreachable
        self._page = 0

    def test_connection(self, cfg: SourceConfig) -> ConnectionResult:
        if self._unreachable:
            return ConnectionResult(reachable=False, authenticated=False, message="模拟不可达（异常注入）")
        return ConnectionResult(reachable=True, authenticated=True, message="模拟连接正常（测试用，非真实接入）")

    def list_capabilities(self, cfg: SourceConfig) -> CapabilitySet:
        return CapabilitySet(
            tools=[ToolInfo(name="mock_activities", description="模拟训练记录", verified=False)],
            supports_incremental=True,
            supports_pagination=True,
            page_size_max=100,
            notes=["仅用于测试/异常注入；数据 is_simulated=true"],
        )

    def fetch_page(
        self,
        cfg: SourceConfig,
        cursor: PageCursor | None,
        since: datetime | None,
        until: datetime | None,
    ) -> PageResult:
        cursor = cursor or PageCursor()
        if self._unreachable:
            raise AdapterError("模拟网络不可达", code="MOCK_UNREACHABLE", retryable=True)
        if self._fail_on_page is not None and cursor.page == self._fail_on_page:
            raise AdapterError(f"模拟第 {cursor.page} 页失败", code="MOCK_PAGE_FAILED", retryable=True)
        page_size = 2
        start = cursor.offset
        chunk = self._records[start : start + page_size]
        has_more = start + page_size < len(self._records)
        next_cursor = PageCursor(page=cursor.page + 1, offset=start + page_size) if has_more else None
        return PageResult(
            records=chunk,
            next_cursor=next_cursor,
            has_more=has_more,
            server_meta={"simulated": True, "page": cursor.page},
        )

    def normalize(self, raw: dict[str, Any]):
        """Mock 与 manual 共用映射表；is_simulated 由调用方按来源标记。"""
        from app.services.normalization import RawRecord, get_normalization_service

        record_id = str(raw.get("source_record_id") or raw.get("id") or "")
        return get_normalization_service().normalize(
            RawRecord(source_type=self.source_type, source_record_id=record_id, payload=raw)
        )


def _default_records() -> list[dict[str, Any]]:
    base = datetime(2026, 1, 1, 7, 0, tzinfo=UTC)
    return [
        {
            "source_record_id": f"mock-{i:03d}",
            "started_at": (base + timedelta(days=i)).isoformat(),
            "activity_type": "running",
            "duration_s": 1800 + i * 60,
            "distance_m": 5000 + i * 500,
            "avg_hr": 145 + i,
            "max_hr": 165 + i,
            "title": f"[SIMULATED] Mock Run {i}",
            "is_simulated": True,
        }
        for i in range(5)
    ]


__all__ = ["MockAdapter", "_default_records"]
