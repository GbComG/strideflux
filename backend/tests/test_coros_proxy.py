"""COROS 统一代理配置与错误路径定向测试（无真实网络）。"""

from __future__ import annotations

import urllib.error
import urllib.request

import pytest
from pydantic import ValidationError

from app.adapters import coros_mcp_client as mcp
from app.adapters.base import AdapterError, SourceConfig
from app.adapters.coros import CorosMCPAdapter
from app.core import network
from app.core import config as config_module
from app.core.config import Settings
from app.services import coros_oauth as oauth


class _Response:
    status = 200
    headers = {"Content-Type": "application/json"}

    def __init__(self, url: str, body: bytes = b'{"ok":true}') -> None:
        self._url = url
        self._body = body

    def geturl(self) -> str:
        return self._url

    def read(self, size: int = -1) -> bytes:
        return self._body if size == -1 else self._body[:size]

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *_args) -> None:
        return None


class _Opener:
    def __init__(self, *, error: BaseException | None = None) -> None:
        self.error = error
        self.requests: list[urllib.request.Request] = []

    def open(self, request, *, timeout):  # noqa: ANN001
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return _Response(request.full_url)


class _Settings:
    def __init__(self, proxy: str | None) -> None:
        self.RUNNERDATA_COROS_PROXY = proxy


def _proxy_mapping(handlers: tuple[object, ...]) -> dict:
    handler = handlers[0]
    assert isinstance(handler, urllib.request.ProxyHandler)
    return handler.proxies


def test_settings_validates_proxy_and_keeps_empty_as_direct(monkeypatch) -> None:
    monkeypatch.setenv("RUNNERDATA_COROS_PROXY", "http://127.0.0.1:7897")
    assert Settings(_env_file=None).RUNNERDATA_COROS_PROXY == "http://127.0.0.1:7897"

    monkeypatch.setenv("RUNNERDATA_COROS_PROXY", "  ")
    assert Settings(_env_file=None).RUNNERDATA_COROS_PROXY is None

    monkeypatch.setenv("RUNNERDATA_COROS_PROXY", "127.0.0.1:7897")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)

    monkeypatch.setenv("RUNNERDATA_COROS_PROXY", "http://127.0.0.1:7897/proxy")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_settings_falls_back_to_persisted_windows_user_env(monkeypatch) -> None:
    monkeypatch.delenv("RUNNERDATA_COROS_PROXY", raising=False)
    monkeypatch.setattr(
        config_module,
        "_windows_user_env",
        lambda name: "http://127.0.0.1:7897" if name == "RUNNERDATA_COROS_PROXY" else None,
    )
    assert Settings(_env_file=None).RUNNERDATA_COROS_PROXY == "http://127.0.0.1:7897"

    monkeypatch.setattr(config_module, "_windows_user_env", lambda _name: "  ")
    assert Settings(_env_file=None).RUNNERDATA_COROS_PROXY is None


def test_no_proxy_config_keeps_direct_and_ignores_environment_proxy(monkeypatch) -> None:
    monkeypatch.setattr(network, "get_settings", lambda: _Settings(None))
    monkeypatch.setenv("HTTP_PROXY", "http://env-proxy.example:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://env-proxy.example:3128")

    handlers: list[tuple[object, ...]] = []
    opener = _Opener()

    def fake_build(*parts):
        handlers.append(parts)
        return opener

    monkeypatch.setattr(network.urllib.request, "build_opener", fake_build)

    oauth._post_form(oauth.TOKEN_ENDPOINT, {"grant_type": "authorization_code"})
    assert _proxy_mapping(handlers[-1]) == {}

    request = urllib.request.Request(mcp.DEFAULT_MCP_URL, data=b"{}", method="POST")
    mcp._direct_open(request, timeout=5)
    assert _proxy_mapping(handlers[-1]) == {}


def test_oauth_and_mcp_use_same_configured_proxy(monkeypatch) -> None:
    proxy = "http://127.0.0.1:7897"
    monkeypatch.setattr(network, "get_settings", lambda: _Settings(proxy))

    handlers: list[tuple[object, ...]] = []
    opener = _Opener()

    def fake_build(*parts):
        handlers.append(parts)
        return opener

    monkeypatch.setattr(network.urllib.request, "build_opener", fake_build)

    oauth._post_form(oauth.TOKEN_ENDPOINT, {"grant_type": "refresh_token"})
    expected = {"http": proxy, "https": proxy}
    assert _proxy_mapping(handlers[-1]) == expected

    request = urllib.request.Request(mcp.DEFAULT_MCP_URL, data=b"{}", method="POST")
    mcp._direct_open(request, timeout=5)
    assert _proxy_mapping(handlers[-1]) == expected

    garmin = urllib.request.Request("http://127.0.0.1:8771/mcp", data=b"{}", method="POST")
    mcp._direct_open(garmin, timeout=5)
    assert _proxy_mapping(handlers[-1]) == {}


def test_oauth_proxy_unavailable_is_explicit_and_does_not_leak_code(monkeypatch) -> None:
    proxy = "http://127.0.0.1:7897"
    monkeypatch.setattr(network, "get_settings", lambda: _Settings(proxy))

    def fake_build(*_parts):
        return _Opener(error=urllib.error.URLError(ConnectionRefusedError(10061, "refused")))

    monkeypatch.setattr(network.urllib.request, "build_opener", fake_build)

    secret_code = "SECRET-AUTHORIZATION-CODE"
    with pytest.raises(oauth.CorosOAuthError) as excinfo:
        oauth._post_form(
            oauth.TOKEN_ENDPOINT,
            {"grant_type": "authorization_code", "code": secret_code},
        )
    err = excinfo.value
    assert err.code == "COROS_PROXY_UNAVAILABLE"
    assert err.status_code == 502
    assert proxy in err.detail["proxy"]
    assert "ConnectionRefusedError" in err.detail["transport_error"]
    assert secret_code not in str(err)


def test_mcp_proxy_unavailable_is_explicit_and_does_not_leak_token(monkeypatch) -> None:
    proxy = "http://127.0.0.1:7897"
    monkeypatch.setattr(network, "get_settings", lambda: _Settings(proxy))

    def fake_build(*_parts):
        return _Opener(error=urllib.error.URLError(ConnectionRefusedError(10061, "refused")))

    monkeypatch.setattr(network.urllib.request, "build_opener", fake_build)

    secret_token = "SECRET-ACCESS-TOKEN"
    with pytest.raises(AdapterError) as excinfo:
        mcp.raw_post(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            secret_token,
            None,
        )
    err = excinfo.value
    assert err.code == "COROS_PROXY_UNAVAILABLE"
    assert err.retryable is True
    assert proxy in str(err)
    assert secret_token not in str(err)


def test_proxy_auth_required_is_not_reported_as_success(monkeypatch) -> None:
    proxy = "http://127.0.0.1:7897"
    monkeypatch.setattr(network, "get_settings", lambda: _Settings(proxy))

    class AuthOpener:
        def open(self, request, *, timeout):  # noqa: ANN001
            raise urllib.error.HTTPError(
                request.full_url, 407, "proxy auth required", {}, None
            )

    monkeypatch.setattr(network.urllib.request, "build_opener", lambda *_p: AuthOpener())

    with pytest.raises(oauth.CorosOAuthError) as excinfo:
        oauth._post_form(oauth.TOKEN_ENDPOINT, {"grant_type": "refresh_token"})
    assert excinfo.value.code == "COROS_PROXY_UNAVAILABLE"


def test_adapter_does_not_report_proxy_failure_as_reachable(monkeypatch) -> None:
    from app.adapters import coros as adapter_module

    adapter = CorosMCPAdapter(token_provider=lambda: "TOKEN-SECRET")

    def fail_session(*_args, **_kwargs):
        raise AdapterError(
            "COROS 代理不可用：http://127.0.0.1:7897（ConnectionRefusedError）",
            code="COROS_PROXY_UNAVAILABLE",
            retryable=True,
        )

    monkeypatch.setattr(adapter_module.client, "start_session", fail_session)
    result = adapter.test_connection(SourceConfig(source_type="coros_mcp", data_source_id=2))
    assert result.reachable is False
    assert result.authenticated is False
    assert "COROS_PROXY_UNAVAILABLE" in result.message
    assert "TOKEN-SECRET" not in result.message
