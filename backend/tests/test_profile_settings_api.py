"""档案与设置端点的契约形状（openapi: Profile / Settings / LLMSettingsStatus）。"""

from __future__ import annotations


def test_profile_roundtrip_contract_shape(client, seeded_user):
    response = client.get("/api/v1/profile/me")
    assert response.status_code == 200
    body = response.json()
    for field in (
        "display_name", "weight_kg", "height_cm", "birth_year", "hr_max", "hr_rest", "hr_lthr",
        "timezone", "hr_zone_model", "hr_zones", "preferred_units", "week_start", "exclude_simulated",
    ):
        assert field in body, field
    assert body["timezone"] == "Asia/Shanghai"
    assert body["hr_zone_model"] == "karvonen"  # 默认按心率储备（HRR）计算

    updated = client.put(
        "/api/v1/profile/me",
        json={
            "display_name": "王子煊",
            "weight_kg": 68.5,
            "height_cm": 176,
            "birth_year": 1995,
            "hr_max": 190,
            "hr_rest": 52,
            "timezone": "Asia/Shanghai",
            "hr_zone_model": "karvonen",
            "preferred_units": "metric",
            "week_start": 1,
            "exclude_simulated": True,
        },
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["hr_max"] == 190
    assert body["weight_kg"] == 68.5

    # 配置了 hr_max 后，详情页可以给出真实心率区间
    created = client.post(
        "/api/v1/activities",
        json={
            "activity_type": "running",
            "started_at": "2026-11-10T07:00:00+08:00",
            "duration_s": 1800,
            "distance_m": 5000,
        },
    ).json()
    detail = client.get(f"/api/v1/activities/{created['id']}").json()
    assert detail["hr_zones"] is not None
    assert [z["zone"] for z in detail["hr_zones"]] == ["Z1", "Z2", "Z3", "Z4", "Z5"]


def test_profile_rejects_out_of_range_hr(client, seeded_user):
    response = client.put("/api/v1/profile/me", json={"hr_max": 400})
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_settings_never_returns_api_key(client, seeded_user):
    response = client.put(
        "/api/v1/settings/llm",
        json={"base_url": "https://api.example.com/v1", "model": "demo-model", "api_key": "sk-test-123456"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["llm"]["api_key_configured"] is True
    assert "sk-test-123456" not in response.text
    assert "api_key" not in body["llm"]

    fetched = client.get("/api/v1/settings")
    assert fetched.status_code == 200
    assert fetched.json()["llm"]["api_key_configured"] is True
    assert "sk-test-123456" not in fetched.text


def test_settings_preferences_roundtrip(client, seeded_user):
    response = client.put("/api/v1/settings", json={"preferences": {"theme": "dark", "default_range": "30d"}})
    assert response.status_code == 200
    assert response.json()["preferences"]["theme"] == "dark"
    assert client.get("/api/v1/settings").json()["preferences"]["default_range"] == "30d"


def test_sources_list_is_empty_and_scoped(client, seeded_user):
    response = client.get("/api/v1/sources")
    assert response.status_code == 200
    assert response.json() == {"items": [], "total": 0}


def test_analysis_without_baseline_returns_409(client, seeded_user):
    # seed 走 fixture 的 ensure_default_user，无 profile → 应 409 而不是假数据
    response = client.get("/api/v1/analysis/hr-zones")
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "CONFLICT"
    assert "hr_max" in body["message"] or "档案" in body["message"]
