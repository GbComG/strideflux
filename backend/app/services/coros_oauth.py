"""COROS OAuth for RunnerData (CN region, native public client).

Scope:
- browser authorization start, one-time state + PKCE S256;
- local callback validation, authorization-code exchange;
- refresh-token rotation;
- per-user/per-data-source DPAPI token store;
- status and local logout/revocation.

This module does not call MCP business tools. It only owns the OAuth session
needed by the existing MCP client and audit entry.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from app.core.config import get_settings
from app.core import network
from app.core.coros_region import CorosRegion, DEFAULT_COROS_REGION
from app.core.credential_key import (
    read_protected_bytes,
    write_protected_bytes,
)
from app.core.errors import AppError, ErrorCode

AUTHORIZATION_ENDPOINT = DEFAULT_COROS_REGION.issuer + "/oauth2/authorize"
TOKEN_ENDPOINT = DEFAULT_COROS_REGION.issuer + "/oauth2/token"
REVOCATION_ENDPOINT = DEFAULT_COROS_REGION.issuer + "/oauth2/revoke"
REGISTERED_REDIRECT_URI = "http://127.0.0.1:8765/api/v1/sources/coros/callback"
CALLBACK_PATH = "/api/v1/sources/coros/callback"
SCOPES = "openid mcp.tools offline_access"
STATE_TTL_S = 600
REFRESH_SKEW_S = 60
_HTTP_TIMEOUT_S = 20
_DISCOVERY_TIMEOUT_S = 6
_MAX_RESPONSE_BYTES = 65536
_GRANTS = ("authorization_code", "refresh_token")
_FORM_TRANSPORT = Callable[[str, dict[str, str], int], tuple[int, bytes, Mapping[str, str]]]
_JSON_TRANSPORT = Callable[[str, dict | None, int], tuple[int, bytes, Mapping[str, str]]]
_CLOCK = Callable[[], datetime]


class CorosOAuthError(AppError):
    """Stable OAuth error without token or authorization-code material."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "COROS_OAUTH_ERROR",
        status_code: int = 400,
        detail: dict | None = None,
    ) -> None:
        super().__init__(message, code=code, status_code=status_code, detail=detail)


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def _parse_iso(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def pkce_challenge(verifier: str) -> str:
    if not isinstance(verifier, str) or not 43 <= len(verifier) <= 128:
        raise ValueError("PKCE verifier must be 43..128 characters")
    return _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


@dataclass(frozen=True, slots=True)
class CorosTokens:
    access_token: str = field(repr=False)
    refresh_token: str | None = field(repr=False)
    token_type: str
    scope: str
    expires_at: datetime | None
    client_id: str
    obtained_at: datetime
    # Version 1 was produced only by the fixed CN flow.
    issuer: str = DEFAULT_COROS_REGION.issuer
    resource: str = DEFAULT_COROS_REGION.resource
    redirect_uri: str = REGISTERED_REDIRECT_URI

    def as_dict(self) -> dict:
        return {
            "version": 2,
            "issuer": self.issuer,
            "resource": self.resource,
            "redirect_uri": self.redirect_uri,
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "token_type": self.token_type,
            "scope": self.scope,
            "expires_at": _iso(self.expires_at),
            "client_id": self.client_id,
            "obtained_at": _iso(self.obtained_at),
        }

    @classmethod
    def from_dict(cls, data: object) -> "CorosTokens":
        if not isinstance(data, dict) or data.get("version") not in (1, 2):
            raise ValueError("unsupported token document")
        binding = {}
        if data["version"] == 2:
            for key in ("issuer", "resource", "redirect_uri"):
                value = data.get(key)
                if not isinstance(value, str) or not value:
                    raise ValueError("invalid token binding")
                binding[key] = value
        access = data.get("access_token")
        client_id = data.get("client_id")
        token_type = data.get("token_type") or "Bearer"
        scope = data.get("scope") or SCOPES
        refresh = data.get("refresh_token")
        if not isinstance(access, str) or not access.strip():
            raise ValueError("missing access token")
        if not isinstance(client_id, str) or not client_id.strip():
            raise ValueError("missing client id")
        if not isinstance(token_type, str) or not token_type.strip():
            raise ValueError("invalid token type")
        if not isinstance(scope, str):
            raise ValueError("invalid scope")
        if refresh is not None and (not isinstance(refresh, str) or not refresh.strip()):
            raise ValueError("invalid refresh token")
        obtained = _parse_iso(data.get("obtained_at")) or _now_utc()
        expires = _parse_iso(data.get("expires_at"))
        return cls(
            access_token=access,
            refresh_token=refresh,
            token_type=token_type,
            scope=scope,
            expires_at=expires,
            client_id=client_id,
            obtained_at=obtained,
            **binding,
        )


@dataclass(frozen=True, slots=True)
class CorosAuthStatus:
    source_id: int
    authorized: bool
    state: str
    expires_at: datetime | None
    has_refresh_token: bool
    scope: str | None
    client_id_configured: bool

    def as_dict(self) -> dict:
        return {
            "source_id": self.source_id,
            "authorized": self.authorized,
            "state": self.state,
            "expires_at": _iso(self.expires_at),
            "has_refresh_token": self.has_refresh_token,
            "scope": self.scope,
            "client_id_configured": self.client_id_configured,
        }


@dataclass(frozen=True, slots=True)
class PendingAuthorization:
    user_id: int
    source_id: int
    redirect_uri: str
    code_verifier: str = field(repr=False)
    client_id: str
    created_at: datetime
    region: CorosRegion
    require_iss: bool


@dataclass(frozen=True, slots=True)
class CompletedAuthorization:
    user_id: int
    source_id: int
    tokens: CorosTokens


class _StateStore:
    """Process-local, one-time, expiring OAuth state store."""

    def __init__(self, ttl_s: int = STATE_TTL_S, clock: _CLOCK = _now_utc) -> None:
        self._ttl_s = ttl_s
        self._clock = clock
        self._lock = threading.Lock()
        self._items: dict[str, PendingAuthorization] = {}

    @staticmethod
    def _key(state: str) -> str:
        return hashlib.sha256(state.encode("utf-8")).hexdigest()

    def issue(
        self, user_id: int, source_id: int, redirect_uri: str, client_id: str,
        region: CorosRegion = DEFAULT_COROS_REGION, require_iss: bool = False,
    ) -> tuple[str, str]:
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        with self._lock:
            self._prune()
            self._discard(user_id, source_id)
            self._items[self._key(state)] = PendingAuthorization(
                user_id=int(user_id),
                source_id=int(source_id),
                redirect_uri=redirect_uri,
                code_verifier=verifier,
                client_id=client_id,
                created_at=self._clock(),
                region=region,
                require_iss=require_iss,
            )
        return state, verifier

    def consume(self, state: object) -> PendingAuthorization:
        if not isinstance(state, str) or not 20 <= len(state) <= 200:
            raise CorosOAuthError("OAuth state 缺失或格式不正确", code="COROS_STATE_INVALID")
        with self._lock:
            pending = self._items.pop(self._key(state), None)
            self._prune()
        if pending is None:
            raise CorosOAuthError("OAuth state 已失效或已使用", code="COROS_STATE_INVALID")
        if (self._clock() - pending.created_at).total_seconds() > self._ttl_s:
            raise CorosOAuthError("OAuth state 已过期", code="COROS_STATE_EXPIRED")
        return pending

    def discard(self, user_id: int, source_id: int) -> None:
        with self._lock:
            self._discard(user_id, source_id)

    def _discard(self, user_id: int, source_id: int) -> None:
        keys = [key for key, item in self._items.items()
                if (item.user_id, item.source_id) == (user_id, source_id)]
        for key in keys:
            self._items.pop(key)

    def _prune(self) -> None:
        cutoff = self._clock() - timedelta(seconds=self._ttl_s)
        stale = [key for key, value in self._items.items() if value.created_at < cutoff]
        for key in stale:
            self._items.pop(key, None)


def _valid_client_id(value: object) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= 2048
            and all(33 <= ord(char) <= 126 for char in value))


class CorosClientRegistry:
    """Store public registrations in the current Windows user's profile."""

    def __init__(self, data_root: Path | None = None) -> None:
        self._data_root = data_root

    def _storage(self, region: CorosRegion, redirect_uri: str) -> tuple[Path, str, dict]:
        root = _resolve_data_root(self._data_root)
        if root is None:
            raise CorosOAuthError("本机安全存储不可用", code="COROS_SECURE_STORE_UNAVAILABLE", status_code=500)
        binding = {"issuer": region.issuer, "resource": region.resource, "redirect_uri": redirect_uri}
        digest = hashlib.sha256(json.dumps(binding, sort_keys=True).encode("utf-8")).hexdigest()
        return root / "secure" / "coros" / "clients" / f"{digest}.dpapi", f"coros-oauth/client/{digest}", binding

    def load_record(self, region: CorosRegion, redirect_uri: str) -> dict | None:
        if _resolve_data_root(self._data_root) is None:
            return None
        path, purpose, binding = self._storage(region, redirect_uri)
        try:
            raw = read_protected_bytes(path, purpose)
        except AppError:
            # A copied/unreadable registration cannot be reused. A new one must be protected
            # successfully before any authorization URL is returned.
            return None
        if raw is None:
            return None
        data = _response_json(raw)
        if (data.get("version") != 2 or any(data.get(k) != v for k, v in binding.items())
                or not _valid_client_id(data.get("client_id"))
                or type(data.get("invalidated", False)) is not bool):
            return None
        return data

    def load(self, region: CorosRegion, redirect_uri: str) -> str | None:
        record = self.load_record(region, redirect_uri)
        return record["client_id"] if record and not record.get("invalidated", False) else None

    def invalidate(self, region: CorosRegion, redirect_uri: str, client_id: str) -> None:
        """Mark only the matching active record. The coordinator holds its mutation lock."""
        if self.load(region, redirect_uri) == client_id:
            self.save(region, redirect_uri, client_id, invalidated=True)

    def save(
        self, region: CorosRegion, redirect_uri: str, client_id: str, *, invalidated: bool = False,
    ) -> None:
        if not _valid_client_id(client_id):
            raise ValueError("invalid client id")
        path, purpose, binding = self._storage(region, redirect_uri)
        data = {"version": 2, **binding, "client_id": client_id, "invalidated": invalidated}
        write_protected_bytes(path, json.dumps(data).encode("utf-8"), purpose)


def _purpose(user_id: int, source_id: int) -> str:
    return f"coros-oauth/token/{int(user_id)}/{int(source_id)}"


class CorosTokenStore:
    """Per-user and per-source DPAPI files; never writes plaintext token JSON."""

    def __init__(self, data_root: Path | None = None) -> None:
        self._data_root = data_root

    def path(self, user_id: int, source_id: int) -> Path:
        root = _resolve_data_root(self._data_root)
        if root is None:
            raise CorosOAuthError("本机安全存储不可用，无法读取 COROS 授权", code="COROS_SECURE_STORE_UNAVAILABLE", status_code=500)
        return root / "secure" / "coros" / str(int(user_id)) / f"{int(source_id)}.dpapi"

    def load(self, user_id: int, source_id: int) -> CorosTokens | None:
        raw = read_protected_bytes(self.path(user_id, source_id), _purpose(user_id, source_id))
        if raw is None:
            return None
        try:
            return CorosTokens.from_dict(json.loads(raw.decode("utf-8")))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise CorosOAuthError(
                "本机 COROS 授权信息损坏，请重新授权",
                code="COROS_TOKEN_STORE_INVALID",
                status_code=500,
            ) from exc

    def save(self, user_id: int, source_id: int, tokens: CorosTokens) -> None:
        raw = json.dumps(tokens.as_dict(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        write_protected_bytes(self.path(user_id, source_id), raw, _purpose(user_id, source_id))

    def delete(self, user_id: int, source_id: int) -> bool:
        path = self.path(user_id, source_id)
        if not path.is_file():
            return False
        path.unlink()
        return True


def _resolve_data_root(explicit: Path | None) -> Path | None:
    if explicit is not None:
        root = Path(explicit)
    else:
        root = get_settings().sqlite_data_root
        if root is None:
            home = (os.environ.get("RUNNERDATA_HOME") or "").strip()
            root = Path(home) if home else None
    if root is None:
        return None
    return root


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _post_form(url: str, form: dict[str, str], timeout: int = _HTTP_TIMEOUT_S) -> tuple[int, bytes, Mapping[str, str]]:
    request = urllib.request.Request(
        url, data=urllib.parse.urlencode(form).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
    )
    return _oauth_request(request, timeout)


def _request_json(url: str, body: dict | None, timeout: int) -> tuple[int, bytes, Mapping[str, str]]:
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    return _oauth_request(urllib.request.Request(url, data=data, headers=headers), timeout)


def _oauth_request(request: urllib.request.Request, timeout: int) -> tuple[int, bytes, Mapping[str, str]]:
    # 未配置代理时用空映射显式禁用环境代理；配置后与 MCP 共用同一代理。
    proxy_url = network.coros_proxy_url()
    opener = network.build_proxy_opener(proxy_url, _NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.geturl() != request.full_url:
                return 502, b"", {}
            return response.status, response.read(_MAX_RESPONSE_BYTES + 1), response.headers
    except urllib.error.HTTPError as exc:
        with exc:
            if proxy_url and exc.code == 407:
                raise CorosOAuthError(
                    "COROS 代理认证失败",
                    code="COROS_PROXY_UNAVAILABLE",
                    status_code=502,
                    detail={"proxy": network.proxy_display(proxy_url)},
                ) from None
            return exc.code, exc.read(_MAX_RESPONSE_BYTES + 1), exc.headers or {}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        if proxy_url:
            raise CorosOAuthError(
                "COROS OAuth 无法通过配置的代理完成请求",
                code="COROS_PROXY_UNAVAILABLE",
                status_code=502,
                detail={
                    "proxy": network.proxy_display(proxy_url),
                    "transport_error": network.network_error_name(exc),
                },
            ) from None
        raise


def _response_json(raw: bytes) -> dict:
    if len(raw) > _MAX_RESPONSE_BYTES:
        return {}
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


_PROVIDER_ERRORS = frozenset({
    "invalid_request", "invalid_client", "invalid_client_metadata", "invalid_redirect_uri",
    "invalid_grant", "invalid_scope", "unauthorized_client", "unsupported_grant_type",
    "access_denied", "server_error", "temporarily_unavailable", "unsupported_response_type",
})


def _token_error(body: dict, default: str) -> str:
    value = body.get("error")
    return value if isinstance(value, str) and value in _PROVIDER_ERRORS else default


def _includes(document: dict, key: str, *values: str) -> bool:
    items = document.get(key)
    return (isinstance(items, list) and all(isinstance(item, str) for item in items)
            and all(value in items for value in values))


class CorosOAuthService:
    def __init__(
        self,
        *,
        data_root: Path | None = None,
        region: CorosRegion = DEFAULT_COROS_REGION,
        client_registry: CorosClientRegistry | None = None,
        token_store: CorosTokenStore | None = None,
        state_store: _StateStore | None = None,
        http_post: _FORM_TRANSPORT | None = None,
        http_json: _JSON_TRANSPORT | None = None,
        clock: _CLOCK = _now_utc,
    ) -> None:
        if not isinstance(region, CorosRegion):
            raise ValueError("unsupported COROS region")
        self._region = region
        self._client_registry = client_registry or CorosClientRegistry(data_root)
        self._token_store = token_store or CorosTokenStore(data_root)
        self._state_store = state_store or _StateStore(clock=clock)
        self._http_post = http_post or _post_form
        self._http_json = http_json or _request_json
        self._clock = clock
        self._mutation_lock = threading.RLock()

    @property
    def region(self) -> CorosRegion:
        return self._region

    def connection_update(self):
        """Serialize local connection state changes with refresh and logout."""
        return self._mutation_lock

    @property
    def _issuer(self) -> str:
        return self.region.issuer

    def _metadata(self, url: str, *, optional: bool = False) -> dict | None:
        status, raw, _ = self._http_json(url, None, _DISCOVERY_TIMEOUT_S)
        if optional and status == 404:
            return None
        if status == 200:
            return _response_json(raw)
        raise CorosOAuthError("无法读取 COROS 授权元数据", code="COROS_DISCOVERY_FAILED",
                              status_code=502, detail={"http_status": status})

    def _discover(self) -> tuple[str | None, bool]:
        try:
            resource = self._metadata(self._issuer + "/.well-known/oauth-protected-resource/mcp")
            metadata = self._metadata(self._issuer + "/.well-known/oauth-authorization-server", optional=True)
            if metadata is None:
                metadata = self._metadata(self._issuer + "/.well-known/openid-configuration")
        except (urllib.error.URLError, TimeoutError, OSError):
            raise CorosOAuthError("无法连接 COROS 授权服务", code="COROS_DISCOVERY_FAILED", status_code=502) from None
        assert resource is not None and metadata is not None
        registration = metadata.get("registration_endpoint")
        iss_supported = metadata.get("authorization_response_iss_parameter_supported", False)
        if (resource.get("resource") != self.region.resource
                or resource.get("authorization_servers") != [self._issuer]
                or metadata.get("issuer") != self._issuer
                or metadata.get("authorization_endpoint") != self._issuer + "/oauth2/authorize"
                or metadata.get("token_endpoint") != self._issuer + "/oauth2/token"
                or metadata.get("revocation_endpoint") != self._issuer + "/oauth2/revoke"
                or (registration is not None and registration != self._issuer + "/connect/register")
                or type(iss_supported) is not bool
                or not _includes(metadata, "code_challenge_methods_supported", "S256")
                or not _includes(metadata, "grant_types_supported", *_GRANTS)
                or not _includes(metadata, "response_types_supported", "code")
                or not _includes(metadata, "token_endpoint_auth_methods_supported", "none")
                or not _includes(resource, "scopes_supported", *SCOPES.split())):
            raise CorosOAuthError("COROS 授权元数据与当前区域或客户端要求不匹配",
                                  code="COROS_DISCOVERY_MISMATCH", status_code=502)
        return registration, iss_supported or self.region is not DEFAULT_COROS_REGION

    def _prepare_client(self, redirect_uri: str, registration_endpoint: str | None) -> str:
        record = self._client_registry.load_record(self.region, redirect_uri)
        if record and not record.get("invalidated", False):
            return record["client_id"]
        if registration_endpoint is None:
            raise CorosOAuthError("当前 COROS 区域未公布客户端注册端点",
                                  code="COROS_CLIENT_REGISTRATION_UNAVAILABLE", status_code=502)
        settings = {
            "client_name": "RunnerData",
            "redirect_uris": [redirect_uri],
            "grant_types": list(_GRANTS),
            "response_types": ["code"],
            "scope": SCOPES,
            "token_endpoint_auth_method": "none",
        }
        try:
            status, raw, _ = self._http_json(registration_endpoint, settings, _HTTP_TIMEOUT_S)
        except (urllib.error.URLError, TimeoutError, OSError):
            raise CorosOAuthError("无法完成 COROS 客户端注册，请检查网络后重试",
                                  code="COROS_CLIENT_REGISTRATION_NETWORK", status_code=502) from None
        body = _response_json(raw)
        if status not in (200, 201):
            raise CorosOAuthError("COROS 客户端注册失败", code="COROS_CLIENT_REGISTRATION_FAILED",
                                  status_code=502, detail={"http_status": status,
                                  "provider_error": _token_error(body, "registration_failed")})
        client_id = body.get("client_id")
        if (not _valid_client_id(client_id)
                or (record is not None and client_id == record["client_id"])
                or body.get("token_endpoint_auth_method", "none") != "none"
                or body.get("redirect_uris", [redirect_uri]) != [redirect_uri]
                or ("grant_types" in body and not _includes(body, "grant_types", *_GRANTS))
                or ("response_types" in body and body["response_types"] != ["code"])):
            raise CorosOAuthError("COROS 返回的 public client 登记无效",
                                  code="COROS_CLIENT_REGISTRATION_INVALID", status_code=502)
        self._client_registry.save(self.region, redirect_uri, client_id)
        return client_id

    def client_id_configured(self) -> bool:
        return self._client_registry.load(self.region, REGISTERED_REDIRECT_URI) is not None

    def start(self, user_id: int, source_id: int, callback_uri: str | None = None) -> dict:
        effective = REGISTERED_REDIRECT_URI if callback_uri is None else callback_uri
        if effective != REGISTERED_REDIRECT_URI:
            raise CorosOAuthError(
                "COROS 回调地址与本地固定地址不一致，未发起授权",
                code="COROS_REDIRECT_URI_MISMATCH", status_code=409,
            )
        with self._mutation_lock:
            endpoint, require_iss = self._discover()
            client_id = self._prepare_client(effective, endpoint)
            state, verifier = self._state_store.issue(
                int(user_id), int(source_id), effective, client_id, self.region, require_iss,
            )
        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": effective,
            "scope": SCOPES,
            "resource": self.region.resource,
            "state": state,
            "code_challenge": pkce_challenge(verifier),
            "code_challenge_method": "S256",
        }
        url = f"{self._issuer}/oauth2/authorize?{urllib.parse.urlencode(params)}"
        return {
            "authorization_url": url,
            "source_id": int(source_id),
            "redirect_uri": effective,
            "expires_in": STATE_TTL_S,
            "pkce": "S256",
        }

    def complete(
        self, state: object, code: object = None, error: object = None, *,
        issuer: str | None = None, callback_uri: str = REGISTERED_REDIRECT_URI,
        before_save: Callable[[int, int], None] | None = None,
    ) -> CompletedAuthorization:
        with self._mutation_lock:
            pending = self._state_store.consume(state)
            if callback_uri != pending.redirect_uri:
                raise CorosOAuthError("COROS 回调地址不匹配", code="COROS_REDIRECT_URI_MISMATCH", status_code=409)
            if (pending.region is not self.region or (pending.require_iss and issuer is None)
                    or (issuer is not None and issuer != pending.region.issuer)):
                raise CorosOAuthError("COROS 回调授权服务器不匹配", code="COROS_ISSUER_MISMATCH")
            if error is not None:
                raise CorosOAuthError(
                    "COROS 授权未完成", code="COROS_AUTHORIZATION_DENIED",
                    detail={"provider_error": _token_error({"error": error}, "access_denied")},
                )
            if not isinstance(code, str) or not code.strip():
                raise CorosOAuthError("COROS 回调缺少授权码", code="COROS_CODE_MISSING")
            tokens = self._exchange_code(pending, code.strip())
            if before_save is not None:
                before_save(pending.user_id, pending.source_id)
            self._token_store.save(pending.user_id, pending.source_id, tokens)
            return CompletedAuthorization(pending.user_id, pending.source_id, tokens)

    def _send_form(self, endpoint: str, form: dict[str, str]) -> tuple[int, bytes, Mapping[str, str]]:
        try:
            return self._http_post(endpoint, form, _HTTP_TIMEOUT_S)
        except (urllib.error.URLError, TimeoutError, OSError):
            raise CorosOAuthError("无法连接 COROS 授权服务，请检查网络后重试",
                                  code="COROS_OAUTH_NETWORK", status_code=502) from None

    def _invalidate_rejected_client(
        self, status: int, body: dict, region: CorosRegion, redirect_uri: str, client_id: str,
    ) -> None:
        # RFC 6749 token errors report invalid_client in the JSON error field on 400/401.
        # Only callers that sent a client ID to the bound token endpoint use this path.
        if status in (400, 401) and _token_error(body, "") == "invalid_client":
            self._client_registry.invalidate(region, redirect_uri, client_id)

    def _exchange_code(self, pending: PendingAuthorization, code: str) -> CorosTokens:
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": pending.redirect_uri,
            "client_id": pending.client_id,
            "code_verifier": pending.code_verifier,
            "resource": pending.region.resource,
        }
        status, raw, _ = self._send_form(pending.region.issuer + "/oauth2/token", form)
        body = _response_json(raw)
        if status < 200 or status >= 300:
            self._invalidate_rejected_client(status, body, pending.region, pending.redirect_uri, pending.client_id)
            raise CorosOAuthError(
                "COROS 授权码交换失败，请重新授权",
                code="COROS_TOKEN_EXCHANGE_FAILED",
                status_code=400,
                detail={"http_status": status, "provider_error": _token_error(body, "token_exchange_failed")},
            )
        return self._tokens_from_response(body, pending.client_id, now=self._clock())

    def _tokens_from_response(
        self, body: dict, client_id: str, now: datetime, previous: CorosTokens | None = None,
    ) -> CorosTokens:
        access = body.get("access_token")
        if not isinstance(access, str) or not access or not all(33 <= ord(char) <= 126 for char in access):
            raise CorosOAuthError(
                "COROS 令牌响应缺少有效 access_token",
                code="COROS_TOKEN_RESPONSE_INVALID",
                status_code=502,
                detail={"provider_error": _token_error(body, "missing_access_token")},
            )
        refresh = body.get("refresh_token")
        if refresh is None and previous is not None:
            refresh = previous.refresh_token
        if refresh is not None and (not isinstance(refresh, str) or not refresh.strip()):
            raise CorosOAuthError(
                "COROS 令牌响应 refresh_token 非法",
                code="COROS_TOKEN_RESPONSE_INVALID",
                status_code=502,
            )
        token_type = body.get("token_type") or "Bearer"
        if not isinstance(token_type, str) or token_type.lower() != "bearer":
            raise CorosOAuthError("COROS 令牌类型不受支持", code="COROS_TOKEN_RESPONSE_INVALID", status_code=502)
        scope = body.get("scope") or (previous.scope if previous else SCOPES)
        if not isinstance(scope, str) or not set(scope.split()).issubset(SCOPES.split()):
            raise CorosOAuthError("COROS 令牌范围不受支持", code="COROS_TOKEN_RESPONSE_INVALID", status_code=502)
        expires_at = None
        expires_in = body.get("expires_in")
        if isinstance(expires_in, str) and expires_in.strip().isdigit():
            expires_in = int(expires_in.strip())
        if type(expires_in) in (int, float) and expires_in > 0:
            expires_at = now + timedelta(seconds=min(expires_in, 86400.0))
        if expires_at is None and body.get("expires_at"):
            expires_at = _parse_iso(body.get("expires_at"))
        return CorosTokens(
            access_token=access.strip(),
            refresh_token=refresh.strip() if isinstance(refresh, str) else None,
            token_type=str(token_type)[:64] or "Bearer",
            scope=str(scope)[:256] or SCOPES,
            expires_at=expires_at,
            client_id=client_id,
            obtained_at=now,
            issuer=self._issuer,
            resource=self.region.resource,
            redirect_uri=REGISTERED_REDIRECT_URI,
        )

    def _matches_region(self, tokens: CorosTokens) -> bool:
        return ((tokens.issuer, tokens.resource, tokens.redirect_uri)
                == (self._issuer, self.region.resource, REGISTERED_REDIRECT_URI))

    def _require_binding(self, tokens: CorosTokens) -> None:
        if not self._matches_region(tokens):
            raise CorosOAuthError("COROS 授权与当前区域不匹配，请重新连接",
                                  code="AUTH_EXPIRED", status_code=401)

    def status(self, user_id: int, source_id: int) -> CorosAuthStatus:
        tokens = self._token_store.load(user_id, source_id)
        if tokens is None or not self._matches_region(tokens):
            return CorosAuthStatus(
                source_id=int(source_id), authorized=False,
                state="not_connected" if tokens is None else "reauthorization_required",
                expires_at=None, has_refresh_token=False, scope=None,
                client_id_configured=self.client_id_configured(),
            )
        needs_refresh = tokens.expires_at is not None and tokens.expires_at <= self._clock() + timedelta(seconds=REFRESH_SKEW_S)
        state = "authorized"
        if needs_refresh and not tokens.refresh_token:
            state = "reauthorization_required"
        return CorosAuthStatus(
            source_id=int(source_id), authorized=True, state=state,
            expires_at=tokens.expires_at, has_refresh_token=bool(tokens.refresh_token),
            scope=tokens.scope, client_id_configured=self.client_id_configured(),
        )

    def get_access_token(self, user_id: int, source_id: int, *, resource: str | None = None) -> str:
        if resource is not None and resource != self.region.resource:
            raise CorosOAuthError("COROS 请求目的地与当前区域不匹配", code="AUTH_EXPIRED", status_code=401)
        with self._mutation_lock:
            tokens = self._token_store.load(user_id, source_id)
            if tokens is None:
                raise CorosOAuthError(
                    "COROS 尚未授权；请先在数据源页连接 COROS",
                    code="AUTH_REQUIRED",
                    status_code=401,
                )
            self._require_binding(tokens)
            if tokens.expires_at is not None and tokens.expires_at <= self._clock() + timedelta(seconds=REFRESH_SKEW_S):
                if tokens.refresh_token:
                    tokens = self._refresh_locked(user_id, source_id, tokens)
                else:
                    raise CorosOAuthError(
                        "COROS 授权已过期且没有刷新令牌；请重新授权",
                        code="AUTH_EXPIRED",
                        status_code=401,
                    )
            return tokens.access_token

    def force_refresh(self, user_id: int, source_id: int) -> CorosAuthStatus:
        with self._mutation_lock:
            tokens = self._token_store.load(user_id, source_id)
            if tokens is None:
                raise CorosOAuthError("COROS 尚未授权", code="AUTH_REQUIRED", status_code=401)
            self._require_binding(tokens)
            self._refresh_locked(user_id, source_id, tokens)
        return self.status(user_id, source_id)

    def _refresh_locked(self, user_id: int, source_id: int, tokens: CorosTokens) -> CorosTokens:
        if not tokens.refresh_token:
            raise CorosOAuthError(
                "COROS 没有可用的 refresh_token；请重新授权",
                code="AUTH_REFRESH_UNAVAILABLE",
                status_code=401,
            )
        registration = self._client_registry.load_record(self.region, tokens.redirect_uri)
        if (registration and registration.get("invalidated", False)
                and registration["client_id"] == tokens.client_id):
            raise CorosOAuthError(
                "COROS 客户端登记已失效，请重新授权", code="AUTH_EXPIRED", status_code=401,
                detail={"provider_error": "invalid_client"},
            )
        form = {
            "grant_type": "refresh_token",
            "refresh_token": tokens.refresh_token,
            "client_id": tokens.client_id,
            "resource": tokens.resource,
        }
        status, raw, _ = self._send_form(tokens.issuer + "/oauth2/token", form)
        body = _response_json(raw)
        if status == 429 or status >= 500:
            raise CorosOAuthError("COROS 刷新暂时失败", code="COROS_OAUTH_NETWORK",
                                  status_code=502, detail={"http_status": status})
        if status < 200 or status >= 300:
            self._invalidate_rejected_client(status, body, self.region, tokens.redirect_uri, tokens.client_id)
            raise CorosOAuthError(
                "COROS 刷新失败；请重新授权",
                code="AUTH_EXPIRED",
                status_code=401,
                detail={"http_status": status, "provider_error": _token_error(body, "refresh_failed")},
            )
        refreshed = self._tokens_from_response(body, tokens.client_id, now=self._clock(), previous=tokens)
        self._token_store.save(user_id, source_id, refreshed)
        return refreshed

    def logout(self, user_id: int, source_id: int) -> dict:
        with self._mutation_lock:
            self._state_store.discard(user_id, source_id)
            remote = False
            try:
                tokens = self._token_store.load(user_id, source_id)
                if tokens is not None and self._matches_region(tokens):
                    token = tokens.refresh_token or tokens.access_token
                    status, _, _ = self._send_form(
                        tokens.issuer + "/oauth2/revoke", {"token": token, "client_id": tokens.client_id},
                    )
                    remote = 200 <= status < 300
            except (AppError, OSError):
                # A failed remote revoke or unreadable record still permits local deletion.
                pass
            deleted = self._token_store.delete(user_id, source_id)
            return {"logged_out": deleted, "remote_revoked": remote}

@lru_cache(maxsize=1)
def get_coros_oauth_service() -> CorosOAuthService:
    """The Windows application has one listener and one OAuth coordinator."""
    return CorosOAuthService()


__all__ = [
    "AUTHORIZATION_ENDPOINT",
    "CALLBACK_PATH",
    "CorosAuthStatus",
    "CorosClientRegistry",
    "CorosOAuthError",
    "CorosOAuthService",
    "CorosTokenStore",
    "CorosTokens",
    "CompletedAuthorization",
    "REGISTERED_REDIRECT_URI",
    "REVOCATION_ENDPOINT",
    "SCOPES",
    "STATE_TTL_S",
    "TOKEN_ENDPOINT",
    "pkce_challenge",
]
