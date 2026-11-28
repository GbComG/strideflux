"""模型配置接口：预设、保存、脱敏、修改不清密钥、删除、根密钥状态。"""

from __future__ import annotations

import json

import pytest

SYNTHETIC_KEY = "sk-synthetic-model-init-0001"


@pytest.fixture()
def clean_llm_env(monkeypatch):
    for name in (
        "RUNNERDATA_LLM_BASE_URL", "RUNNERDATA_LLM_MODEL", "RUNNERDATA_LLM_API_KEY",
        "LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "DEEPSEEK_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


def _save(client, **overrides):
    payload = {"base_url": "https://api.example.com/v1", "model": "demo-model"}
    payload.update(overrides)
    return client.put("/api/v1/settings/llm", json=payload)


def test_presets_are_address_templates_and_never_carry_keys(client, seeded_user):
    response = client.get("/api/v1/settings/llm/presets")
    assert response.status_code == 200
    presets = response.json()["presets"]
    ids = {p["id"] for p in presets}
    assert {"deepseek", "openai", "ollama", "custom"} <= ids
    for preset in presets:
        assert preset["compatibility"] == "openai_compatible_documented"
        assert "api_key" not in json.dumps(preset)
    # 预设只是模板：非自定义项都必须给地址，自定义项必须留空由用户填写
    for preset in presets:
        assert (preset["base_url"] != "") == (preset["id"] != "custom")


def test_save_masks_key_and_keeps_it_usable(client, seeded_user, clean_llm_env):
    response = _save(client, api_key=SYNTHETIC_KEY)
    assert response.status_code == 200
    body = response.json()
    assert body["llm"]["api_key_configured"] is True
    assert body["llm"]["model"] == "demo-model"
    assert SYNTHETIC_KEY not in response.text

    # 密文可解密且与新配置一致：证明「保存」真的可用，而不只是回显状态。
    from app.agent.llm import load_llm_config
    from app.core.db import SessionLocal

    with SessionLocal() as db:
        config = load_llm_config(seeded_user.id, db)
    assert config.api_key == SYNTHETIC_KEY
    assert config.model == "demo-model"
    assert config.base_url == "https://api.example.com/v1/chat/completions"


def test_modifying_other_fields_does_not_clear_existing_key(client, seeded_user, clean_llm_env):
    _save(client, api_key=SYNTHETIC_KEY)
    changed = _save(client, model="demo-model-2")

    assert changed.status_code == 200
    assert changed.json()["llm"]["api_key_configured"] is True
    assert changed.json()["llm"]["model"] == "demo-model-2"

    from app.agent.llm import load_llm_config
    from app.core.db import SessionLocal

    with SessionLocal() as db:
        assert load_llm_config(seeded_user.id, db).api_key == SYNTHETIC_KEY


def test_delete_clears_configuration_and_reports_explicit_blocker(client, seeded_user, clean_llm_env):
    _save(client, api_key=SYNTHETIC_KEY)
    response = client.delete("/api/v1/settings/llm")
    assert response.status_code == 200
    body = response.json()["llm"]
    assert body["base_url"] is None and body["model"] is None
    assert body["api_key_configured"] is False
    assert SYNTHETIC_KEY not in response.text

    from app.agent.llm import LlmNotConfiguredError, load_llm_config
    from app.core.db import SessionLocal

    with SessionLocal() as db, pytest.raises(LlmNotConfiguredError):
        load_llm_config(seeded_user.id, db)


@pytest.mark.parametrize(("field", "value", "expected"), [
    ("base_url", "ftp://api.example.com", "http"),
    ("base_url", "http://api.remote.example.com", "HTTPS"),
    ("base_url", "https://api.example.com/v1?x=1", "查询串"),
    ("model", "   ", "模型名称"),
])
def test_invalid_configuration_returns_actionable_validation_error(client, seeded_user, field, value, expected):
    payload = {"base_url": "https://api.example.com/v1", "model": "demo-model", field: value}
    response = client.put("/api/v1/settings/llm", json=payload)
    assert response.status_code == 422
    assert expected in response.text


def test_settings_expose_root_key_state_without_key_material(client, seeded_user):
    body = client.get("/api/v1/settings").json()
    llm = body["llm"]
    assert llm["root_key_configured"] is True
    assert llm["root_key_source"] in {"environment", "dpapi"}
    assert "APP_ENCRYPTION_KEY" not in json.dumps(body)
