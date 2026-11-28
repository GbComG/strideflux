"""适配器统一契约（docs/03_DATA_INGESTION_AND_MCP.md §2）。

约束：
- 所有来源（manual / coros_mcp / garmin_mcp / mock）实现同一契约；
- 平台专有字段名与认证流程只能出现在适配器内部；
- 适配器只负责取数 + 字段搬运，标准化由 NormalizationService 完成。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, runtime_checkable


class AdapterError(RuntimeError):
    """适配器错误：网络/认证/协议问题统一抛本类，由 SyncService 转成 sync_events。"""

    def __init__(self, message: str, *, code: str = "ADAPTER_ERROR", retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class NotImplementedAdapterError(AdapterError):
    def __init__(self, message: str) -> None:
        super().__init__(message, code="NOT_IMPLEMENTED", retryable=False)


@dataclass(slots=True)
class SourceConfig:
    """数据源配置（非敏感部分；凭证单独加密存储，绝不放进这里）。"""

    source_type: str
    data_source_id: int | None = None
    name: str | None = None
    implementation: str | None = None
    options: dict[str, Any] = field(default_factory=dict)
    has_credentials: bool = False


@dataclass(slots=True)
class ToolInfo:
    name: str
    description: str = ""
    verified: bool = False  # ⚠待验证：未在真实环境核实过的工具名一律 False


@dataclass(slots=True)
class CapabilitySet:
    tools: list[ToolInfo] = field(default_factory=list)
    supports_incremental: bool = False
    supports_pagination: bool = True
    page_size_max: int = 500
    supported_sport_types: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ConnectionResult:
    reachable: bool
    authenticated: bool
    message: str
    latency_ms: int | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class PageCursor:
    """游标：opaque token + 页码，支持 MCP 分页与文件分批两种形态。"""

    token: str | None = None
    page: int = 0
    offset: int = 0

    def next(self, *, token: str | None = None) -> "PageCursor":
        return PageCursor(token=token, page=self.page + 1, offset=self.offset)


@dataclass(slots=True)
class PageResult:
    records: list[dict[str, Any]] = field(default_factory=list)
    next_cursor: PageCursor | None = None
    has_more: bool = False
    server_meta: dict[str, Any] = field(default_factory=dict)
    # Sources that query whole days can opt in to filtering normalized UTC timestamps.
    enforce_requested_window: bool = False


@runtime_checkable
class SourceAdapter(Protocol):
    source_type: str

    def test_connection(self, cfg: SourceConfig) -> ConnectionResult: ...

    def list_capabilities(self, cfg: SourceConfig) -> CapabilitySet: ...

    def fetch_page(
        self,
        cfg: SourceConfig,
        cursor: PageCursor | None,
        since: datetime | None,
        until: datetime | None,
    ) -> PageResult: ...

    def normalize(self, raw: dict[str, Any]): ...
