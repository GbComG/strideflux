"""COROS 出站 HTTP 代理：OAuth 与 MCP 共用同一配置和 opener 构造。"""

from __future__ import annotations

import urllib.error
import urllib.request
from urllib.parse import urlsplit

from app.core.config import get_settings


def coros_proxy_url() -> str | None:
    """读取**最终生效**的 COROS 代理；None 表示直连。

    解析顺序（`services/coros_network.py`）：产品内设置(manual) → 环境变量 → Windows 系统代理 → 直连。
    以前这里只读环境变量，用户必须自己 export 才能用代理——现在由产品负责。
    """
    try:
        from app.core.data_root import resolve_data_root
        from app.services.coros_network import effective

        # 环境层仍走本模块的 get_settings（便于测试注入），产品设置优先。
        return effective(resolve_data_root(),
                         env_proxy=get_settings().RUNNERDATA_COROS_PROXY).url
    except Exception:  # noqa: BLE001 - 解析失败按旧行为回退，不让同步直接崩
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
    extra: list[object] = []
    if proxy_url:
        # 手动代理配了用户名/密码时，把 Basic 认证装进 opener；
        # 凭据只在内存里构造，不进日志、不进异常消息。
        try:
            from app.core.data_root import resolve_data_root
            from app.services.coros_network import proxy_credentials

            credentials = proxy_credentials(resolve_data_root())
        except Exception:  # noqa: BLE001 - 凭据不可用时退化为无认证
            credentials = None
        if credentials is not None:
            manager = urllib.request.HTTPPasswordMgrWithPriorAuth()
            manager.add_password(None, proxy_url, credentials[0], credentials[1], is_authenticated=True)
            extra.append(urllib.request.ProxyBasicAuthHandler(manager))
    return urllib.request.build_opener(urllib.request.ProxyHandler(mapping), *extra, *handlers)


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
