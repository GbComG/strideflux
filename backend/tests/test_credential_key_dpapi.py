"""本机根密钥（DPAPI）初始化：首次生成、幂等重载、环境变量优先、损坏即拒。

只使用合成密钥与临时目录，不触碰任何真实凭据或既有 DPAPI blob。
"""

from __future__ import annotations

import os
import sys

import pytest

from app.core.credential_key import ensure_root_key, root_key_status
from app.core.errors import AppError


@pytest.fixture()
def clean_env(monkeypatch):
    monkeypatch.delenv("APP_ENCRYPTION_KEY", raising=False)


@pytest.fixture()
def data_root(tmp_path):
    return tmp_path / "RunnerData"


@pytest.mark.windows_dpapi
@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI 仅 Windows 可用")
def test_first_run_creates_dpapi_protected_key_without_plaintext(data_root, clean_env):
    store = data_root / "secure" / "rootkey.dpapi"
    assert not store.exists()

    key = ensure_root_key(data_root)
    assert store.is_file()
    # 根密钥不得以明文形式落盘
    assert key.encode() not in store.read_bytes()
    assert len(key) >= 40

    status = root_key_status(data_root)
    assert (status.configured, status.source, status.protected_by) == (True, "dpapi", "dpapi")


@pytest.mark.windows_dpapi
@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI 仅 Windows 可用")
def test_repeated_calls_are_idempotent_and_do_not_rotate(data_root, clean_env):
    first = ensure_root_key(data_root)
    store = data_root / "secure" / "rootkey.dpapi"
    before = store.read_bytes()

    second = ensure_root_key(data_root)
    assert second == first
    assert store.read_bytes() == before


def test_environment_variable_wins_and_creates_no_file(data_root, monkeypatch):
    monkeypatch.setenv("APP_ENCRYPTION_KEY", "env-provided-key")
    assert ensure_root_key(data_root) == "env-provided-key"
    assert not (data_root / "secure" / "rootkey.dpapi").exists()
    status = root_key_status(data_root)
    assert (status.source, status.protected_by) == ("environment", "environment")


@pytest.mark.windows_dpapi
@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI 仅 Windows 可用")
def test_corrupted_store_is_rejected_explicitly(data_root, clean_env):
    store = data_root / "secure" / "rootkey.dpapi"
    store.parent.mkdir(parents=True)
    store.write_bytes(b"RDK1" + b"not-a-dpapi-blob")

    with pytest.raises(AppError) as excinfo:
        ensure_root_key(data_root)
    assert excinfo.value.status_code == 500
    assert "not-a-dpapi-blob" not in excinfo.value.message


def test_no_environment_and_no_dpapi_fails_instead_of_writing_plaintext(data_root, clean_env, monkeypatch):
    import app.core.credential_key as module

    monkeypatch.setattr(module, "dpapi_available", lambda: False)
    with pytest.raises(AppError) as excinfo:
        ensure_root_key(data_root)
    assert excinfo.value.status_code == 500
    assert not (data_root / "secure" / "rootkey.dpapi").exists()
    assert not data_root.exists() or not list(data_root.iterdir())
