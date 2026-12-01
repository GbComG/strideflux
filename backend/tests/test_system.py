"""系统端点测试：健康检查 200 + 版本可访问。"""

from __future__ import annotations


def test_health_returns_200_and_ok(client, prepared_database):
    response = client.get("/api/v1/system/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    # 版本号随发布递增：这里断言"与 Settings 一致"，而不是钉死某个字面量，
    # 否则每次发版都要改测试（2026-12-01 1.5.1 发版时就被钉死过）。
    from app.core.config import Settings

    assert body["version"] == Settings().APP_VERSION
    assert body["migration"] not in ("", "unknown")
    assert response.headers.get("X-Request-Id")


def test_version_endpoint(client):
    response = client.get("/api/v1/system/version")
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "RunnerData"
    assert body["api_version"] == "v1"
    assert "schema.sql" in body["contract"]


def test_unknown_path_uses_unified_error_body(client):
    response = client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    body = response.json()
    assert set(body) == {"code", "message", "detail", "request_id"}
    assert body["code"] == "NOT_FOUND"
    assert body["request_id"]


def test_openapi_available(client):
    response = client.get("/openapi.json")
    assert response.status_code == 200
    assert "/api/v1/system/health" in response.json()["paths"]
