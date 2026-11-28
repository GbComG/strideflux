"""G4C-R2 tests for registration recovery and durable COROS connection state."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from app.adapters import coros_mcp_client
from app.api.v1 import sources
from app.core.coros_region import CorosRegion
from app.main import create_app
from app.models.source import DataSource
from app.services import sync
from app.services.coros_oauth import REGISTERED_REDIRECT_URI, CorosOAuthError, CorosOAuthService
from tests.test_coros_oauth import (
    _callback_from_authorize,
    _start,
    mock_mcp,
    mock_oauth,
    oauth_service,
    protected_storage_stub,
    state_from,
    synthetic_discovery,
)


def _authorization_params(start):
    return {key: values[0] for key, values in parse_qs(urlsplit(start["authorization_url"]).query).items()}


def test_explicit_token_invalid_client_recovers_with_new_browser_transaction(tmp_path):
    registrations = []
    exchanges = []

    def register():
        registrations.append(len(registrations) + 1)
        return 201, ('{"client_id":"fixture-id-%s"}' % registrations[-1]).encode(), {}

    def exchange(url, form, timeout):
        assert url == f"{CorosRegion.CN.issuer}/oauth2/token"
        assert form["resource"] == CorosRegion.CN.resource
        exchanges.append(form.copy())
        if form["code"] == "rejected-code":
            return 400, b'{"error":"invalid_client"}', {}
        return 200, b'{"access_token":"fixture-access","refresh_token":"fixture-refresh","expires_in":3600}', {}

    params = dict(data_root=tmp_path, http_json=synthetic_discovery(CorosRegion.CN, register=register),
                  http_post=exchange)
    service = CorosOAuthService(**params)
    first = service.start(1, 1)
    assert _authorization_params(first)["client_id"] == "fixture-id-1"
    service.complete(state_from(first), "first-code")
    existing = service._token_store.load(1, 1)

    rejected = service.start(1, 1)
    with pytest.raises(CorosOAuthError) as exc:
        service.complete(state_from(rejected), "rejected-code")
    assert exc.value.detail["provider_error"] == "invalid_client"
    assert not service.client_id_configured()
    assert service._token_store.load(1, 1) == existing
    assert registrations == [1]
    with pytest.raises(CorosOAuthError) as replay:
        service.complete(state_from(rejected), "rejected-code")
    assert replay.value.code == "COROS_STATE_INVALID"

    restarted = CorosOAuthService(**params)
    with ThreadPoolExecutor(max_workers=4) as pool:
        retries = list(pool.map(lambda source: restarted.start(1, source), (1, 2, 3, 4)))
    assert registrations == [1, 2]
    assert {_authorization_params(result)["client_id"] for result in retries} == {"fixture-id-2"}
    recovered = _authorization_params(retries[0])
    old = _authorization_params(rejected)
    assert recovered["state"] != old["state"]
    assert recovered["code_challenge"] != old["code_challenge"]
    assert recovered["code_challenge_method"] == "S256"
    restarted.complete(recovered["state"], "new-code")
    assert [form["code"] for form in exchanges] == ["first-code", "rejected-code", "new-code"]
    assert exchanges[-1]["client_id"] == "fixture-id-2"
    assert exchanges[-1]["code_verifier"] != exchanges[-2]["code_verifier"]
    assert CorosOAuthService(**params)._client_registry.load(CorosRegion.CN, REGISTERED_REDIRECT_URI) == "fixture-id-2"


@pytest.mark.parametrize(("failure", "invalidates"), [
    ("invalid_client", True),
    ("invalid_grant", False),
    ("plain_401", False),
    ("timeout", False),
    ("upstream_failure", False),
])
def test_refresh_invalidates_only_explicit_matching_client(tmp_path, failure, invalidates):
    grants = []

    def exchange(url, form, timeout):
        grants.append(form["grant_type"])
        if form["grant_type"] == "authorization_code":
            return 200, b'{"access_token":"fixture-a","refresh_token":"fixture-r"}', {}
        if failure == "timeout":
            raise TimeoutError("fixture")
        return {
            "invalid_client": (401, b'{"error":"invalid_client"}', {}),
            "invalid_grant": (400, b'{"error":"invalid_grant"}', {}),
            "plain_401": (401, b'{}', {}),
            "upstream_failure": (503, b'{"error":"invalid_client"}', {}),
        }[failure]

    service = CorosOAuthService(data_root=tmp_path, http_post=exchange, http_json=synthetic_discovery(CorosRegion.CN))
    service.complete(state_from(service.start(1, 1)), "initial-code")
    saved = service._token_store.load(1, 1)
    with pytest.raises(CorosOAuthError) as rejected:
        service.force_refresh(1, 1)
    assert rejected.value.code == ("COROS_OAUTH_NETWORK" if failure in {"timeout", "upstream_failure"}
                                   else "AUTH_EXPIRED")
    assert grants == ["authorization_code", "refresh_token"]
    assert service.client_id_configured() is not invalidates
    assert service.status(1, 1).client_id_configured is not invalidates
    assert service._token_store.load(1, 1) == saved
    if invalidates:
        with pytest.raises(CorosOAuthError, match="重新授权"):
            service.force_refresh(1, 1)
        assert grants == ["authorization_code", "refresh_token"]


@pytest.mark.parametrize("failed_region", list(CorosRegion))
def test_rejected_credential_does_not_invalidate_new_or_other_region_record(tmp_path, failed_region):
    other_uri = "http://127.0.0.1:8765/different-callback"

    def exchange(url, form, timeout):
        assert url == f"{failed_region.issuer}/oauth2/token"
        assert form["resource"] == failed_region.resource
        if form["grant_type"] == "authorization_code":
            return 200, b'{"access_token":"fixture-a","refresh_token":"fixture-r"}', {}
        assert form["client_id"] == f"{failed_region.name}-old"
        return 401, b'{"error":"invalid_client"}', {}

    service = CorosOAuthService(data_root=tmp_path, region=failed_region, http_post=exchange,
                                http_json=synthetic_discovery(failed_region))
    registry = service._client_registry
    for region in CorosRegion:
        registry.save(region, REGISTERED_REDIRECT_URI, f"{region.name}-old")
    registry.save(failed_region, other_uri, "another-callback")
    service.complete(state_from(service.start(1, 1)), "fixture-code", issuer=failed_region.issuer)
    for attempt in range(2):
        with pytest.raises(CorosOAuthError, match="重新授权"):
            service.force_refresh(1, 1)
        for region in CorosRegion:
            if region is failed_region:
                assert registry.load(region, REGISTERED_REDIRECT_URI) == (None if attempt == 0 else "replacement")
            else:
                assert registry.load(region, REGISTERED_REDIRECT_URI) == f"{region.name}-old"
        assert registry.load(failed_region, other_uri) == "another-callback"
        registry.save(failed_region, REGISTERED_REDIRECT_URI, "replacement")


def test_other_oauth_stages_do_not_invalidate_registration(tmp_path):
    region = CorosRegion.CN
    service = CorosOAuthService(data_root=tmp_path, http_json=synthetic_discovery(region),
                                http_post=lambda *_: pytest.fail("browser error must not be exchanged"))
    attempt = service.start(1, 1)
    with pytest.raises(CorosOAuthError) as browser_error:
        service.complete(state_from(attempt), error="invalid_client")
    assert browser_error.value.code == "COROS_AUTHORIZATION_DENIED"
    assert service.client_id_configured()

    other = CorosOAuthService(
        data_root=tmp_path, region=CorosRegion.US,
        http_json=synthetic_discovery(CorosRegion.US, register=lambda: (400, b'{"error":"invalid_client"}', {})),
    )
    with pytest.raises(CorosOAuthError) as registration_error:
        other.start(1, 1)
    assert registration_error.value.code == "COROS_CLIENT_REGISTRATION_FAILED"
    assert service.client_id_configured()
    assert not other.client_id_configured()


def test_registration_does_not_reuse_id_that_was_explicitly_rejected(tmp_path):
    attempts = []

    def register():
        attempts.append(1)
        return 201, b'{"client_id":"fixture-old"}', {}

    service = CorosOAuthService(data_root=tmp_path, http_json=synthetic_discovery(CorosRegion.CN, register=register),
                                http_post=lambda *_: (400, b'{"error":"invalid_client"}', {}))
    first = service.start(1, 1)
    with pytest.raises(CorosOAuthError):
        service.complete(state_from(first), "fixture-code")
    with pytest.raises(CorosOAuthError) as rejected:
        service.start(1, 1)
    assert rejected.value.code == "COROS_CLIENT_REGISTRATION_INVALID"
    assert len(attempts) == 2
    assert not service.client_id_configured()


def test_restart_resumes_persisted_authorization_before_enabling_sync(
    client, seeded_user, oauth_service, mock_mcp, monkeypatch, tmp_path,
):
    service, provider = oauth_service
    source_id, url = _start(client, service, provider)
    assert _callback_from_authorize(client, url).headers["location"] == "/data/sources?coros=connected"
    assert len(mock_mcp.calls) == 2
    old = service._token_store.load(1, source_id)
    _, url = _start(client, service, provider)

    def interrupt_after_save(*_):
        raise RuntimeError("synthetic process interruption")

    with monkeypatch.context() as scope:
        scope.setattr(sources, "_verify_coros_connection", interrupt_after_save)
        with pytest.raises(RuntimeError, match="synthetic process interruption"):
            _callback_from_authorize(client, url)
    assert len(mock_mcp.calls) == 2
    pending = client.get("/api/v1/sources/coros/oauth/status").json()
    assert pending["authorized"] and pending["source_status"] == "connecting"
    assert not client.get("/api/v1/sources").json()["items"][0]["is_enabled"]
    assert service._token_store.load(1, source_id) != old

    restart = create_app()
    restarted_service = CorosOAuthService(data_root=tmp_path / "RunnerData",
                                          http_json=lambda *_: pytest.fail("restart must not register"),
                                          http_post=lambda *_: pytest.fail("unexpired credentials do not need exchange"))
    restart.state.coros_oauth_service = restarted_service
    started, released = Event(), Event()
    original = coros_mcp_client.check_oauth_connection
    persisted = restarted_service._token_store.load(1, source_id)

    def hold_handshake(token, region):
        assert token == persisted.access_token and region is CorosRegion.CN
        started.set()
        assert released.wait(4)
        original(token, region)

    monkeypatch.setattr(coros_mcp_client, "check_oauth_connection", hold_handshake)
    with TestClient(restart) as browser:
        try:
            assert started.wait(4)
            assert browser.get("/api/v1/sources/coros/oauth/status").json()["source_status"] == "connecting"
            assert not browser.get("/api/v1/sources").json()["items"][0]["is_enabled"]
        finally:
            released.set()
        deadline = monotonic() + 4
        while monotonic() < deadline:
            row = browser.get("/api/v1/sources").json()["items"][0]
            if row["status"] == "connected":
                break
            sleep(0.02)
        assert row["status"] == "connected" and row["is_enabled"]
    assert len(mock_mcp.calls) == 4 and provider.registration_count == 1


@pytest.mark.parametrize(("source_status", "enabled", "scope", "expected_code"), [
    ("connecting", 0, "activities", "COROS_CONNECTION_REQUIRED"),
    ("configured", 1, "health", "AUTH_REQUIRED"),
    ("connected", 0, "health", "COROS_CONNECTION_REQUIRED"),
])
def test_sync_checks_connection_and_enablement_independently(
    client, seeded_user, db, monkeypatch, source_status, enabled, scope, expected_code,
):
    source = DataSource(user_id=seeded_user.id, source_type="coros_mcp", name="fixture",
                        status=source_status, is_enabled=enabled)
    db.add(source)
    db.commit()

    def unexpected(*args, **kwargs):
        pytest.fail("unverified source entered a provider pipeline")

    monkeypatch.setattr(sync.SyncService, "_execute", unexpected)
    monkeypatch.setattr(sync.SyncService, "_run_health", unexpected)
    response = client.post(f"/api/v1/sources/{source.id}/sync", json={"scope": scope})
    assert response.status_code == 202
    assert response.json()["status"] == "failed"
    assert response.json()["error_code"] == expected_code


def test_temporary_handshake_failure_keeps_authorization_and_blocks_sync(
    client, seeded_user, oauth_service, mock_mcp,
):
    service, provider = oauth_service
    mock_mcp.status = 503
    source_id, url = _start(client, service, provider)
    assert "coros=connection_test_failed" in _callback_from_authorize(client, url).headers["location"]
    saved = service._token_store.load(1, source_id)
    assert saved is not None
    status = client.get("/api/v1/sources/coros/oauth/status").json()
    assert status["authorized"] and status["source_status"] == "connection_test_failed"
    sync_response = client.post(f"/api/v1/sources/{source_id}/sync", json={"scope": "health"}).json()
    assert sync_response["status"] == "failed"
    assert service._token_store.load(1, source_id) == saved
    assert len(mock_mcp.calls) == 1
    mock_mcp.status = 200
    assert client.post(f"/api/v1/sources/{source_id}/test").json()["ok"]
    assert client.get("/api/v1/sources").json()["items"][0]["status"] == "connected"
    assert service._token_store.load(1, source_id) == saved
