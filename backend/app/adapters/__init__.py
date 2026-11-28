"""适配器注册表：按 source_type 取实现，新增平台只需新增适配器。"""

from __future__ import annotations

from app.adapters.base import SourceAdapter
from app.adapters.coros import CorosMCPAdapter
from app.adapters.garmin import GarminMCPAdapter
from app.adapters.manual import ManualAdapter
from app.adapters.mock import MockAdapter

_REGISTRY: dict[str, type] = {
    "manual": ManualAdapter,
    "coros_mcp": CorosMCPAdapter,
    "garmin_mcp": GarminMCPAdapter,
    "mock": MockAdapter,
}


def register_adapter(source_type: str, adapter_cls: type) -> None:
    if not hasattr(adapter_cls, "source_type"):
        raise TypeError("适配器类必须声明 source_type")
    _REGISTRY[source_type] = adapter_cls


def get_adapter(source_type: str, **kwargs) -> SourceAdapter:
    try:
        cls = _REGISTRY[source_type]
    except KeyError as exc:
        raise KeyError(f"未注册的适配器类型: {source_type}") from exc
    return cls(**kwargs) if kwargs else cls()


def adapter_types() -> list[str]:
    return sorted(_REGISTRY)


__all__ = ["register_adapter", "get_adapter", "adapter_types"]
