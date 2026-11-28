from app.agent.llm import load_llm_config
from app.core.db import SessionLocal
from app.repository import model_profiles as repo

PATH = "/api/v1/settings/model-profiles"


def _create(client, name, provider="custom", **extra):
    payload = {
        "name": name, "provider_key": provider, "base_url": "https://example.invalid/v1",
        "model": "model-test", "api_key": f"sk-synthetic-{name}", **extra,
    }
    result = client.post(PATH, json=payload)
    assert result.status_code == 201, result.text
    assert payload["api_key"] not in result.text and "api_key_enc" not in result.json()
    return result.json()["id"]


def test_credentials_and_changes_are_independent(client, seeded_user):
    first = _create(client, "one", "deepseek")
    second = _create(client, "two", "deepseek")
    third = _create(client, "three", "openai")
    assert client.put(PATH + "/default", json={"profile_id": first}).status_code == 204
    assert client.patch(f"{PATH}/{first}", json={"model": "new-model"}).status_code == 200
    assert client.patch(f"{PATH}/{second}", json={"api_key": "sk-synthetic-rotated"}).status_code == 200
    assert client.patch(f"{PATH}/{third}", json={"enabled": False}).status_code == 200
    assert client.put(PATH + "/default", json={"profile_id": third}).status_code == 409
    assert client.delete(f"{PATH}/{first}").json()["code"] == "LLM_PROFILE_IN_USE"
    with SessionLocal() as db:
        from app.core.crypto import decrypt_secret

        active = load_llm_config(seeded_user.id, db)
        assert active.api_key == "sk-synthetic-one"
        assert active.model == "new-model"
        two = repo.get_profile(seeded_user.id, db, second)
        assert decrypt_secret(two.api_key_enc) == "sk-synthetic-rotated"
        assert two.model == "model-test"
    assert client.patch(f"{PATH}/{first}", json={"base_url": "https://other.invalid/v1"}).status_code == 422
    assert client.delete(f"{PATH}/{second}").status_code == 204
    lib = client.get(PATH).json()
    assert lib["default_profile_id"] == first
    assert [item["id"] for item in lib["profiles"]] == [first, third]
    assert all(item["api_key_masked"] == "••••••••" for item in lib["profiles"])


def test_invalid_key_is_not_returned(client, seeded_user):
    response = client.post(PATH, json={
        "name": "invalid", "base_url": "https://example.invalid/v1",
        "model": "model-test", "provider_key": "custom", "api_key": "SYNTHETIC" * 128,
    })
    assert response.status_code == 422
    assert "SYNTHETIC" not in response.text
