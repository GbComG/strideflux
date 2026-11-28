"""R4 首次握手门禁专项测试。

全部使用 Fake HTTP；核心断言是安全状态失效时 tools/call 的 Fake 请求数。
"""

from __future__ import annotations

import pytest

from app.adapters import coros_mcp_client as transport
from app.adapters.base import AdapterError
from app.adapters.garmin_mcp_client import GarminSession

SESSION_ID = "fake-first-handshake-session"


class State:
    def __init__(self) -> None:
        self.allowed = True


class FakeHttp:
    def __init__(self, *, state: State, init_status: int = 200,
                 notify_status: int = 202, session_id: str | None = SESSION_ID,
                 invalidate_on: str | None = None,
                 invalidate_on_call: int | None = None,
                 first_tools_status: int = 200,
                 fail_on_guard: int | None = None) -> None:
        self.state = state
        self.init_status = init_status
        self.notify_status = notify_status
        self.session_id = session_id
        self.invalidate_on = invalidate_on
        self.invalidate_on_call = invalidate_on_call
        self.first_tools_status = first_tools_status
        self.fail_on_guard = fail_on_guard
        self.events: list[str] = []
        self.init_count = 0
        self.notify_count = 0
        self.tools_count = 0

    def __call__(self, payload: dict, token: str | None,
                 session_id: str | None) -> tuple[int, dict, transport.HttpMeta]:
        method = payload.get("method")
        if method == "initialize":
            self.init_count += 1
            self.events.append("initialize")
            if (self.invalidate_on == "initialize"
                    and (self.invalidate_on_call is None
                         or self.invalidate_on_call == self.init_count)):
                self.state.allowed = False
            if self.init_status != 200:
                return self.init_status, {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "error": {"code": -32000, "message": "initialize failed"},
                }, transport.HttpMeta(status=self.init_status)
            return 200, {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "serverInfo": {"name": "Fake Garmin", "version": "test"},
                },
            }, transport.HttpMeta(status=200, session_id=self.session_id)

        if method == "notifications/initialized":
            self.notify_count += 1
            self.events.append("notifications_initialized")
            if (self.invalidate_on == "notifications"
                    and (self.invalidate_on_call is None
                         or self.invalidate_on_call == self.notify_count)):
                self.state.allowed = False
            status = self.notify_status
            return status, {}, transport.HttpMeta(status=status, session_id=self.session_id)

        if method == "tools/call":
            self.tools_count += 1
            self.events.append("tools_call")
            status = self.first_tools_status if self.tools_count == 1 else 200
            if status in (400, 404):
                return status, {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "error": {"code": -32000, "message": "session expired"},
                }, transport.HttpMeta(status=status)
            return status, {
                "jsonrpc": "2.0",
                "id": 2,
                "result": {"ok": True},
            }, transport.HttpMeta(status=status)

        raise AssertionError(f"unexpected method: {method}")


def _guard(state: State, http: FakeHttp):
    calls = 0

    def guard() -> None:
        nonlocal calls
        calls += 1
        label = {
            1: "guard_before_first_handshake",
            2: "guard_after_first_handshake",
            3: "guard_before_recovery",
            4: "guard_after_recovery_handshake",
        }.get(calls, f"guard_extra_{calls}")
        http.events.append(label)
        if state.allowed is False or http.fail_on_guard == calls:
            raise AdapterError("安全验证状态已失效", code="GUARD_REJECTED")

    return guard


def _make_session(http: FakeHttp) -> GarminSession:
    session = GarminSession(http=http)
    original_reset = session.reset

    def reset() -> None:
        http.events.append("reset")
        original_reset()

    session.reset = reset  # type: ignore[method-assign]
    return session


def test_first_handshake_normal_guard_twice_and_one_tool_call() -> None:
    state = State()
    http = FakeHttp(state=state)
    session = _make_session(http)

    body, meta = session.call_tool("get_activities_by_date", {}, guard=_guard(state, http))

    assert body["result"] == {"ok": True}
    assert meta.status == 200
    assert http.events == [
        "guard_before_first_handshake",
        "initialize",
        "notifications_initialized",
        "guard_after_first_handshake",
        "tools_call",
    ]
    assert http.tools_count == 1


def test_first_initialize_invalidates_guard_blocks_tools_call() -> None:
    state = State()
    http = FakeHttp(state=state, invalidate_on="initialize")
    session = _make_session(http)

    with pytest.raises(AdapterError) as excinfo:
        session.call_tool("get_activities_by_date", {}, guard=_guard(state, http))

    assert excinfo.value.code == "GUARD_REJECTED"
    assert http.tools_count == 0
    assert http.events == [
        "guard_before_first_handshake",
        "initialize",
        "notifications_initialized",
        "guard_after_first_handshake",
    ]


def test_first_notification_invalidates_guard_blocks_tools_call() -> None:
    state = State()
    http = FakeHttp(state=state, invalidate_on="notifications")
    session = _make_session(http)

    with pytest.raises(AdapterError) as excinfo:
        session.call_tool("get_activities_by_date", {}, guard=_guard(state, http))

    assert excinfo.value.code == "GUARD_REJECTED"
    assert http.tools_count == 0
    assert http.events[-2:] == [
        "notifications_initialized",
        "guard_after_first_handshake",
    ]


def test_first_initialize_failure_blocks_tools_call() -> None:
    state = State()
    http = FakeHttp(state=state, init_status=500)
    session = _make_session(http)

    with pytest.raises(AdapterError) as excinfo:
        session.call_tool("get_activities_by_date", {}, guard=_guard(state, http))

    assert excinfo.value.code == "INITIALIZE_HTTP_500"
    assert http.tools_count == 0
    assert http.events == ["guard_before_first_handshake", "initialize"]


def test_session_id_missing_blocks_tools_call() -> None:
    state = State()
    http = FakeHttp(state=state, session_id=None)
    session = _make_session(http)

    with pytest.raises(AdapterError) as excinfo:
        session.call_tool("get_activities_by_date", {}, guard=_guard(state, http))

    assert excinfo.value.code == "SESSION_ID_MISSING"
    assert http.tools_count == 0
    assert http.events == ["guard_before_first_handshake", "initialize"]


def test_missing_guard_blocks_all_requests() -> None:
    state = State()
    http = FakeHttp(state=state)
    session = _make_session(http)

    with pytest.raises(AdapterError) as excinfo:
        session.call_tool("get_activities_by_date", {})

    assert excinfo.value.code == "GUARD_MISSING"
    assert http.events == []
    assert http.init_count == 0
    assert http.tools_count == 0


def test_post_handshake_guard_failure_blocks_tools_call() -> None:
    state = State()
    http = FakeHttp(state=state, fail_on_guard=2)
    session = _make_session(http)

    with pytest.raises(AdapterError) as excinfo:
        session.call_tool("get_activities_by_date", {}, guard=_guard(state, http))

    assert excinfo.value.code == "GUARD_REJECTED"
    assert http.tools_count == 0
    assert http.events[-2:] == [
        "notifications_initialized",
        "guard_after_first_handshake",
    ]


@pytest.mark.parametrize("first_status", [400, 404])
def test_recovery_path_still_uses_four_guards_and_two_tools_calls(first_status: int) -> None:
    state = State()
    http = FakeHttp(state=state, first_tools_status=first_status)
    session = _make_session(http)

    body, meta = session.call_tool("get_activities_by_date", {}, guard=_guard(state, http))

    assert body["result"] == {"ok": True}
    assert meta.status == 200
    assert http.events == [
        "guard_before_first_handshake",
        "initialize",
        "notifications_initialized",
        "guard_after_first_handshake",
        "tools_call",
        "guard_before_recovery",
        "reset",
        "initialize",
        "notifications_initialized",
        "guard_after_recovery_handshake",
        "tools_call",
    ]
    assert http.tools_count == 2


@pytest.mark.parametrize("invalidate_on", ["initialize", "notifications"])
def test_recovery_handshake_invalidation_blocks_retry(invalidate_on: str) -> None:
    state = State()
    http = FakeHttp(state=state, first_tools_status=400,
                    invalidate_on=invalidate_on, invalidate_on_call=2)
    session = _make_session(http)

    with pytest.raises(AdapterError) as excinfo:
        session.call_tool("get_activities_by_date", {}, guard=_guard(state, http))

    assert excinfo.value.code == "GUARD_REJECTED"
    assert http.tools_count == 1
    assert http.events.count("tools_call") == 1
    assert http.events[-1] == "guard_after_recovery_handshake"
