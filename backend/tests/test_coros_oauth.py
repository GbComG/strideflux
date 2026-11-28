"""COROS OAuth 定向合成测试：本地 Mock OAuth Server + 合成凭据存储替身。

不访问真实 COROS 端点、不调用 MCP 业务工具、不写入真实运动数据。
"""
from __future__ import annotations

import json
import logging
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.adapters import coros_mcp_client
from app.adapters.base import AdapterError
from app.adapters.coros_query_devices_audit import resolve_audit_access_token
from app.core.coros_region import CorosRegion
from app.services import coros_oauth
from app.services.coros_oauth import (
    REGISTERED_REDIRECT_URI,
    SCOPES,
    CorosOAuthError,
    CorosOAuthService,
    CorosTokenStore,
    CorosTokens,
    _StateStore,
    _post_form,
    _request_json,
    pkce_challenge,
)


def public_metadata(region):
    issuer = region.issuer
    return {
        "issuer": issuer,
        "authorization_endpoint": issuer + "/oauth2/authorize",
        "token_endpoint": issuer + "/oauth2/token",
        "revocation_endpoint": issuer + "/oauth2/revoke",
        "registration_endpoint": issuer + "/connect/register",
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "response_types_supported": ["code"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_basic"],
        "code_challenge_methods_supported": ["S256"],
    }


def protected_resource(region):
    return {
        "resource": region.resource,
        "authorization_servers": [region.issuer],
        "scopes_supported": SCOPES.split(),
    }


def registration_body():
    return {
        "client_name": "RunnerData",
        "redirect_uris": [REGISTERED_REDIRECT_URI],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "scope": SCOPES,
        "token_endpoint_auth_method": "none",
    }


@pytest.fixture(autouse=True)
def protected_storage_stub(monkeypatch):
    """Capture the protection interface with no DPAPI calls."""
    records = {}

    def write(path, payload, purpose):
        records[path, purpose] = payload
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic-storage-marker")

    def read(path, purpose):
        return records[path, purpose] if path.is_file() else None

    monkeypatch.setattr(coros_oauth, "read_protected_bytes", read)
    monkeypatch.setattr(coros_oauth, "write_protected_bytes", write)
    return records


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class MockOAuthServer:
    """Local HTTP mock; every token is synthetic and never sent to COROS."""

    def __init__(self) -> None:
        self.authorizations: dict[str, dict] = {}
        self.codes: dict[str, str] = {}
        self.refresh_tokens: dict[str, str] = {}
        self.refresh_count = 0
        self.revoke_count = 0
        self.registration_count = 0
        self.exchange_forms: list[dict] = []
        self.refresh_forms: list[dict] = []
        self.fail_next_exchange = False
        self.fail_refresh = False
        self._sequence = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002 - silence server logs
                return

            def _json(self, status: int, body: dict) -> None:
                raw = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):  # noqa: N802
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path == "/.well-known/oauth-protected-resource/mcp":
                    self._json(200, protected_resource(CorosRegion.CN))
                    return
                if parsed.path == "/.well-known/oauth-authorization-server":
                    self._json(200, public_metadata(CorosRegion.CN))
                    return
                if parsed.path != "/oauth2/authorize":
                    self._json(404, {"error": "not_found"})
                    return
                query = dict(urllib.parse.parse_qsl(parsed.query))
                if query.get("redirect_uri") != REGISTERED_REDIRECT_URI:
                    self._json(400, {"error": "redirect_uri_mismatch"})
                    return
                if (query.get("resource") != CorosRegion.CN.resource
                        or query.get("client_id") != "synthetic-client-id"
                        or query.get("code_challenge_method") != "S256"):
                    self._json(400, {"error": "invalid_request"})
                    return
                outer._sequence += 1
                code = f"synthetic-code-{outer._sequence}"
                state = query.get("state", "")
                outer.codes[code] = state
                outer.authorizations[state] = {
                    "code_challenge": query.get("code_challenge"),
                    "client_id": query.get("client_id"),
                }
                location = REGISTERED_REDIRECT_URI + "?" + urllib.parse.urlencode(
                    {"state": state, "code": code}
                )
                self.send_response(302)
                self.send_header("Location", location)
                self.end_headers()

            def do_POST(self):  # noqa: N802
                parsed = urllib.parse.urlsplit(self.path)
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                if parsed.path == "/connect/register":
                    outer.registration_count += 1
                    if self.headers.get("Authorization") or self.headers.get_content_type() != "application/json":
                        self._json(400, {"error": "invalid_request"})
                    elif json.loads(raw) != registration_body():
                        self._json(400, {"error": "invalid_client_metadata"})
                    else:
                        self._json(201, {"client_id": "synthetic-client-id", **registration_body()})
                    return
                form = dict(urllib.parse.parse_qsl(raw.decode("utf-8")))
                if parsed.path == "/oauth2/token":
                    if form.get("grant_type") == "authorization_code":
                        outer._exchange(self, form)
                    elif form.get("grant_type") == "refresh_token":
                        outer._refresh(self, form)
                    else:
                        self._json(400, {"error": "unsupported_grant_type"})
                    return
                if parsed.path == "/oauth2/revoke":
                    outer.revoke_count += 1
                    self._json(200, {})
                    return
                self._json(404, {"error": "not_found"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def _exchange(self, handler: BaseHTTPRequestHandler, form: dict) -> None:
        self.exchange_forms.append(form)
        if (set(form) != {"grant_type", "code", "redirect_uri", "client_id", "code_verifier", "resource"}
                or form["resource"] != CorosRegion.CN.resource
                or form["redirect_uri"] != REGISTERED_REDIRECT_URI
                or form["client_id"] != "synthetic-client-id"):
            handler._json(400, {"error": "invalid_request"})
            return
        code = form.get("code", "")
        state = self.codes.pop(code, None)
        auth = self.authorizations.get(state or "")
        if self.fail_next_exchange:
            self.fail_next_exchange = False
            handler._json(400, {"error": "invalid_grant"})
            return
        verifier = form.get("code_verifier", "")
        challenge = auth.get("code_challenge") if auth else None
        if not challenge or pkce_challenge(verifier) != challenge:
            handler._json(400, {"error": "pkce_verification_failed"})
            return
        refresh = f"synthetic-refresh-{self._sequence}"
        self.refresh_tokens[refresh] = state or ""
        handler._json(200, {
            "access_token": f"synthetic-access-{self._sequence}",
            "refresh_token": refresh,
            "token_type": "Bearer",
            "scope": "openid mcp.tools offline_access",
            "expires_in": 3600,
        })

    def _refresh(self, handler: BaseHTTPRequestHandler, form: dict) -> None:
        self.refresh_count += 1
        self.refresh_forms.append(form)
        if (set(form) != {"grant_type", "refresh_token", "client_id", "resource"}
                or form["client_id"] != "synthetic-client-id" or form["resource"] != CorosRegion.CN.resource):
            handler._json(400, {"error": "invalid_request"})
            return
        if self.fail_refresh:
            handler._json(400, {"error": "invalid_grant"})
            return
        refresh = form.get("refresh_token", "")
        if refresh not in self.refresh_tokens:
            handler._json(400, {"error": "invalid_grant"})
            return
        self._sequence += 1
        next_refresh = f"synthetic-refresh-{self._sequence}"
        self.refresh_tokens.pop(refresh, None)
        self.refresh_tokens[next_refresh] = "rotated"
        handler._json(200, {
            "access_token": f"synthetic-access-{self._sequence}",
            "refresh_token": next_refresh,
            "token_type": "Bearer",
            "scope": "openid mcp.tools offline_access",
            "expires_in": 3600,
        })

    def local_url(self, regional_url):
        parsed = urllib.parse.urlsplit(regional_url)
        assert f"{parsed.scheme}://{parsed.netloc}" == CorosRegion.CN.issuer
        return parsed._replace(scheme="http", netloc=f"127.0.0.1:{self._server.server_port}").geturl()

    def request_json(self, url, body, timeout):
        return _request_json(self.local_url(url), body, timeout)

    def post_form(self, url, body, timeout):
        return _post_form(self.local_url(url), body, timeout)

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


def _open_no_redirect(url: str) -> tuple[int, str | None]:
    request = urllib.request.Request(url)
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=5) as response:
            return response.status, response.headers.get("Location")
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.headers.get("Location") if exc.headers else None


@pytest.fixture()
def mock_oauth():
    server = MockOAuthServer()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture()
def mock_mcp(monkeypatch):
    class Handshake:
        calls = []
        status = 200

        @classmethod
        def wire(cls, payload, token, session_id, *, url, timeout):
            method = payload["method"]
            assert method in {"initialize", "notifications/initialized"}
            assert token.startswith("synthetic-access-") and timeout == 8
            cls.calls.append((url, method))
            if method == "initialize":
                if cls.status != 200:
                    return cls.status, b"", {}
                return 200, b'{"jsonrpc":"2.0","id":1,"result":{}}', {"Content-Type": "application/json"}
            return 204, b"", {}

    monkeypatch.setattr(coros_mcp_client, "_wire_post", Handshake.wire)
    return Handshake


@pytest.fixture()
def oauth_service(client, tmp_path, mock_oauth, mock_mcp):
    service = CorosOAuthService(
        data_root=tmp_path / "RunnerData",
        http_json=mock_oauth.request_json,
        http_post=mock_oauth.post_form,
    )
    previous = client.app.state.coros_oauth_service
    client.app.state.coros_oauth_service = service
    try:
        yield service, mock_oauth
    finally:
        client.app.state.coros_oauth_service = previous


def _start(client, service, mock_oauth) -> tuple[int, str]:
    response = client.post("http://127.0.0.1:8765/api/v1/sources/coros/oauth/start", json={},
                           headers={"Origin": "http://127.0.0.1:8765"})
    assert response.status_code == 200, response.text
    source_id = response.json()["source_id"]
    auth_url = response.json()["authorization_url"]
    assert auth_url.startswith(CorosRegion.CN.issuer + "/oauth2/authorize?")
    assert response.headers["cache-control"] == "no-store"
    return source_id, mock_oauth.local_url(auth_url)


def _callback_from_authorize(client, auth_url: str):
    status, location = _open_no_redirect(auth_url)
    assert status == 302 and location
    return client.get(location, follow_redirects=False)


def _token_path(tmp_path, source_id: int):
    return tmp_path / "RunnerData" / "secure" / "coros" / "1" / f"{source_id}.dpapi"


def test_normal_login_callback_pkce_and_protected_store(client, seeded_user, tmp_path, oauth_service, mock_mcp, caplog):
    service, mock = oauth_service
    source_id, auth_url = _start(client, service, mock)
    parsed = urllib.parse.parse_qs(urllib.parse.urlsplit(auth_url).query)
    assert parsed["redirect_uri"] == [REGISTERED_REDIRECT_URI]
    assert parsed["code_challenge_method"] == ["S256"]
    assert parsed["resource"] == [CorosRegion.CN.resource]
    assert mock.registration_count == 1
    assert "code_verifier" not in parsed and "client_secret" not in parsed

    # The mock /authorize verifies the exact registered redirect and stores the S256 challenge;
    # /token rejects the exchange if the verifier does not match.
    with caplog.at_level(logging.WARNING, logger="httpx"):
        callback = _callback_from_authorize(client, auth_url)
    assert callback.status_code == 303, callback.text
    assert callback.headers["location"] == "/data/sources?coros=connected"
    assert mock_mcp.calls == [(CorosRegion.CN.resource, "initialize"),
                              (CorosRegion.CN.resource, "notifications/initialized")]

    status = client.get("/api/v1/sources/coros/oauth/status").json()
    assert status["authorized"] is True
    assert status["state"] == "authorized"
    assert status["source_id"] == source_id
    assert status["has_refresh_token"] is True
    assert status["scope"] == "openid mcp.tools offline_access"

    path = _token_path(tmp_path, source_id)
    assert path.is_file()
    raw = path.read_bytes()
    assert b"synthetic-access-1" not in raw
    assert b"synthetic-refresh-1" not in raw
    tokens = CorosTokenStore(tmp_path / "RunnerData").load(1, source_id)
    assert tokens is not None and tokens.access_token == "synthetic-access-1"
    public = json.dumps(status) + str(callback.headers) + callback.text + caplog.text
    assert tokens.access_token not in public
    assert tokens.refresh_token not in public
    assert (tokens.issuer, tokens.resource) == (CorosRegion.CN.issuer, CorosRegion.CN.resource)
    assert tokens.redirect_uri == REGISTERED_REDIRECT_URI


def test_state_mismatch_and_replay_are_rejected(client, seeded_user, tmp_path, oauth_service):
    service, mock = oauth_service
    source_id, auth_url = _start(client, service, mock)
    parsed = urllib.parse.parse_qs(urllib.parse.urlsplit(auth_url).query)
    state = parsed["state"][0]
    # wrong state never consumes or returns a token
    bad = client.get(
        "/api/v1/sources/coros/callback",
        params={"state": "wrong-state", "code": "synthetic-code-1"},
        follow_redirects=False,
    )
    assert bad.status_code == 303
    assert "coros=error" in bad.headers["location"]
    assert not _token_path(tmp_path, source_id).exists()
    # first valid callback succeeds; replay fails without minting another token
    ok = _callback_from_authorize(client, auth_url)
    assert ok.status_code == 303 and "coros=connected" in ok.headers["location"]
    assert _token_path(tmp_path, source_id).exists()
    replay = client.get(
        "/api/v1/sources/coros/callback",
        params={"state": state, "code": "synthetic-code-1"},
        follow_redirects=False,
    )
    assert replay.status_code == 303 and "coros=error" in replay.headers["location"]
    assert _token_path(tmp_path, source_id).exists()


def test_exchange_failure_does_not_store_tokens(client, seeded_user, tmp_path, oauth_service):
    service, mock = oauth_service
    source_id, auth_url = _start(client, service, mock)
    mock.fail_next_exchange = True
    callback = _callback_from_authorize(client, auth_url)
    assert callback.status_code == 303
    assert "coros=error" in callback.headers["location"]
    assert not _token_path(tmp_path, source_id).exists()
    status = client.get("/api/v1/sources/coros/oauth/status").json()
    assert status["authorized"] is False


def test_refresh_rotates_and_persists_with_protection(client, seeded_user, tmp_path, oauth_service):
    service, mock = oauth_service
    source_id, auth_url = _start(client, service, mock)
    assert _callback_from_authorize(client, auth_url).status_code == 303
    response = client.post("/api/v1/sources/coros/oauth/refresh", json={"source_id": source_id})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == "authorized"
    tokens = CorosTokenStore(tmp_path / "RunnerData").load(1, source_id)
    assert tokens is not None
    assert tokens.access_token.startswith("synthetic-access-")
    assert tokens.refresh_token == "synthetic-refresh-2"
    assert mock.refresh_count == mock.registration_count == 1
    assert mock.refresh_forms[0]["refresh_token"] == "synthetic-refresh-1"
    raw = _token_path(tmp_path, source_id).read_bytes()
    assert tokens.access_token.encode() not in raw


def test_refresh_failure_is_honest(client, seeded_user, tmp_path, oauth_service):
    service, mock = oauth_service
    source_id, auth_url = _start(client, service, mock)
    assert _callback_from_authorize(client, auth_url).status_code == 303
    mock.fail_refresh = True
    with pytest.raises(CorosOAuthError) as excinfo:
        service.force_refresh(1, source_id)
    assert excinfo.value.code == "AUTH_EXPIRED"
    # token remains on disk for a deliberate re-authorization; no fresh token is invented.
    assert _token_path(tmp_path, source_id).exists()

    api_response = client.post("/api/v1/sources/coros/oauth/refresh", json={"source_id": source_id})
    assert api_response.status_code == 401
    assert api_response.json()["code"] == "AUTH_EXPIRED"
    sources = client.get("/api/v1/sources").json()["items"]
    source = next(item for item in sources if item["id"] == source_id)
    assert source["status"] == "reauthorization_required"
    assert source["is_enabled"] is False


def test_logout_revokes_and_clears_protected_store(client, seeded_user, tmp_path, oauth_service):
    service, mock = oauth_service
    source_id, auth_url = _start(client, service, mock)
    assert _callback_from_authorize(client, auth_url).status_code == 303
    response = client.post("/api/v1/sources/coros/logout", json={"source_id": source_id})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["logged_out"] is True
    assert body["remote_revoked"] is True
    assert mock.revoke_count == 1
    assert not _token_path(tmp_path, source_id).exists()
    status = client.get("/api/v1/sources/coros/oauth/status").json()
    assert status["authorized"] is False
    assert status["state"] == "not_connected"


def test_expired_without_refresh_requires_reauthorization(tmp_path):
    store = CorosTokenStore(tmp_path / "RunnerData")
    tokens = CorosTokens(
        access_token="synthetic-expired-access",
        refresh_token=None,
        token_type="Bearer",
        scope="openid mcp.tools offline_access",
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
        client_id="synthetic-client-id",
        obtained_at=datetime.now(UTC) - timedelta(hours=1),
    )
    store.save(1, 2, tokens)
    service = CorosOAuthService(data_root=tmp_path / "RunnerData")
    status = service.status(1, 2)
    assert status.authorized is True
    assert status.state == "reauthorization_required"
    with pytest.raises(CorosOAuthError) as excinfo:
        service.get_access_token(1, 2)
    assert excinfo.value.code == "AUTH_EXPIRED"


def test_user_and_source_isolation(tmp_path):
    store = CorosTokenStore(tmp_path / "RunnerData")
    for user_id, source_id in ((1, 1), (1, 2), (2, 1)):
        store.save(user_id, source_id, CorosTokens(
            access_token=f"synthetic-{user_id}-{source_id}",
            refresh_token=None, token_type="Bearer", scope="openid",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            client_id="synthetic-client-id", obtained_at=datetime.now(UTC),
        ))
    assert store.load(1, 1).access_token == "synthetic-1-1"
    assert store.load(1, 2).access_token == "synthetic-1-2"
    assert store.load(2, 1).access_token == "synthetic-2-1"
    assert len(list((tmp_path / "RunnerData" / "secure" / "coros").rglob("*.dpapi"))) == 3


def test_registration_is_reused_after_restart(tmp_path, mock_oauth):
    kwargs = {"data_root": tmp_path, "http_json": mock_oauth.request_json}
    first = CorosOAuthService(**kwargs).start(1, 1)
    second = CorosOAuthService(**kwargs).start(1, 1)
    assert mock_oauth.registration_count == 1
    assert first["authorization_url"] != second["authorization_url"]


def test_redirect_uri_mismatch_fails_before_network(tmp_path):
    def unexpected_request(*args):
        pytest.fail("network on invalid callback")

    service = CorosOAuthService(data_root=tmp_path, http_json=unexpected_request)
    with pytest.raises(CorosOAuthError) as excinfo:
        service.start(1, 1, "http://127.0.0.1:8766/api/v1/sources/coros/callback")
    assert excinfo.value.code == "COROS_REDIRECT_URI_MISMATCH"


def test_registration_store_scopes_dpapi_calls(tmp_path, protected_storage_stub):
    registry = CorosOAuthService(data_root=tmp_path)._client_registry
    registry.save(CorosRegion.CN, REGISTERED_REDIRECT_URI, "synthetic-client-id")
    (path, purpose), raw = next(iter(protected_storage_stub.items()))
    assert purpose.startswith("coros-oauth/client/")
    assert path.suffix == ".dpapi" and b"synthetic-client-id" not in path.read_bytes()
    data = json.loads(raw)
    assert (data["issuer"], data["resource"]) == (CorosRegion.CN.issuer, CorosRegion.CN.resource)
    assert registry.load(CorosRegion.CN, REGISTERED_REDIRECT_URI) == "synthetic-client-id"
    assert registry.load(CorosRegion.EU, REGISTERED_REDIRECT_URI) is None
    assert registry.load(CorosRegion.CN, "http://127.0.0.1:8766/api/v1/sources/coros/callback") is None
    assert CorosOAuthService(data_root=tmp_path / "other-windows-profile").client_id_configured() is False


def test_state_is_one_time_and_time_limited(monkeypatch):
    clock = [datetime(2026, 11, 26, 0, 0, tzinfo=UTC)]
    store = _StateStore(ttl_s=600, clock=lambda: clock[0])
    state, verifier = store.issue(1, 2, REGISTERED_REDIRECT_URI, "synthetic-client-id")
    assert len(verifier) >= 43
    pending = store.consume(state)
    assert pending.user_id == 1 and pending.source_id == 2
    with pytest.raises(CorosOAuthError) as replay:
        store.consume(state)
    assert replay.value.code == "COROS_STATE_INVALID"

    state2, _ = store.issue(1, 2, REGISTERED_REDIRECT_URI, "synthetic-client-id")
    clock[0] += timedelta(seconds=601)
    with pytest.raises(CorosOAuthError) as expired:
        store.consume(state2)
    assert expired.value.code == "COROS_STATE_EXPIRED"


def test_audit_entry_only_resolves_local_token_and_fails_closed():
    class FakeService:
        def get_access_token(self, user_id, source_id):
            raise CorosOAuthError("COROS 尚未授权", code="AUTH_REQUIRED", status_code=401)

    with pytest.raises(AdapterError) as excinfo:
        resolve_audit_access_token(1, 2, service=FakeService())
    assert excinfo.value.code == "AUTH_REQUIRED"


@pytest.mark.parametrize("provider_status", [400, 409, 500])
def test_dcr_http_error_is_redacted(tmp_path, provider_status, caplog):
    value = "secretProviderPayload"
    requests = []

    def transport(url, body, timeout):
        requests.append((url, body))
        if body is not None:
            return provider_status, json.dumps({
                "error": value, "error_description": value, "client_secret": value,
            }).encode(), {}
        document = protected_resource(CorosRegion.CN) if "protected-resource" in url else public_metadata(CorosRegion.CN)
        return 200, json.dumps(document).encode(), {}

    service = CorosOAuthService(data_root=tmp_path, http_json=transport)
    with pytest.raises(CorosOAuthError) as failure:
        service.start(1, 1)
    assert failure.value.code == "COROS_CLIENT_REGISTRATION_FAILED"
    assert failure.value.detail == {"http_status": provider_status, "provider_error": "registration_failed"}
    assert value not in str(failure.value) + caplog.text
    assert len(requests) == 3 and requests[2][1] == registration_body()
    assert not service.client_id_configured()


@pytest.mark.parametrize("body", [
    {}, {"client_id": 5}, {"client_id": " "}, {"client_id": "bad\nheader"},
    {"client_id": "fixture", "token_endpoint_auth_method": "client_secret_basic"},
    {"client_id": "fixture", "redirect_uris": []},
    {"client_id": "fixture", "grant_types": "authorization_code"},
    {"client_id": "fixture", "response_types": ["token"]},
])
def test_dcr_invalid_fields_fail_closed(tmp_path, body):
    def transport(url, payload, timeout):
        if payload is not None:
            return 201, json.dumps(body).encode(), {}
        document = protected_resource(CorosRegion.CN) if "protected-resource" in url else public_metadata(CorosRegion.CN)
        return 200, json.dumps(document).encode(), {}

    service = CorosOAuthService(data_root=tmp_path, http_json=transport)
    with pytest.raises(CorosOAuthError) as failure:
        service.start(1, 1)
    assert failure.value.code == "COROS_CLIENT_REGISTRATION_INVALID"
    assert not service.client_id_configured()


def synthetic_discovery(region, *, changes=None, register=None):
    def transport(url, body, timeout):
        assert urllib.parse.urlsplit(url).netloc == urllib.parse.urlsplit(region.issuer).netloc
        if body is not None:
            assert url == region.issuer + "/connect/register" and body == registration_body()
            return register() if register else (201, b'{"client_id":"fixture-public-client"}', {})
        doc = protected_resource(region) if "protected-resource" in url else public_metadata(region)
        if changes and "authorization-server" in url:
            doc.update(changes)
        return 200, json.dumps(doc).encode(), {}
    return transport


def test_registration_timeout_does_not_get_retried_automatically(tmp_path, caplog):
    attempts = []

    def timeout():
        attempts.append(1)
        raise TimeoutError("doNotLogThis")

    service = CorosOAuthService(
        data_root=tmp_path, http_json=synthetic_discovery(CorosRegion.CN, register=timeout),
    )
    with pytest.raises(CorosOAuthError) as failure:
        service.start(1, 1)
    assert failure.value.code == "COROS_CLIENT_REGISTRATION_NETWORK"
    assert len(attempts) == 1 and not service.client_id_configured()
    assert "doNotLogThis" not in str(failure.value) + caplog.text


@pytest.mark.parametrize("change", [
    {"issuer": CorosRegion.EU.issuer},
    {"token_endpoint": CorosRegion.US.issuer + "/oauth2/token"},
    {"registration_endpoint": "https://wrong.invalid/connect/register"},
    {"code_challenge_methods_supported": ["plain"]},
    {"token_endpoint_auth_methods_supported": ["client_secret_basic"]},
])
def test_discovery_mismatch_refuses_registration(tmp_path, change):
    def unexpected():
        pytest.fail("DCR attempted with mismatched metadata")

    service = CorosOAuthService(
        data_root=tmp_path,
        http_json=synthetic_discovery(CorosRegion.CN, changes=change, register=unexpected),
    )
    with pytest.raises(CorosOAuthError) as failure:
        service.start(1, 1)
    assert failure.value.code == "COROS_DISCOVERY_MISMATCH"


def test_discovery_transient_error_has_no_regional_fallback(tmp_path):
    requests = []

    def unavailable(url, body, timeout):
        requests.append(url)
        return 503, b"{}", {}

    service = CorosOAuthService(data_root=tmp_path, http_json=unavailable)
    with pytest.raises(CorosOAuthError) as failure:
        service.start(1, 1)
    assert failure.value.code == "COROS_DISCOVERY_FAILED"
    assert requests == [CorosRegion.CN.issuer + "/.well-known/oauth-protected-resource/mcp"]


def test_discovery_oidc_fallback_for_same_issuer_only(tmp_path):
    requests = []
    transport = synthetic_discovery(CorosRegion.CN)

    def fallback(url, body, timeout):
        requests.append(url)
        if url.endswith("/.well-known/oauth-authorization-server"):
            return 404, b"{}", {}
        return transport(url, body, timeout)

    service = CorosOAuthService(data_root=tmp_path, http_json=fallback)
    assert service.start(1, 1)["redirect_uri"] == REGISTERED_REDIRECT_URI
    assert requests[2] == CorosRegion.CN.issuer + "/.well-known/openid-configuration"


def test_concurrent_starts_share_one_registration(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    registrations = []

    def registered():
        registrations.append(1)
        return 201, b'{"client_id":"fixture-shared"}', {}

    service = CorosOAuthService(
        data_root=tmp_path, http_json=synthetic_discovery(CorosRegion.CN, register=registered),
    )
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda source: service.start(1, source), (1, 2)))
    assert len(registrations) == 1
    assert [r["source_id"] for r in responses] == [1, 2]


def state_from(start):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(start["authorization_url"]).query)["state"][0]


def test_region_isolation_between_registration_refresh_and_mcp(tmp_path, mock_mcp):
    requests = []

    def service(region):
        def post(url, form, timeout):
            requests.append((region, url, form["resource"]))
            return 200, b'{"access_token":"synthetic-access-1","refresh_token":"fixture-refresh","expires_in":3600}', {}

        def register():
            requests.append((region, "DCR"))
            return 201, json.dumps({"client_id": f"fixture-{region.name}"}).encode(), {}

        return CorosOAuthService(
            data_root=tmp_path, region=region, http_post=post,
            http_json=synthetic_discovery(region, register=register),
        )

    cn, eu, us = (service(region) for region in CorosRegion)
    for service_obj, source in ((cn, 1), (eu, 2), (us, 3)):
        region = service_obj.region
        auth = service_obj.start(1, source)
        assert auth["authorization_url"].startswith(region.issuer + "/oauth2/authorize?")
        service_obj.complete(state_from(auth), "fixture-code", issuer=region.issuer)
        service_obj.force_refresh(1, source)
        coros_mcp_client.check_oauth_connection(
            service_obj.get_access_token(1, source, resource=region.resource), region,
        )
    assert [r for r in requests if r[1] == "DCR"] == [(region, "DCR") for region in CorosRegion]
    for region, url, resource in (r for r in requests if r[1] != "DCR"):
        assert url == region.issuer + "/oauth2/token" and resource == region.resource
    assert [dest for dest, method in mock_mcp.calls if method == "initialize"] == [
        region.resource for region in CorosRegion
    ]
    before = len(requests)
    with pytest.raises(CorosOAuthError, match="区域不匹配"):
        eu.get_access_token(1, 1)
    with pytest.raises(CorosOAuthError, match="区域不匹配"):
        eu.force_refresh(1, 1)
    with pytest.raises(CorosOAuthError, match="目的地"):
        cn.get_access_token(1, 1, resource=CorosRegion.EU.resource)
    assert eu.status(1, 1).state == "reauthorization_required"
    assert eu.logout(1, 1) == {"logged_out": True, "remote_revoked": False}
    assert len(requests) == before


@pytest.mark.parametrize(("kwargs", "code", "error"), [
    ({}, None, "COROS_CODE_MISSING"),
    ({"issuer": CorosRegion.US.issuer}, "fixture-code", "COROS_ISSUER_MISMATCH"),
    ({"callback_uri": "http://localhost:8765/api/v1/sources/coros/callback"}, "fixture-code", "COROS_REDIRECT_URI_MISMATCH"),
])
def test_invalid_callback_does_not_exchange(tmp_path, kwargs, code, error):
    def stop(*args):
        pytest.fail("invalid callback reached exchange")

    service = CorosOAuthService(data_root=tmp_path, http_post=stop, http_json=synthetic_discovery(CorosRegion.CN))
    with pytest.raises(CorosOAuthError) as failure:
        service.complete(state_from(service.start(1, 1)), code, **kwargs)
    assert failure.value.code == error


def test_issuer_required_when_advertised(tmp_path):
    service = CorosOAuthService(
        data_root=tmp_path,
        http_json=synthetic_discovery(CorosRegion.CN, changes={"authorization_response_iss_parameter_supported": True}),
    )
    with pytest.raises(CorosOAuthError, match="授权服务器不匹配"):
        service.complete(state_from(service.start(1, 1)), "fixture-code")


def test_invalid_grant_does_not_replace_prior_authorization(client, seeded_user, oauth_service):
    service, mock = oauth_service
    source_id, url = _start(client, service, mock)
    assert "coros=connected" in _callback_from_authorize(client, url).headers["location"]
    old = service._token_store.load(1, source_id)
    assert old is not None
    _, url = _start(client, service, mock)
    mock.fail_next_exchange = True
    assert "coros=error" in _callback_from_authorize(client, url).headers["location"]
    assert service._token_store.load(1, source_id) == old
    assert mock.registration_count == 1


def test_failed_mcp_handshake_can_be_retried(client, seeded_user, oauth_service, mock_mcp):
    service, mock = oauth_service
    mock_mcp.status = 503
    source_id, url = _start(client, service, mock)
    callback = _callback_from_authorize(client, url)
    assert callback.headers["location"] == "/data/sources?coros=connection_test_failed"
    status = client.get("/api/v1/sources/coros/oauth/status").json()
    assert status["authorized"] and status["source_status"] == "connection_test_failed"
    assert not client.get("/api/v1/sources").json()["items"][0]["is_enabled"]
    mock_mcp.status = 200
    assert client.post(f"/api/v1/sources/{source_id}/test").json()["ok"]
    assert client.get("/api/v1/sources").json()["items"][0]["is_enabled"]
    assert mock.registration_count == 1


def test_callback_and_network_errors_do_not_disclose_oauth_material(client, seeded_user, oauth_service, caplog):
    service, mock = oauth_service
    _, url = _start(client, service, mock)
    status, location = _open_no_redirect(url)
    assert status == 302 and location
    code = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)["code"][0]
    mock.fail_next_exchange = True
    # Suppress the synthetic browser's own request URL logging, then require the
    # production application's callback log to be present and free of OAuth values.
    with caplog.at_level(logging.WARNING, logger="httpx"):
        with caplog.at_level(logging.INFO, logger="runnerdata.app"):
            callback = client.get(location, follow_redirects=False)
    assert any(getattr(record, "path", None) == "/api/v1/sources/coros/callback" for record in caplog.records)
    verifier = mock.exchange_forms[0]["code_verifier"]
    result = callback.text + str(callback.headers) + caplog.text
    assert code not in result and verifier not in result
    assert "synthetic-access-" not in result and "synthetic-refresh-" not in result
    assert callback.headers["referrer-policy"] == "no-referrer"
    assert callback.headers["cache-control"] == "no-store"


def test_logout_discards_pending_authorization(tmp_path):
    service = CorosOAuthService(data_root=tmp_path, http_json=synthetic_discovery(CorosRegion.CN))
    state = state_from(service.start(1, 1))
    service.logout(1, 1)
    with pytest.raises(CorosOAuthError, match="已失效"):
        service.complete(state, "fixture-code")


def test_desktop_first_connect_from_uninitialized_profile(tmp_path, seeded_user, mock_oauth, mock_mcp):
    from fastapi.testclient import TestClient
    from app.desktop import local_application

    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>RunnerData</html>", encoding="utf-8")
    app, open_url = local_application(tmp_path, 8765, "fixture-desktop-session")
    service = CorosOAuthService(data_root=tmp_path / "profile",
                                http_json=mock_oauth.request_json, http_post=mock_oauth.post_form)
    app.state.coros_oauth_service = service
    with TestClient(app, base_url="http://127.0.0.1:8765") as browser:
        assert browser.get(open_url, follow_redirects=False).status_code == 303
        status = browser.get("/api/v1/sources/coros/oauth/status").json()
        assert status["client_id_configured"] is False and status["authorized"] is False
        assert mock_oauth.registration_count == 0
        source_id, url = _start(browser, service, mock_oauth)
        assert mock_oauth.registration_count == 1
        cookie = browser.cookies.get("runnerdata_local")
        browser.cookies.clear()
        callback = _callback_from_authorize(browser, url)
        assert callback.headers["location"] == "/data/sources?coros=connected"
        assert browser.get("/api/v1/sources").status_code == 401
        browser.cookies.set("runnerdata_local", cookie)
        status = browser.get("/api/v1/sources/coros/oauth/status").json()
        assert status["source_id"] == source_id and status["source_status"] == "connected"
        assert status["authorized"] is True
    assert mock_mcp.calls[0] == (CorosRegion.CN.resource, "initialize")


def test_legacy_token_continues_on_original_cn_region(tmp_path):
    store = CorosTokenStore(tmp_path)
    legacy = {
        "version": 1, "access_token": "legacy-access", "refresh_token": "legacy-refresh",
        "token_type": "Bearer", "scope": "mcp.tools", "expires_at": None, "client_id": "legacy-client",
    }
    coros_oauth.write_protected_bytes(store.path(1, 1), json.dumps(legacy).encode(), "coros-oauth/token/1/1")
    def post(url, form, timeout):
        assert url == CorosRegion.CN.issuer + "/oauth2/token"
        assert form["client_id"] == "legacy-client" and form["resource"] == CorosRegion.CN.resource
        return 200, b'{"access_token":"updated-access","refresh_token":"updated-refresh","expires_in":3600}', {}

    cn = CorosOAuthService(data_root=tmp_path, http_post=post)
    eu = CorosOAuthService(data_root=tmp_path, region=CorosRegion.EU)
    assert cn.get_access_token(1, 1, resource=CorosRegion.CN.resource) == "legacy-access"
    with pytest.raises(CorosOAuthError) as failure:
        eu.get_access_token(1, 1, resource=CorosRegion.EU.resource)
    assert failure.value.code == "AUTH_EXPIRED"
    cn.force_refresh(1, 1)
    updated = json.loads(coros_oauth.read_protected_bytes(store.path(1, 1), "coros-oauth/token/1/1"))
    assert updated["version"] == 2 and updated["refresh_token"] == "updated-refresh"
    assert updated["issuer"] == CorosRegion.CN.issuer


def test_unbound_environment_id_is_not_used(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNNERDATA_COROS_CLIENT_ID", "unbound-injected-client-id")
    service = CorosOAuthService(data_root=tmp_path, http_json=synthetic_discovery(CorosRegion.CN))
    assert service.client_id_configured() is False
    url = service.start(1, 1)["authorization_url"]
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["client_id"] == ["fixture-public-client"]
