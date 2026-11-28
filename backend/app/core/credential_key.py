"""本机根密钥初始化与保护（Q-A06 / D-50）。

设计边界：
- **不改变既有凭据架构**：字段级仍由 ``app.core.crypto`` 的 AES-GCM 加密
  （``user_settings.llm_api_key_enc``），本模块只负责「AES-GCM 根密钥从哪来、
  落盘时由谁保护」这一段。
- 优先级：显式环境变量 ``APP_ENCRYPTION_KEY``（开发/测试/运维）> 本机 DPAPI 保险箱。
- Windows 正式环境：根密钥以 DPAPI（CurrentUser 作用域）加密后落在
  ``<data_root>/secure/rootkey.dpapi``，只有同一 Windows 账户可解密；
  普通配置文件、日志、响应里都不出现明文根密钥。
- 非 Windows 且没有环境变量时明确失败，不静默降级成明文落盘。

调用时机：桌面启动器在 ``create_app`` 之前调用 ``ensure_root_key``，
把结果写进进程环境变量，后续 ``get_settings().APP_ENCRYPTION_KEY`` 即可读到。
"""

from __future__ import annotations

import base64
import ctypes
import os
import secrets
import sys
from dataclasses import dataclass
from pathlib import Path

from app.core.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.core.logging import get_logger

logger = get_logger("runnerdata.credential_key")

ENV_NAME = "APP_ENCRYPTION_KEY"
SECURE_DIR = "secure"
KEY_FILE = "rootkey.dpapi"
_MAGIC = b"RDK1"
_CREDENTIAL_MAGIC = b"RDC1"
_KEY_BYTES = 32
# 与产品绑定的附加熵：别的程序拿到该 blob 也不能直接复用。
_ENTROPY = b"runnerdata/credential-root-key/v1"

_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_ulong), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> _DataBlob:
    buffer = ctypes.create_string_buffer(data, len(data))
    return _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))


def _drop(blob: _DataBlob) -> None:
    if blob.pbData:
        ctypes.windll.kernel32.LocalFree(blob.pbData)


def dpapi_available() -> bool:
    return sys.platform == "win32" and hasattr(ctypes, "windll")


def _entropy_for_purpose(purpose: str) -> bytes:
    if not purpose or len(purpose) > 200:
        raise ValueError("credential purpose must be 1..200 characters")
    return _ENTROPY + b"|purpose|" + purpose.encode("utf-8")


def _dpapi_protect(plaintext: bytes, entropy: bytes = _ENTROPY) -> bytes:
    crypt32 = ctypes.windll.crypt32
    source, entropy_blob, result = _blob(plaintext), _blob(entropy), _DataBlob()
    ok = crypt32.CryptProtectData(
        ctypes.byref(source), None, ctypes.byref(entropy_blob), None, None,
        _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(result),
    )
    if not ok:
        raise AppError("本机凭据保护不可用（DPAPI 加密失败）", code=ErrorCode.UNAUTHORIZED, status_code=500)
    try:
        return ctypes.string_at(result.pbData, result.cbData)
    finally:
        _drop(result)


def _dpapi_unprotect(blob: bytes, entropy: bytes = _ENTROPY) -> bytes:
    crypt32 = ctypes.windll.crypt32
    source, entropy_blob, result = _blob(blob), _blob(entropy), _DataBlob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(source), None, ctypes.byref(entropy_blob), None, None,
        _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(result),
    )
    if not ok:
        raise AppError(
            "本机保存的凭据无法解密：换了 Windows 账户、权限域不匹配或证书文件被移动，请重新授权",
            code=ErrorCode.UNAUTHORIZED,
            status_code=500,
        )
    try:
        return ctypes.string_at(result.pbData, result.cbData)
    finally:
        _drop(result)


def protect_bytes_for_purpose(plaintext: bytes, purpose: str) -> bytes:
    """用独立用途域的 CurrentUser DPAPI 保护一段凭据字节。"""
    if not dpapi_available():
        raise AppError("当前系统没有可用的本机凭据保护（DPAPI）", code=ErrorCode.UNAUTHORIZED, status_code=500)
    return _CREDENTIAL_MAGIC + _dpapi_protect(plaintext, _entropy_for_purpose(purpose))


def unprotect_bytes_for_purpose(blob: bytes, purpose: str) -> bytes:
    if not blob or not blob.startswith(_CREDENTIAL_MAGIC):
        raise AppError("凭据密文格式不支持", code=ErrorCode.UNAUTHORIZED, status_code=500)
    if not dpapi_available():
        raise AppError("当前系统没有可用的本机凭据保护（DPAPI）", code=ErrorCode.UNAUTHORIZED, status_code=500)
    return _dpapi_unprotect(blob[len(_CREDENTIAL_MAGIC):], _entropy_for_purpose(purpose))


def write_protected_bytes(path: Path, plaintext: bytes, purpose: str) -> None:
    """原子写入用途域 DPAPI 密文；不创建明文旁路文件。"""
    _write_atomically(path, protect_bytes_for_purpose(plaintext, purpose))


def read_protected_bytes(path: Path, purpose: str) -> bytes | None:
    if not path.is_file():
        return None
    return unprotect_bytes_for_purpose(path.read_bytes(), purpose)


@dataclass(frozen=True, slots=True)
class RootKeyStatus:
    """给设置页/诊断用的状态投影，不含任何密钥材料。"""

    configured: bool
    source: str  # "environment" | "dpapi" | "none"
    protected_by: str  # "dpapi" | "environment" | "none"


def _key_path(data_root: Path) -> Path:
    return data_root / SECURE_DIR / KEY_FILE


def _key_file_present(data_root: Path | None) -> bool:
    return data_root is not None and _key_path(data_root).is_file()


def root_key_status(data_root: Path | None = None) -> RootKeyStatus:
    """只读状态：不创建目录、不生成密钥、不读取密钥内容。"""
    if (os.environ.get(ENV_NAME) or "").strip():
        return RootKeyStatus(True, "environment", "environment")
    if data_root is None:
        root = get_settings().sqlite_data_root
        data_root = root if root is not None else None
    if _key_file_present(data_root):
        return RootKeyStatus(True, "dpapi", "dpapi")
    return RootKeyStatus(False, "none", "none")


def _write_atomically(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    if os.name != "nt":
        os.chmod(path, 0o600)


def ensure_root_key(data_root: Path) -> str:
    """返回可用的 AES-GCM 根密钥（base64url，无填充）。

    幂等：已存在即解密返回，不覆盖、不轮换。生成只在首次初始化发生一次。
    """
    existing = (os.environ.get(ENV_NAME) or "").strip()
    if existing:
        return existing

    path = _key_path(data_root)
    if path.is_file():
        payload = path.read_bytes()
        if not payload.startswith(_MAGIC):
            raise AppError("本机根密钥文件格式不支持，请重新初始化本机凭据", code=ErrorCode.UNAUTHORIZED, status_code=500)
        plaintext = _dpapi_unprotect(payload[len(_MAGIC):])
        key = base64.urlsafe_b64encode(plaintext).decode().rstrip("=")
        logger.info("root_key_loaded", extra={"extra_fields": {"source": "dpapi"}})
        return key

    if not dpapi_available():
        raise AppError(
            "未配置 APP_ENCRYPTION_KEY，且当前系统没有可用的本机凭据保护（DPAPI），无法安全保存模型密钥",
            code=ErrorCode.UNAUTHORIZED,
            status_code=500,
        )

    plaintext = secrets.token_bytes(_KEY_BYTES)
    _write_atomically(path, _MAGIC + _dpapi_protect(plaintext))
    key = base64.urlsafe_b64encode(plaintext).decode().rstrip("=")
    # 只记录来源与路径类别，不记录密钥、不记录完整路径中的用户名。
    logger.info("root_key_created", extra={"extra_fields": {"source": "dpapi", "file": KEY_FILE}})
    return key


def ensure_root_key_for_desktop(data_root: Path) -> str:
    """桌面启动入口：生成/读取根密钥并注入进程环境变量，供既有 crypto 复用。"""
    key = ensure_root_key(data_root)
    os.environ[ENV_NAME] = key
    # get_settings 是 lru_cache，注入后必须让后续读取拿到新环境。
    get_settings.cache_clear()
    return key


__all__ = [
    "RootKeyStatus",
    "dpapi_available",
    "ensure_root_key",
    "ensure_root_key_for_desktop",
    "protect_bytes_for_purpose",
    "read_protected_bytes",
    "root_key_status",
    "unprotect_bytes_for_purpose",
    "write_protected_bytes",
]
