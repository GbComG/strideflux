"""数据源 → 适配器装配（唯一装配点）。

为什么需要这个模块：`SyncService` 只接受一个已构建好的 `SourceAdapter`，而
"数据源配置（`data_sources.config_json`）→ 具体客户端"的绑定此前不存在，
导致 `POST /sources/{id}/sync` 无法真正接通（Phase 3 遗留缺口）。

边界：
- 只读 `data_sources.config_json`（地址、超时、时区偏移等非敏感参数）；
- **不读取、不解密、不打印任何凭证**：Garmin 的 HTTP 传输在 loopback 上不鉴权，
  COROS 的 token provider 只从按用户/数据源隔离的 DPAPI 存储取 OAuth 令牌，
  无授权时明确返回 ``AUTH_REQUIRED``，绝不发起真实请求；
- 不落库、不改数据源状态（状态由 `SyncService` 收尾）。
"""

from __future__ import annotations

from app.adapters.base import AdapterError, SourceAdapter, SourceConfig
from app.adapters.coros import CorosMCPAdapter
from app.adapters.coros_mcp_client import DEFAULT_MCP_URL
from app.adapters.coros_contract import PRODUCTION_FIELD_MAP, PRODUCTION_RECORDS_SHAPE, PRODUCTION_UNIT_POLICY
from app.adapters.garmin import GarminMCPAdapter
from app.adapters.garmin_contract import (
    CONTRACT,
    R4_MAX_ACTIVITIES,
    R4_WINDOW_PAD_DAYS,
)
from app.adapters.garmin_mcp_client import (
    DEFAULT_ENDPOINT,
    DEFAULT_TIMEOUT_S,
    make_http,
    make_t10_http,
)
from app.core.errors import ConflictError
from app.models.source import DataSource
from app.services.coros_oauth import CorosOAuthError, get_coros_oauth_service
from app.services.garmin_sidecar import MANAGED, current_sidecar

#: 可通过后台同步拉取的数据源类型（手动导入走 ImportService，不在此列）。
SYNCABLE_SOURCE_TYPES: tuple[str, ...] = ("garmin_mcp", "coros_mcp")


def source_config(data_source: DataSource) -> SourceConfig:
    """把数据源行投影成适配器配置（只带非敏感字段）。"""
    return SourceConfig(
        source_type=data_source.source_type,
        data_source_id=data_source.id,
        name=data_source.name,
        implementation=data_source.implementation,
        options=dict(data_source.config_json or {}),
        has_credentials=bool(data_source.credentials_enc),
    )


def build_adapter(data_source: DataSource) -> SourceAdapter:
    """按 `source_type` + `implementation` 构造适配器；未接线时 fail-closed。

    Garmin 在这里固定装配 R4 授权策略（窗口 padding=0、活动上限=10、严格分页、
    取回后再做窗口过滤）。这些策略是**来源侧常量**，不从 `config_json` 读取，
    因此调用方无法通过配置把上限调高或把窗口放大。
    """
    options = dict(data_source.config_json or {})
    if data_source.source_type == "garmin_mcp":
        endpoint = str(options.get("endpoint") or DEFAULT_ENDPOINT)
        token = None
        if data_source.implementation == MANAGED:
            manager = current_sidecar()
            if manager is None:
                raise ConflictError("桌面 Garmin Sidecar 未加载")
            try:
                endpoint, token = manager.binding(data_source.user_id)
            except AdapterError as exc:
                raise ConflictError(str(exc), detail={"reason": exc.code}) from exc
        timeout = int(options.get("timeout_s") or DEFAULT_TIMEOUT_S)
        auth = {"token": token} if token else {}
        return GarminMCPAdapter(
            endpoint=endpoint,
            http=make_http(endpoint, timeout=timeout, **auth),
            t10_http=make_t10_http(endpoint, timeout=timeout, **auth),
            t10_enabled=True,
            page_size=int(options.get("page_size") or 100),
            max_pages=int(options.get("max_pages") or 10),
            tz_offset_min=(int(options["tz_offset_min"]) if options.get("tz_offset_min") is not None else None),
            window_pad_days=R4_WINDOW_PAD_DAYS,
            max_activities=R4_MAX_ACTIVITIES,
            enforce_window=True,
            require_next_page=True,
            # live tools/list 时用钉住的结构指纹核对 anyOf/数值边界漂移。
            enforce_pinned_fingerprints=True,
        )
    if data_source.source_type == "coros_mcp":
        # Token provider is only consulted when an MCP operation is attempted.
        # Missing/expired OAuth state therefore fails closed without a network call.
        service = get_coros_oauth_service()

        def token_provider() -> str:
            try:
                return service.get_access_token(data_source.user_id, data_source.id, resource=DEFAULT_MCP_URL)
            except CorosOAuthError as exc:
                code = {
                    "COROS_SECURE_STORE_UNAVAILABLE": "AUTH_REQUIRED",
                    "COROS_OAUTH_NETWORK": "TRANSPORT_ERROR",
                }.get(exc.code, exc.code)
                raise AdapterError(str(exc), code=code, retryable=code == "TRANSPORT_ERROR") from None

        return CorosMCPAdapter(
            token_provider=token_provider,
            shapes={PRODUCTION_RECORDS_SHAPE.tool: PRODUCTION_RECORDS_SHAPE},
            field_map=PRODUCTION_FIELD_MAP,
            policy=PRODUCTION_UNIT_POLICY,
        )
    raise AdapterError(
        f"数据源类型 {data_source.source_type!r} 不支持后台同步（手动导入请走 /data/import）",
        code="SOURCE_NOT_SYNCABLE",
    )


def apply_adapter_timezone(adapter: SourceAdapter, timezone_name: str | None) -> bool:
    """把用户业务时区注入适配器（仅对支持该能力的适配器生效）。

    返回是否注入成功。注入失败不影响构造，但同步会因缺少时区而 fail-closed，
    这正是"不猜时区"的预期行为。
    """
    setter = getattr(adapter, "set_timezone", None)
    if not callable(setter):
        return False
    setter(timezone_name)
    return True


def adapter_contract_summary() -> dict:
    """给接口/文档用的契约摘要（不含任何凭证）。"""
    return {"tools": list(CONTRACT.tools), "evidence": list(CONTRACT.evidence)}


__all__ = [
    "SYNCABLE_SOURCE_TYPES",
    "adapter_contract_summary",
    "apply_adapter_timezone",
    "build_adapter",
    "source_config",
]
