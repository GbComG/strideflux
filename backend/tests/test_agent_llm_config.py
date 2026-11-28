"""LLM 配置解析：数据库优先、环境兜底、密钥不进入 repr/响应、缺失即阻断。"""

from __future__ import annotations

import pytest

from app.agent.llm import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    LlmNotConfiguredError,
    load_llm_config,
)
from app.core.config import get_settings


@pytest.fixture()
def clean_llm_env(monkeypatch):
    for name in (
        "RUNNERDATA_LLM_BASE_URL",
        "RUNNERDATA_LLM_MODEL",
        "RUNNERDATA_LLM_API_KEY",
        "LLM_BASE_URL",
        "LLM_MODEL",
        "LLM_API_KEY",
        "DEEPSEEK_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


def test_missing_config_is_explicit_blocker(db, seeded_user, clean_llm_env):
    with pytest.raises(LlmNotConfiguredError) as exc:
        load_llm_config(1, db)
    assert exc.value.code == "LLM_NOT_CONFIGURED"
    assert exc.value.status_code == 409


def test_environment_config_uses_deepseek_defaults(db, seeded_user, clean_llm_env, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-deepseek-key")
    config = load_llm_config(1, db)

    assert config.base_url.endswith("/chat/completions")
    assert config.base_url.startswith(DEFAULT_BASE_URL)
    assert config.model == DEFAULT_MODEL
    assert config.source == "environment"
    assert "test-deepseek-key" not in repr(config)
    assert "test-deepseek-key" not in str(config)


def test_user_settings_override_environment(db, seeded_user, clean_llm_env, monkeypatch):
    from app.core.crypto import encrypt_secret
    from app.repository import users as users_repo

    if not get_settings().APP_ENCRYPTION_KEY:
        pytest.skip("APP_ENCRYPTION_KEY 未配置，无法验证加密密钥读取")

    monkeypatch.setenv("DEEPSEEK_API_KEY", "env-key-should-not-win")
    users_repo.upsert_settings(
        1,
        db,
        {
            "llm_base_url": "https://example.local/v1",
            "llm_model": "custom-model",
            "llm_api_key_enc": encrypt_secret("db-key-wins"),
            "llm_temperature": 0.1,
            "llm_max_tokens": 512,
        },
    )
    db.commit()

    config = load_llm_config(1, db)
    assert config.base_url == "https://example.local/v1/chat/completions"
    assert config.model == "custom-model"
    assert config.api_key == "db-key-wins"
    assert config.temperature == 0.1
    assert config.max_tokens == 512
    assert config.source == "user_settings"
    assert "db-key-wins" not in repr(config)


def test_invalid_base_url_is_rejected(db, seeded_user, clean_llm_env, monkeypatch):
    monkeypatch.setenv("RUNNERDATA_LLM_BASE_URL", "ftp://example.local")
    monkeypatch.setenv("RUNNERDATA_LLM_MODEL", "m")
    monkeypatch.setenv("RUNNERDATA_LLM_API_KEY", "k")

    with pytest.raises(LlmNotConfiguredError):
        load_llm_config(1, db)
