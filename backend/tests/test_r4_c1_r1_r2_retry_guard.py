"""R4-C1-R1-R2：GarminSession 400/404 恢复门禁回归。

全部使用 Fake HTTP，不发起真实 Garmin/COROS 请求。
事件序列用于证明第二次 guard 发生在 initialize + initialized 通知之后，
并且紧邻第二次 tools/call。
"""

from __future__ import annotations

import pytest

from app.adapters import coros_mcp_client as transport
from app.adapters.base import AdapterError
from app.adapters.garmin_mcp_client import GarminSession

SESSION_ID = "fake-r4c1r2-session"


class GuardState:
    def __init__(self) -> None:
        self.allowed = True


class FakeHttp:
    def __init__(self, *, state: GuardState, first_status: int = 200,
                 retry_status: int = 200,
                 invalidate_on: str | None = None,
                 invalidate_after_first_tools: bool = False,
                 init_fail_on: int | None = None,
                 notify_fail_on: int | None = None) -> None:
        self.state = state
        self.first_status = first_status
        self.retry_status = retry_status
        self.invalidate_on = invalidate_on
        self.invalidate_after_first_tools = invalidate_after_first_tools
        self.init_fail_on = init_fail_on
        self.notify_fail_on = notify_fail_on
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
            if self.invalidate_on == "initialize" and self.init_count == 2:
                self.state.allowed = False
            status = 500 if self.init_fail_on == self.init_count else 200
            if status != 200:
                return status, {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "error": {"code": -32000, "message": "initialize failed"},
                }, transport.HttpMeta(status=status)
            return 200, {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "serverInfo": {"name": "Fake Garmin", "version": "test"},
                },
            }, transport.HttpMeta(status=200, session_id=SESSION_ID)

        if method == "notifications/initialized":
            self.notify_count += 1
            self.events.append("notifications_initialized")
            if self.invalidate_on == "notifications" and self.notify_count == 2:
                self.state.allowed = False
            status = 500 if self.notify_fail_on == self.notify_count else 202
            return status, {}, transport.HttpMeta(status=status, session_id=SESSION_ID)

        if method == "tools/call":
            self.tools_count += 1
            if self.tools_count == 1:
                self.events.append("tools_call_first")
                if self.invalidate_after_first_tools:
                    self.state.allowed = False
                return self.first_status, {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "error": {"code": -32000, "message": "session expired"},
                }, transport.HttpMeta(status=self.first_status)
            self.events.append("tools_call_retry")
            return self.retry_status, {
                "jsonrpc": "2.0",
                "id": 3,
                "result": {"ok": True},
            }, transport.HttpMeta(status=self.retry_status)

        raise AssertionError(f"unexpected method: {method}")


def _guard(state: GuardState, events: list[str]):
    calls = 0

    def guard() -> None:
        nonlocal calls
        calls += 1
        label = {
            1: "guard_before_first_call",
            2: "guard_after_first_handshake",
            3: "guard_before_recovery",
            4: "guard_before_retry",
        }.get(calls, f"guard_extra_{calls}")
        events.append(label)
        if not state.allowed:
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


@pytest.mark.parametrize("first_status", [400, 404])
def test_recovery_success_and_event_order(first_status: int) -> None:
    state = GuardState()
    http = FakeHttp(state=state, first_status=first_status)
    session = _make_session(http)
    guard = _guard(state, http.events)

    body, meta = session.call_tool("get_activities_by_date", {}, guard=guard)

    assert meta.status == 200
    assert body["result"] == {"ok": True}
    assert http.tools_count == 2
    assert http.init_count == 2
    assert http.notify_count == 2
    assert http.events == [
        "guard_before_first_call",
        "initialize",
        "notifications_initialized",
        "guard_after_first_handshake",
        "tools_call_first",
        "guard_before_recovery",
        "reset",
        "initialize",
        "notifications_initialized",
        "guard_before_retry",
        "tools_call_retry",
    ]
    assert http.events[http.events.index("notifications_initialized", 4):
                      http.events.index("guard_before_retry") + 1] == [
        "notifications_initialized",
        "guard_before_retry",
    ]
    assert http.events[-2:] == ["guard_before_retry", "tools_call_retry"]
    assert http.events.count("guard_after_first_handshake") == 1


@pytest.mark.parametrize("first_status", [400, 404])
def test_recovery_initialize_invalidates_guard_blocks_retry(first_status: int) -> None:
    state = GuardState()
    http = FakeHttp(state=state, first_status=first_status,
                    invalidate_on="initialize")
    session = _make_session(http)
    guard = _guard(state, http.events)

    with pytest.raises(AdapterError) as excinfo:
        session.call_tool("get_activities_by_date", {}, guard=guard)

    assert excinfo.value.code == "GUARD_REJECTED"
    assert http.tools_count == 1
    assert "tools_call_retry" not in http.events
    assert http.events[-3:] == [
        "initialize",
        "notifications_initialized",
        "guard_before_retry",
    ]


@pytest.mark.parametrize("first_status", [400, 404])
def test_recovery_notification_invalidates_guard_blocks_retry(first_status: int) -> None:
    state = GuardState()
    http = FakeHttp(state=state, first_status=first_status,
                    invalidate_on="notifications")
    session = _make_session(http)
    guard = _guard(state, http.events)

    with pytest.raises(AdapterError) as excinfo:
        session.call_tool("get_activities_by_date", {}, guard=guard)

    assert excinfo.value.code == "GUARD_REJECTED"
    assert http.tools_count == 1
    assert "tools_call_retry" not in http.events
    assert http.events[-2:] == ["notifications_initialized", "guard_before_retry"]


@pytest.mark.parametrize("first_status", [400, 404])
def test_recovery_initialize_http_failure_blocks_retry(first_status: int) -> None:
    state = GuardState()
    http = FakeHttp(state=state, first_status=first_status, init_fail_on=2)
    session = _make_session(http)

    with pytest.raises(AdapterError) as excinfo:
        session.call_tool("get_activities_by_date", {}, guard=_guard(state, http.events))

    assert excinfo.value.code == "INITIALIZE_HTTP_500"
    assert http.tools_count == 1
    assert "tools_call_retry" not in http.events
    assert "guard_before_retry" not in http.events
    assert http.events[-2:] == ["reset", "initialize"]


@pytest.mark.parametrize("first_status", [400, 404])
def test_recovery_notification_http_failure_blocks_retry(first_status: int) -> None:
    state = GuardState()
    http = FakeHttp(state=state, first_status=first_status, notify_fail_on=2)
    session = _make_session(http)

    with pytest.raises(AdapterError) as excinfo:
        session.call_tool("get_activities_by_date", {}, guard=_guard(state, http.events))

    assert excinfo.value.code == "INITIALIZED_HTTP_500"
    assert http.tools_count == 1
    assert "tools_call_retry" not in http.events
    assert "guard_before_retry" not in http.events
    assert http.events[-2:] == ["initialize", "notifications_initialized"]


def test_first_guard_invalid_blocks_before_network() -> None:
    state = GuardState()
    state.allowed = False
    http = FakeHttp(state=state)
    session = _make_session(http)

    with pytest.raises(AdapterError) as excinfo:
        session.call_tool("get_activities_by_date", {}, guard=_guard(state, http.events))

    assert excinfo.value.code == "GUARD_REJECTED"
    assert http.events == ["guard_before_first_call"]
    assert http.init_count == 0
    assert http.tools_count == 0


def test_missing_guard_fails_closed_without_requests() -> None:
    state = GuardState()
    http = FakeHttp(state=state)
    session = _make_session(http)

    with pytest.raises(AdapterError) as excinfo:
        session.call_tool("get_activities_by_date", {})

    assert excinfo.value.code == "GUARD_MISSING"
    assert http.events == []
    assert http.init_count == 0
    assert http.tools_count == 0


def test_recovery_pre_guard_failure_blocks_reset_and_retry() -> None:
    state = GuardState()
    http = FakeHttp(state=state, first_status=400,
                    invalidate_after_first_tools=True)
    session = _make_session(http)

    with pytest.raises(AdapterError) as excinfo:
        session.call_tool("get_activities_by_date", {}, guard=_guard(state, http.events))

    assert excinfo.value.code == "GUARD_REJECTED"
    assert http.tools_count == 1
    assert "reset" not in http.events
    assert http.events[-1] == "guard_before_recovery"


def test_other_http_error_does_not_retry() -> None:
    state = GuardState()
    http = FakeHttp(state=state, first_status=500)
    session = _make_session(http)

    body, meta = session.call_tool("get_activities_by_date", {}, guard=_guard(state, http.events))

    assert meta.status == 500
    assert http.tools_count == 1
    assert "reset" not in http.events
    assert http.events == [
        "guard_before_first_call",
        "initialize",
        "notifications_initialized",
        "guard_after_first_handshake",
        "tools_call_first",
    ]
