"""Garmin 活动与 T10 共用 SSE 读取和回环授权边界。"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

import pytest

from app.adapters import coros_mcp_client as transport
from app.adapters.base import AdapterError
from app.adapters.garmin_mcp_client import make_http, make_t10_http, t10_raw_post


class FakeResponse:
    def __init__(self, body: bytes, *, content_type: str = "application/json",
                 status: int = 200) -> None:
        self._body = body
        self.status = status
        self.headers = {"Content-Type": content_type, "Mcp-Session-Id": "s"}
        self.read_calls = 0
        self.readline_calls = 0
        self._offset = 0
        self._url = ""

    def geturl(self) -> str:
        return self._url

    def read(self) -> bytes:
        self.read_calls += 1
        return self._body

    def readline(self, size: int = -1) -> bytes:
        self.readline_calls += 1
        if self._offset >= len(self._body):
            return b""
        end = self._body.find(b"\n", self._offset)
        if end < 0:
            end = len(self._body)
        stop = end + 1 if size < 0 else min(end + 1, self._offset + size)
        line = self._body[self._offset:stop]
        self._offset = stop
        return line

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _jsonrpc(text: str) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": 1,
                       "result": {"content": [{"type": "text", "text": text}]}}).encode()


def _patch_open(monkeypatch, response):
    """把 Fake 响应注入现用的直接连接接口。

    产品传输走 ``coros_mcp_client._direct_open``（禁用环境代理、拒绝重定向的
    自建 opener），不是 ``urllib.request.urlopen``；因此必须在这一层打桩，
    才能保证测试既不打真实回环网络，又覆盖真实的请求构造与响应解析路径。
    """
    def open_(request, *, timeout):
        response._url = request.full_url
        return response

    monkeypatch.setattr(transport, "_direct_open", open_)
    return response


_GARMIN_URL = "http://127.0.0.1:8771/mcp"
_SYNTHETIC_PARAMS = {"name": "get_training_status", "arguments": {"date": "2026-11-26"}}
_SYNTHETIC_CALL = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": _SYNTHETIC_PARAMS}


def _approved_send(send):
    # Exercise the wire guard together with existing response/transport assertions.
    with transport._owner_approved_call(_GARMIN_URL, _SYNTHETIC_PARAMS):
        return send(_SYNTHETIC_CALL, None, None)


@pytest.mark.parametrize("factory", [make_http, make_t10_http])
def test_garmin_wire_requires_owner_approval_for_business_calls(monkeypatch, factory):
    monkeypatch.setattr(transport, "_direct_open", lambda *_a, **_kw: pytest.fail("Unapproved network call"))
    with pytest.raises(AdapterError) as error:
        factory(_GARMIN_URL)(_SYNTHETIC_CALL, None, None)
    assert error.value.code == "OWNER_APPROVAL_REQUIRED"


def test_wire_permission_consumes_exact_endpoint_tool_and_arguments_once(monkeypatch):
    response = _patch_open(monkeypatch, FakeResponse(_jsonrpc("ok")))
    with transport._owner_approved_call(_GARMIN_URL, _SYNTHETIC_PARAMS):
        for endpoint,params in [
            ("http://127.0.0.1:8772/mcp", _SYNTHETIC_PARAMS),
            (_GARMIN_URL, {"name": "get_devices", "arguments": {}}),
            (_GARMIN_URL, {"name": "get_training_status", "arguments": {"date": "2026-11-25"}}),
        ]:
            with pytest.raises(AdapterError) as reject:
                make_http(endpoint)({**_SYNTHETIC_CALL, "params": params}, None, None)
            assert reject.value.code == "OWNER_APPROVAL_REQUIRED"
        status, _, _ = make_http(_GARMIN_URL)(_SYNTHETIC_CALL, None, None)
        assert status == 200
        with pytest.raises(AdapterError) as replay:
            make_http(_GARMIN_URL)(_SYNTHETIC_CALL, None, None)
        assert replay.value.code == "OWNER_APPROVAL_REQUIRED"
    assert response.read_calls == 1


def test_default_activity_path_reads_whole_json(monkeypatch):
    response = FakeResponse(_jsonrpc("ok"))
    _patch_open(monkeypatch, response)
    status, body, meta = make_http("http://127.0.0.1:8771/mcp")(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize"}, None, None
    )
    assert status == 200
    assert body["result"]["content"][0]["text"] == "ok"
    assert response.read_calls == 1
    assert response.readline_calls == 0


def test_default_activity_path_reads_first_sse_event_without_waiting_for_eof(monkeypatch):
    raw = b"event: message\ndata: {\"a\": 1}\n\nevent: message\ndata: {\"a\": 2}\n\n"
    response = FakeResponse(raw, content_type="text/event-stream")
    _patch_open(monkeypatch, response)
    _, body, meta = _approved_send(make_http(_GARMIN_URL))
    assert body == {"a": 1}
    assert response.read_calls == 0
    assert response.readline_calls == 2
    assert meta.content_type == "text/event-stream"


def test_t10_path_reads_only_first_sse_event(monkeypatch):
    raw = (b"event: message\n"
           b"data: {\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{\"a\":1}}\n\n"
           b"data: {\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{\"a\":2}}\n\n")
    response = FakeResponse(raw, content_type="text/event-stream")
    _patch_open(monkeypatch, response)
    _, body, meta = _approved_send(make_t10_http(_GARMIN_URL))
    assert body["result"] == {"a": 1}
    assert response.read_calls == 0
    assert response.readline_calls == 2  # event 行 + 首个 data 行


def test_t10_empty_sse_is_structured_error(monkeypatch):
    response = FakeResponse(b"", content_type="text/event-stream")
    _patch_open(monkeypatch, response)
    _, body, _ = _approved_send(make_t10_http(_GARMIN_URL))
    assert body == {"error": "sse_parse_failed"}


def test_t10_invalid_json_is_structured_error(monkeypatch):
    response = FakeResponse(b"data: not-json\n\n", content_type="text/event-stream")
    _patch_open(monkeypatch, response)
    _, body, _ = _approved_send(make_t10_http(_GARMIN_URL))
    assert body == {"error": "sse_parse_failed"}


@pytest.mark.parametrize("raw,expected", [
    (b"[]", {"error": "non_object_response"}),
    (b"{bad", {"error": "non_json_response"}),
])
def test_t10_unknown_json_structure_is_fail_closed(monkeypatch, raw, expected):
    response = FakeResponse(raw)
    _patch_open(monkeypatch, response)
    _, body, _ = _approved_send(make_t10_http(_GARMIN_URL))
    assert body == expected


def test_t10_mcp_error_response_is_visible_to_upper_layer(monkeypatch):
    raw = json.dumps({"jsonrpc": "2.0", "id": 1,
                      "error": {"code": -32000, "message": "denied"}}).encode()
    response = FakeResponse(raw)
    _patch_open(monkeypatch, response)
    _, body, _ = _approved_send(make_t10_http(_GARMIN_URL))
    assert body["error"]["code"] == -32000


def test_t10_http_error_returns_status_and_body(monkeypatch):
    def raise_http(request, *, timeout):
        raise urllib.error.HTTPError("http://127.0.0.1:8771/mcp", 500, "boom", {},
                                     io.BytesIO(b"server error"))
    monkeypatch.setattr(transport, "_direct_open", raise_http)
    with transport._owner_approved_call(_GARMIN_URL, _SYNTHETIC_PARAMS):
        status, raw, _ = t10_raw_post(_SYNTHETIC_CALL, None, None, url=_GARMIN_URL)
    assert status == 500
    assert raw == b"server error"


def test_t10_timeout_is_transport_error(monkeypatch):
    def raise_timeout(request, *, timeout):
        raise TimeoutError("slow")
    monkeypatch.setattr(transport, "_direct_open", raise_timeout)
    with transport._owner_approved_call(_GARMIN_URL, _SYNTHETIC_PARAMS), pytest.raises(AdapterError) as excinfo:
        t10_raw_post(_SYNTHETIC_CALL, None, None, url=_GARMIN_URL)
    assert excinfo.value.code == "TRANSPORT_ERROR"


@pytest.mark.parametrize("factory", [make_http, make_t10_http])
def test_garmin_transport_refuses_external_endpoint(monkeypatch, factory):
    """默认传输只允许回环；外部端点必须在发送前被拒绝，绝不发起 HTTP。"""
    monkeypatch.setattr(transport, "_direct_open", lambda *_args, **_kwargs: pytest.fail("HTTP reached"))
    send = factory("https://external.invalid/mcp")
    with pytest.raises(AdapterError) as excinfo:
        send({"method": "tools/call"}, None, None)
    assert excinfo.value.code == "MCP_ENDPOINT_MISMATCH"
