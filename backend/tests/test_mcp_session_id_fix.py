"""R4-F1：MCP 会话头捕获回归（全部 Fake HTTP / SSE，不连接真实服务）。"""

from __future__ import annotations

import json
from email.message import Message

import pytest

from app.adapters import coros_mcp_client as client
from app.adapters.base import AdapterError
from app.adapters.garmin_mcp_client import GarminSession, make_t10_http

SESSION_ID = "fake-session-r4-f1"
INIT_RESULT = {
    "jsonrpc": "2.0",
    "id": 1,
    "result": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "serverInfo": {"name": "Fake Garmin", "version": "test"},
    },
}
TOOLS_RESULT = {
    "jsonrpc": "2.0",
    "id": 1,
    "result": {"tools": [{"name": "get_activities_by_date"}]},
}


def _json_bytes(payload: dict) -> bytes:
    return json.dumps(payload).encode("utf-8")


def _sse_bytes(payload: dict) -> bytes:
    return b"event: message\ndata: " + _json_bytes(payload) + b"\n\n"


def _http_message(*, session_id: str | None = SESSION_ID,
                  content_type: str = "text/event-stream") -> Message:
    headers = Message()
    headers["Content-Type"] = content_type
    if session_id is not None:
        # 故意使用不同大小写，验证不区分大小写的读取。
        headers["MCP-SESSION-ID"] = session_id
    return headers


class FakeRaw:
    """返回 HTTPMessage 响应头；记录每个请求实际携带的 session。"""

    def __init__(self, *, missing_session: bool = False, init_status: int = 200,
                 tools_list_status: int = 200) -> None:
        self.missing_session = missing_session
        self.init_status = init_status
        self.tools_list_status = tools_list_status
        self.calls: list[tuple[str, str | None]] = []

    def __call__(self, payload: dict, token: str | None, session_id: str | None,
                 *, url: str = "http://fake/mcp", timeout: int = 60):
        method = str(payload.get("method"))
        self.calls.append((method, session_id))
        if method == "initialize":
            if self.init_status != 200:
                return self.init_status, b"{}", _http_message(session_id=None,
                                                              content_type="application/json")
            return 200, _sse_bytes(INIT_RESULT), _http_message(
                session_id=None if self.missing_session else SESSION_ID
            )
        if method == "notifications/initialized":
            return 202, b"", _http_message(session_id=None, content_type="application/json")
        if method == "tools/list":
            return self.tools_list_status, _json_bytes(TOOLS_RESULT), _http_message(
                session_id=None, content_type="application/json"
            )
        return 200, _json_bytes({"jsonrpc": "2.0", "id": 1, "result": {}}), _http_message(
            session_id=None, content_type="application/json"
        )


def test_dict_header_is_read_case_insensitively() -> None:
    def fake_raw(payload, token, session_id):
        return 200, b"{}", {"content-type": "application/json",
                            "mcp-session-id": SESSION_ID}

    _, _, meta = client.mcp_post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                  None, None, raw=fake_raw)
    assert meta.session_id == SESSION_ID
    assert meta.content_type == "application/json"


def test_http_message_header_is_read_case_insensitively() -> None:
    def fake_raw(payload, token, session_id):
        return 200, b"{}", _http_message(content_type="application/json")

    _, _, meta = client.mcp_post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                  None, None, raw=fake_raw)
    assert meta.session_id == SESSION_ID
    assert meta.content_type == "application/json"


def test_missing_session_header_stays_none() -> None:
    def fake_raw(payload, token, session_id):
        return 200, b"{}", _http_message(session_id=None, content_type="application/json")

    _, _, meta = client.mcp_post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                  None, None, raw=fake_raw)
    assert meta.session_id is None


def test_sse_initialize_is_parsed_and_session_is_saved() -> None:
    fake = FakeRaw()
    session = GarminSession(http=make_t10_http("http://fake/mcp", raw=fake))

    assert session.ensure() == SESSION_ID
    assert session.initialize_count == 1
    assert fake.calls[0] == ("initialize", None)
    assert fake.calls[1] == ("notifications/initialized", SESSION_ID)


def test_tools_list_after_initialize_carries_session_id() -> None:
    fake = FakeRaw()
    session = GarminSession(http=make_t10_http("http://fake/mcp", raw=fake))

    tools, warnings = session.tools_list()

    assert tools and warnings == []
    assert fake.calls == [
        ("initialize", None),
        ("notifications/initialized", SESSION_ID),
        ("tools/list", SESSION_ID),
    ]
    assert session.initialize_count == 1


def test_missing_session_header_fails_closed() -> None:
    fake = FakeRaw(missing_session=True)
    session = GarminSession(http=make_t10_http("http://fake/mcp", raw=fake))

    with pytest.raises(AdapterError) as excinfo:
        session.ensure()
    assert excinfo.value.code == "SESSION_ID_MISSING"
    assert session.session_id is None
    assert session.initialized is False
    assert fake.calls == [("initialize", None)]


def test_initialize_401_maps_to_auth_required() -> None:
    fake = FakeRaw(init_status=401)
    session = GarminSession(http=make_t10_http("http://fake/mcp", raw=fake))

    with pytest.raises(AdapterError) as excinfo:
        session.ensure()
    assert excinfo.value.code == "AUTH_REQUIRED"
    assert session.session_id is None


def test_tools_list_404_is_reported() -> None:
    fake = FakeRaw(tools_list_status=404)
    session = GarminSession(http=make_t10_http("http://fake/mcp", raw=fake))

    with pytest.raises(AdapterError) as excinfo:
        session.tools_list()
    assert excinfo.value.code == "TOOLS_LIST_HTTP_404"


def test_session_loss_reinitializes_and_reports_if_reinitialize_fails() -> None:
    class LossThenFailure(FakeRaw):
        def __init__(self) -> None:
            super().__init__()
            self.init_count = 0

        def __call__(self, payload, token, session_id, **kwargs):
            if payload.get("method") == "initialize":
                self.init_count += 1
                self.calls.append(("initialize", session_id))
                if self.init_count > 1:
                    return 500, b"{}", _http_message(session_id=None, content_type="application/json")
                return 200, _sse_bytes(INIT_RESULT), _http_message()
            if payload.get("method") == "notifications/initialized":
                self.calls.append(("notifications/initialized", session_id))
                return 202, b"", _http_message(session_id=None, content_type="application/json")
            if payload.get("method") == "tools/call":
                self.calls.append(("tools/call", session_id))
                return 404, b"", _http_message(session_id=None, content_type="text/plain")
            return super().__call__(payload, token, session_id, **kwargs)

    fake = LossThenFailure()
    session = GarminSession(http=make_t10_http("http://fake/mcp", raw=fake))

    assert session.ensure() == SESSION_ID
    with pytest.raises(AdapterError) as excinfo:
        session.call_tool("get_activities_by_date", {}, guard=lambda: None)
    assert excinfo.value.code == "INITIALIZE_HTTP_500"
    assert session.session_id is None


def test_transport_timeout_is_not_swallowed() -> None:
    def fake_raw(payload, token, session_id):
        raise AdapterError("fake timeout", code="TRANSPORT_ERROR", retryable=True)

    session = GarminSession(http=make_t10_http("http://fake/mcp", raw=fake_raw))
    with pytest.raises(AdapterError) as excinfo:
        session.ensure()
    assert excinfo.value.code == "TRANSPORT_ERROR"
