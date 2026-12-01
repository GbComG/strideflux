"""Deterministic arbitration between cancellation and the MCP wire entry.

Every case here is driven by explicit ``Event``/``Barrier`` gates instead of sleeps:
the test holds one side of the race at a named boundary, asserts the observable state
there, then releases the other side and asserts what actually reached the mock
transport. The two providers share the fixture that already drives the real desktop
API, approval routes and persistence.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from threading import Barrier, Event
from time import sleep

import pytest

from fastapi.testclient import TestClient

from app.adapters import coros_mcp_client as transport
from app.desktop import local_application
from app.services import sync as sync_service
from app.services.mcp_owner_approval import (
    ApprovalStopped,
    OwnerFlow,
    ProposedRead,
    canonical,
)
from tests.test_mcp_owner_approval import (
    BINDING,
    ORIGIN,
    WINDOW,
    decision,
    harness,
    pending,
    rows,
    start,
)


DESCRIPTOR_SCHEMA = canonical({"type": "object", "properties": {}})


def approved_flow(provider: str = "garmin", tool: str = "get_sleep_data") -> OwnerFlow:
    """A flow that has been approved by its owner, without any transport involvement."""
    flow = OwnerFlow(1, 1, provider, "health")
    flow.audit = lambda *args: None
    read = ProposedRead(provider, tool, "http://127.0.0.1:8771/mcp", DESCRIPTOR_SCHEMA,
                        canonical({}), "sleep")
    with ThreadPoolExecutor(1) as pool:
        grant = pool.submit(flow.request, read)
        challenge = wait_challenge(flow)
        flow.decide(challenge["id"], "approve", {key: challenge[key] for key in BINDING})
        grant.result(8)
    return flow


def wait_challenge(flow: OwnerFlow) -> dict:
    for _ in range(400):
        challenge = flow.snapshot()["challenge"]
        if challenge:
            return challenge
        sleep(.01)
    raise AssertionError("flow never asked for approval")


def snapshot(flow: OwnerFlow) -> dict:
    view = flow.snapshot()
    view.pop("state")
    return view


def accepted():
    return ("synthetic-response", None)


def test_cancel_first_leaves_no_wire_entry():
    flow = approved_flow()
    entered = []

    with flow.dispatch():
        assert flow.cancel() is True
        with pytest.raises(ApprovalStopped):
            flow.enter_transport(lambda _accept: entered.append("wire") or accepted())

    assert entered == [] and snapshot(flow) == {"challenge": None, "request_in_flight": False,
                                                "dispatched_reads": 0}
    flow.finish("cancelled")


def test_entry_first_is_counted_before_cancel_acknowledges():
    """The entry holds the admission lock; cancellation must see the read as sent."""
    flow = approved_flow()
    entered, release = Event(), Event()
    observed = {}

    def enter(accept):
        accept()
        entered.set()
        assert release.wait(10)
        return accepted()

    def dispatch():
        with flow.dispatch():
            observed["opened"] = flow.enter_transport(enter)
            assert release.wait(10)

    with ThreadPoolExecutor(1) as pool:
        work = pool.submit(dispatch)
        assert entered.wait(20)
        observed["ack"] = flow.cancel()
        observed["at_ack"] = snapshot(flow)
        release.set()
        work.result(10)
    assert observed["ack"] is True and observed["opened"] == accepted()
    assert observed["at_ack"] == {"challenge": None, "request_in_flight": True,
                                  "dispatched_reads": 1}
    assert snapshot(flow)["dispatched_reads"] == 1
    flow.finish("cancelled")


def test_cancel_and_entry_race_linearizes():
    """Both threads start at one barrier; whichever wins, the ledger stays consistent."""
    flow = approved_flow()
    barrier = Barrier(2)
    entered = []
    result = {}

    def enter(accept):
        accept()
        entered.append("wire")
        return accepted()

    def dispatch():
        barrier.wait(8)
        try:
            with flow.dispatch():
                flow.enter_transport(enter)
        except ApprovalStopped:
            result["stopped"] = True

    def cancel():
        barrier.wait(8)
        result["ack"] = flow.cancel()

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(dispatch)
        second = pool.submit(cancel)
        first.result(10)
        second.result(10)

    assert result["ack"] is True
    assert len(entered) == snapshot(flow)["dispatched_reads"] in (0, 1)
    assert result.get("stopped") is (len(entered) == 0)
    flow.finish("cancelled")


def test_second_entry_is_rejected_while_the_first_is_on_the_wire():
    flow = approved_flow()
    entered, release = Event(), Event()
    rejected = []

    def enter(accept):
        accept()
        entered.set()
        assert release.wait(10)
        return accepted()

    def dispatch():
        with flow.dispatch():
            flow.enter_transport(enter)
            assert release.wait(10)

    with ThreadPoolExecutor(2) as pool:
        work = pool.submit(dispatch)
        assert entered.wait(20)
        try:
            with flow.dispatch():
                flow.enter_transport(enter)
        except Exception as exc:  # noqa: BLE001 - the code is the contract
            rejected.append(getattr(exc, "code", type(exc).__name__))
        release.set()
        work.result(10)

    assert rejected == ["OWNER_APPROVAL_REQUIRED"]
    assert snapshot(flow)["dispatched_reads"] == 1
    flow.finish("succeeded")


@pytest.fixture
def finished(monkeypatch):
    seen = []
    original = OwnerFlow.finish

    def observe(self, status):
        original(self, status)
        seen.append(self.snapshot())

    monkeypatch.setattr(OwnerFlow, "finish", observe)
    return seen


def cancel(client, route):
    assert client.delete(route).status_code == 204
    status = client.get(route)
    return status.json() if status.status_code == 200 else None


def test_cancel_before_approval_writes_nothing(harness, db, finished):
    client, route, model = harness
    with ThreadPoolExecutor(1) as pool:
        flow_route, work = start(client, route, pool)
        pending(client, flow_route)
        view = cancel(client, flow_route)
        assert view["state"] == "CANCELLING" and view["dispatched_reads"] == 0
        job = work.result(30).json()

    assert (job["status"], job["mcp_dispatched_reads"], len(model["calls"])) == ("cancelled", 0, 0)
    assert finished[-1] == {"state": "CANCELLED", "challenge": None,
                            "request_in_flight": False, "dispatched_reads": 0}
    assert rows(db) == 0


def test_cancel_after_approval_before_wire_entry(harness, db, monkeypatch, finished):
    """Cancel while the read holds its lease but has not reached the transport."""
    client, route, model = harness
    reached, release = Event(), Event()
    original = OwnerFlow.dispatch

    @contextmanager
    def pause(flow):
        with original(flow):
            reached.set()
            assert release.wait(10)
            yield

    monkeypatch.setattr(OwnerFlow, "dispatch", pause)
    with ThreadPoolExecutor(2) as pool:
        flow_route, work = start(client, route, pool)
        try:
            challenge = pending(client, flow_route)
            assert decision(client, flow_route, challenge).status_code == 200
            assert reached.wait(8)
            view = cancel(client, flow_route)
            assert view == {"state": "CANCELLING", "challenge": None,
                            "request_in_flight": False, "dispatched_reads": 0}
            assert decision(client, flow_route, challenge).status_code == 409
        finally:
            release.set()
        job = work.result(30).json()

    assert (job["status"], job["mcp_dispatched_reads"], len(model["calls"])) == ("cancelled", 0, 0)
    assert finished[-1]["dispatched_reads"] == 0 and not finished[-1]["request_in_flight"]
    assert rows(db) == 0


def test_cancel_while_the_wire_entry_is_crossing(harness, db, monkeypatch, finished):
    """The entry already holds the admission lock: the read is counted and kept."""
    client, route, model = harness
    entered, release = Event(), Event()
    reply = transport._open_http

    def crossing(request, *, timeout):
        payload = json.loads(request.data)
        response = reply(request, timeout=timeout)
        if payload["method"] == "tools/call":
            entered.set()
            assert release.wait(10)
        return response

    monkeypatch.setattr(transport, "_open_http", crossing)
    with ThreadPoolExecutor(2) as pool:
        flow_route, work = start(client, route, pool)
        try:
            challenge = pending(client, flow_route)
            assert decision(client, flow_route, challenge).status_code == 200
            assert entered.wait(20)
            view = cancel(client, flow_route)
            assert view == {"state": "CANCELLING", "challenge": None,
                            "request_in_flight": True, "dispatched_reads": 1}
            assert not work.done() and decision(client, flow_route, challenge).status_code == 409
        finally:
            release.set()
        job = work.result(30).json()

    assert (job["status"], job["mcp_dispatched_reads"], len(model["calls"])) == ("cancelled", 1, 1)
    assert finished[-1]["dispatched_reads"] == 1 and not finished[-1]["request_in_flight"]
    assert rows(db) == 0


@pytest.mark.parametrize("completed", [1, 2])
def test_cancel_between_tools_stops_every_later_tool(harness, db, finished, completed):
    client, route, model = harness
    with ThreadPoolExecutor(1) as pool:
        flow_route, work = start(client, route, pool)
        grant = None
        for name in model["tools"][:completed]:
            challenge = pending(client, flow_route, grant)
            assert challenge["tool"] == name
            assert decision(client, flow_route, challenge).status_code == 200
            grant = challenge["id"]
        next_tool = pending(client, flow_route, grant)
        assert next_tool["tool"] == model["tools"][completed]
        view = cancel(client, flow_route)
        assert view["dispatched_reads"] == completed
        # 取消后，下一个工具的确认**必须**被拒绝，但具体状态码取决于时序：
        #   * 409 = 流程还活着，确认被判为失效（MCP_APPROVAL_MISMATCH）
        #   * 404 = worker 已收尾、流程从注册表释放（"同步确认请求已结束或不存在"）
        # 两者都是"拒绝"，都不是 200。原先只钉 409 等于让用例依赖调度顺序：
        # 本地 race 赢了就 409，CI 上 race 输了就 404 变红（2026-12-01 v1.5.1 CI 事故）。
        decide_status = decision(client, flow_route, next_tool).status_code
        assert decide_status in (409, 404), f"取消后仍受理了确认：HTTP {decide_status}"
        job = work.result(30).json()

    assert (job["status"], job["mcp_dispatched_reads"]) == ("cancelled", completed)
    assert [call["name"] for call in model["calls"]] == model["tools"][:completed]
    assert finished[-1]["dispatched_reads"] == completed
    assert rows(db) == 0


def test_cancel_and_retry_do_not_share_a_read(harness, db, monkeypatch, finished):
    client, route, model = harness
    entered, release = Event(), Event()
    reply = transport._open_http

    def crossing(request, *, timeout):
        payload = json.loads(request.data)
        response = reply(request, timeout=timeout)
        if payload["method"] == "tools/call":
            entered.set()
            assert release.wait(10)
        return response

    monkeypatch.setattr(transport, "_open_http", crossing)
    with ThreadPoolExecutor(3) as pool:
        flow_route, work = start(client, route, pool)
        try:
            challenge = pending(client, flow_route)
            assert decision(client, flow_route, challenge).status_code == 200
            assert entered.wait(20)
            retry_route, retry = start(client, route, pool)
            assert retry.result(8).status_code == 409
            view = cancel(client, flow_route)
            assert view["dispatched_reads"] == 1
        finally:
            release.set()
        job = work.result(30).json()

    assert (job["status"], len(model["calls"])) == ("cancelled", 1)
    assert finished[-1]["dispatched_reads"] == 1
    assert rows(db) == 0


def test_cancelled_job_does_not_dispatch_after_the_final_state(harness, db, finished):
    client, route, model = harness
    with ThreadPoolExecutor(1) as pool:
        flow_route, work = start(client, route, pool)
        pending(client, flow_route)
        cancel(client, flow_route)
        job = work.result(30).json()

    assert job["status"] == "cancelled" and job["mcp_dispatched_reads"] == 0
    snapshot_route = client.get(flow_route)
    assert snapshot_route.status_code == 404
    sleep(.3)
    assert model["calls"] == [] and finished[-1]["state"] == "CANCELLED"
    assert rows(db) == 0

def test_restart_cannot_steal_a_source_whose_cancelled_read_is_still_on_the_wire(
        harness, db, monkeypatch, finished, tmp_path):
    """A desktop restart must not recover a source while its cancelled read is still live."""
    client, route, model = harness
    entered, release = Event(), Event()
    reply = transport._open_http

    def crossing(request, *, timeout):
        payload = json.loads(request.data)
        response = reply(request, timeout=timeout)
        if payload["method"] == "tools/call":
            entered.set()
            assert release.wait(10)
        return response

    monkeypatch.setattr(transport, "_open_http", crossing)
    with ThreadPoolExecutor(1) as pool:
        flow_route, work = start(client, route, pool)
        challenge = pending(client, flow_route)
        assert decision(client, flow_route, challenge).status_code == 200
        assert entered.wait(20)
        assert client.delete(flow_route).status_code == 204
        view = client.get(flow_route).json()
        assert (view["state"], view["request_in_flight"], view["dispatched_reads"]) == ("CANCELLING", True, 1)
        monkeypatch.setattr(sync_service, "DESKTOP_RUN", "test-restarted-process")
        app, bootstrap = local_application(tmp_path / "dist", 8765, "test-restarted-session")
        try:
            with TestClient(app, base_url=ORIGIN) as second:
                assert second.get(bootstrap, follow_redirects=False).status_code == 303
                second.headers["Origin"] = ORIGIN
                assert second.post(route + "/sync", json=WINDOW).status_code == 409
                assert len(model["calls"]) == 1
                release.set()
                job = work.result(30).json()
                after = second.post(route + "/sync", json=WINDOW)
                assert after.status_code in (200, 202)
                assert after.json()["error_code"] == "OWNER_APPROVAL_REQUIRED"
                assert second.get(flow_route).status_code == 404
        finally:
            release.set()

    assert (job["status"], job["mcp_dispatched_reads"], len(model["calls"])) == ("cancelled", 1, 1)
    assert finished[-1]["state"] == "CANCELLED" and finished[-1]["dispatched_reads"] == 1
    assert rows(db) == 0
