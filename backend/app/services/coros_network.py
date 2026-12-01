"""COROS 出站网络配置：把"改环境变量"变成产品内设置。

三档模式（任务书 §三）：

- ``auto``：RunnerData 专用设置 → 进程环境 → **Windows 系统代理**（WinINET）→ 直连；
- ``direct``：忽略一切代理，直接连（等价于旧语义 ``RUNNERDATA_COROS_PROXY=""``）；
- ``manual``：用户显式填写的代理（可带认证，密码经 DPAPI 加密后落盘，不写明文）。

**优先级固定**：manual > env > system > direct，并且总是把"最终生效地址 + 来源"
一起返回，界面不允许只显示"自动"。

配置存 ``<data-root>/coros_network.json``；密码走 ``core.credential_key`` 的
``protect_bytes_for_purpose``（与模型密钥同一套本机保护），不落明文、不进日志。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.core.logging import get_logger

logger = get_logger("runnerdata.coros_network")

MODES = ("auto", "direct", "manual")
_PASSWORD_PURPOSE = "coros-proxy-password"
_HOST_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class NetworkConfigError(ValueError):
    """配置不合法（由调用方转成 422）。"""


@dataclass(frozen=True, slots=True)
class EffectiveProxy:
    """当前真正会用的代理。`url=None` 表示直连。"""

    url: str | None
    source: str          # manual | env | system | direct
    mode: str
    display: str

    def as_dict(self) -> dict[str, Any]:
        return {"url": self.url, "source": self.source, "mode": self.mode,
                "display": self.display, "direct": self.url is None}


def config_path(data_root: Path) -> Path:
    return Path(data_root) / "coros_network.json"


def _display(url: str) -> str:
    parsed = urlsplit(url)
    netloc = parsed.netloc.rsplit("@", 1)[-1]
    return f"{parsed.scheme}://{netloc}"


def validate_proxy_url(raw: str) -> str:
    """校验并规范化代理地址（不含认证信息的部分）。"""
    text = (raw or "").strip()
    if not text:
        raise NetworkConfigError("代理地址不能为空；直连请选择「直接连接」模式")
    parsed = urlsplit(text if "://" in text else f"http://{text}")
    if parsed.scheme not in {"http", "https"}:
        raise NetworkConfigError("代理只支持 http:// 或 https://")
    if not parsed.hostname or not _HOST_RE.match(parsed.hostname):
        raise NetworkConfigError("代理主机名不合法")
    try:
        port = parsed.port
    except ValueError as exc:
        raise NetworkConfigError("代理端口非法") from exc
    if port is None or not (0 < port < 65536):
        raise NetworkConfigError("代理端口缺失或超出范围")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise NetworkConfigError("代理地址不能包含路径、查询参数或片段")
    return f"{parsed.scheme}://{parsed.hostname}:{port}"


def read_config(data_root: Path) -> dict[str, Any]:
    path = config_path(data_root)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"mode": "auto"}
    if not isinstance(payload, dict):
        return {"mode": "auto"}
    mode = payload.get("mode")
    payload["mode"] = mode if mode in MODES else "auto"
    return payload


def windows_system_proxy() -> str | None:
    """读 WinINET 用户级代理（只读）。读不到或未启用返回 None。"""
    if os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:  # pragma: no cover - 非 Windows
        return None
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            enabled = winreg.QueryValueEx(key, "ProxyEnable")[0]
            if not enabled:
                return None
            server = str(winreg.QueryValueEx(key, "ProxyServer")[0])
    except OSError:
        return None
    # 形如 "127.0.0.1:7897" 或 "http=..;https=.."
    if "=" in server:
        parts = dict(item.split("=", 1) for item in server.split(";") if "=" in item)
        server = parts.get("https") or parts.get("http") or ""
    server = server.strip()
    if not server:
        return None
    try:
        return validate_proxy_url(server)
    except NetworkConfigError:
        return None


def _env_proxy() -> str | None:
    from app.core.config import get_settings

    try:
        return get_settings().RUNNERDATA_COROS_PROXY
    except Exception:  # noqa: BLE001 - 配置异常时按直连处理，不让整个同步崩掉
        return None


def effective(data_root: Path, *, env_proxy: str | None = None) -> EffectiveProxy:
    """解析当前真正生效的代理（含来源）。"""
    config = read_config(data_root)
    mode = config["mode"]
    if mode == "direct":
        return EffectiveProxy(None, "direct", mode, "直连（忽略系统代理）")
    if mode == "manual":
        raw = config.get("proxy")
        if isinstance(raw, str) and raw:
            try:
                url = validate_proxy_url(raw)
            except NetworkConfigError:
                url = None
            if url:
                return EffectiveProxy(url, "manual", mode, _display(url))
        # 手动配置坏了：降级到自动探测，而不是静默直连
        logger.warning("coros_network_manual_invalid")
    env_url = env_proxy if env_proxy is not None else _env_proxy()
    if env_url:
        return EffectiveProxy(env_url, "env", "auto", _display(env_url))
    system = windows_system_proxy()
    if system:
        return EffectiveProxy(system, "system", "auto", _display(system))
    return EffectiveProxy(None, "direct", "auto", "直连（未检测到可用代理）")


def save_config(data_root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """保存网络设置；密码用 DPAPI 加密，返回**不含**明文的对象。"""
    mode = payload.get("mode")
    if mode not in MODES:
        raise NetworkConfigError(f"未知模式：{mode}（可选 {'/'.join(MODES)}）")
    record: dict[str, Any] = {"mode": mode}
    if mode == "manual":
        record["proxy"] = validate_proxy_url(str(payload.get("proxy") or ""))
        username = (payload.get("username") or "").strip()
        password = payload.get("password") or ""
        if username:
            record["username"] = username
        if password:
            from app.core.credential_key import protect_bytes_for_purpose

            record["password_enc"] = protect_bytes_for_purpose(
                password.encode("utf-8"), _PASSWORD_PURPOSE).hex()
    path = config_path(data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("coros_network_saved", extra={"mode": mode})
    return describe(data_root)


def proxy_credentials(data_root: Path) -> tuple[str, str] | None:
    """手动代理的 Basic 认证凭据（解密后只在内存里用，绝不进日志/响应）。"""
    config = read_config(data_root)
    if config.get("mode") != "manual":
        return None
    username = config.get("username")
    enc = config.get("password_enc")
    if not isinstance(username, str) or not username or not isinstance(enc, str) or not enc:
        return None
    try:
        from app.core.credential_key import unprotect_bytes_for_purpose

        password = unprotect_bytes_for_purpose(bytes.fromhex(enc), _PASSWORD_PURPOSE)
    except Exception:  # noqa: BLE001 - 解密失败按"无认证"处理，不阻断同步
        logger.warning("coros_proxy_password_undecryptable")
        return None
    return username, password.decode("utf-8", errors="replace")


def describe(data_root: Path) -> dict[str, Any]:
    """给界面的只读视图：模式、生效地址与来源、是否配了认证（不回传密码）。"""
    config = read_config(data_root)
    eff = effective(data_root)
    return {
        "mode": config["mode"],
        "effective": eff.as_dict(),
        "manual": {
            "proxy": config.get("proxy"),
            "username": config.get("username"),
            "has_password": bool(config.get("password_enc")),
        },
        "system_proxy": windows_system_proxy(),
        "env_proxy": _env_proxy(),
        "modes": list(MODES),
    }


__all__ = [
    "MODES",
    "EffectiveProxy",
    "NetworkConfigError",
    "config_path",
    "describe",
    "effective",
    "proxy_credentials",
    "read_config",
    "save_config",
    "validate_proxy_url",
    "windows_system_proxy",
]
