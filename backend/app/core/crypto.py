"""凭证加密（AES-GCM，D-04）。

根密钥只能来自环境变量 APP_ENCRYPTION_KEY。Phase 1 只提供实现与测试，
不接触任何真实凭证；明文不得进日志、不得回显。
"""

from __future__ import annotations

import base64
import os
import secrets

from app.core.config import get_settings
from app.core.errors import AppError, ErrorCode

_NONCE_BYTES = 12
_KEY_BYTES = 32
_VERSION = b"\x01"


def _load_key() -> bytes:
    raw = get_settings().APP_ENCRYPTION_KEY.strip()
    if not raw:
        raise AppError(
            "未配置 APP_ENCRYPTION_KEY，无法加解密凭证",
            code=ErrorCode.UNAUTHORIZED,
            status_code=500,
        )
    try:
        key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except Exception as exc:  # noqa: BLE001 - 转成统一错误
        raise AppError("APP_ENCRYPTION_KEY 不是合法的 base64 密钥") from exc
    if len(key) != _KEY_BYTES:
        raise AppError("APP_ENCRYPTION_KEY 必须解码为 32 字节")
    return key


def generate_key() -> str:
    """生成新的根密钥（写入 .env，不入库）。"""
    return base64.urlsafe_b64encode(secrets.token_bytes(_KEY_BYTES)).decode().rstrip("=")


def encrypt_secret(plaintext: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = _load_key()
    nonce = os.urandom(_NONCE_BYTES)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), _VERSION)
    return _VERSION + nonce + ciphertext


def decrypt_secret(blob: bytes) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not blob or blob[:1] != _VERSION:
        raise AppError("凭证密文格式不支持")
    key = _load_key()
    nonce, ciphertext = blob[1 : 1 + _NONCE_BYTES], blob[1 + _NONCE_BYTES :]
    return AESGCM(key).decrypt(nonce, ciphertext, _VERSION).decode("utf-8")


def mask_secret(plaintext: str) -> str:
    """只回显尾部 4 位，用于 credential_hint。"""
    if not plaintext:
        return ""
    tail = plaintext[-4:] if len(plaintext) > 4 else plaintext
    return f"****{tail}"
