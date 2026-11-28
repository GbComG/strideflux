"""COROS 出站 HTTP 代理：OAuth 与 MCP 共用同一配置和 opener 构造。"""

from __future__ import annotations

import urllib.error
import urllib.request
from urllib.parse import urlsplit

from app.core.config import get_settings


def coros_proxy_url() -> str | None:
    """读取统一代理配置；空值表示直连。"""
    return get_settings().RUNNERDATA_COROS_PROXY


def proxy_for_url(proxy_url: str | None, url: str, endpoint: str) -> str | None:
    """仅把配置代理用于目标 endpoint；Garmin 等其他 HTTP 链路保持直连。"""
    if not proxy_url:
        return None
    target = urlsplit(url)
    canonical = urlsplit(endpoint)
    if (target.scheme, target.netloc) != (canonical.scheme, canonical.netloc):
        return None
    return proxy_url


def build_proxy_opener(proxy_url: str | None, *handlers: object) -> urllib.request.OpenerDirector:
    """显式构造 opener。

    没有配置时代理映射为空，等价于禁用环境代理，保持原有直连行为。
    """
    mapping = {} if not proxy_url else {"http": proxy_url, "https": proxy_url}
    return urllib.request.build_opener(urllib.request.ProxyHandler(mapping), *handlers)


def proxy_display(proxy_url: str) -> str:
    """用于错误摘要，去掉可能存在的代理用户名/密码。"""
    parsed = urlsplit(proxy_url)
    netloc = parsed.netloc.rsplit("@", 1)[-1]
    return f"{parsed.scheme}://{netloc}"


def network_error_name(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, BaseException):
        return type(exc.reason).__name__
    return type(exc).__name__


__all__ = [
    "build_proxy_opener",
    "coros_proxy_url",
    "network_error_name",
    "proxy_display",
    "proxy_for_url",
]
