"""Deterministic request-lifecycle tests for both MCP providers.

The mock transport gates every boundary with an ``Event``: the header phase, the body
read, the response close. Each test asserts the observable ``request_in_flight`` and
``dispatched_reads`` at that boundary, so a lifecycle that ends before the response
body has been read and released fails here even when the final job state looks right.
"""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from threading import Event, Thread
from time import sleep
from urllib.error import HTTPError

import pytest

from app.adapters import coros_mcp_client as transport
from app.services import mcp_owner_approval as approval
from app.services.mcp_owner_approval import OwnerFlow
from tests.test_mcp_dispatch_arbitration import approved_flow, snapshot
from tests.test_mcp_owner_approval import decision, harness, pending, rows, start


class Gate:
    """One named boundary that the mock transport stops at until released."""

    def __init__(self):
        self.reached = Event()
        self.release = Event()

    def stop(self):
        self.reached.set()
        assert self.release.wait(10), "test gate was never released"


class GatedBody(BytesIO):
    """Response body that reports reaching the read boundary and can fail there."""

    def __init__(self, raw: bytes, gate: Gate, failure: str | None = None):
        super().__init__(raw)
        self.gate = gate
        self.failure = failure

    def read(self, *args):
        self.gate.stop()
        if self.failure == "read":
            raise OSError("synthetic reset while reading the response body")
        return super().read(*args)


class GatedResponse(BytesIO):
    """HTTP 200 response whose body read and close are gated and can fail."""

    def __init__(self, url: str, raw: bytes, gate: Gate, failure: str | None = None):
        super().__init__(raw)
        self.status = 200
        self.headers = {"Content-Type": "application/json", "Mcp-Session-Id": "mock-session"}
        self.url = url
        self.gate = gate
        self.failure = failure
        self._close_failed = False

    def geturl(self):
        return self.url

    def read(self, *args):
        self.gate.stop()
        if self.failure == "read":
            raise OSError("synthetic reset while reading the response body")
        return super().read(*args)

    def close(self):
        if self.failure == "close" and not self._close_failed:
            # Fail once so the exception surfaces in the transport, not during GC.
            self._close_failed = True
            raise OSError("synthetic close failure")
        super().close()


@pytest.fixture
def finished(monkeypatch):
    seen = []
    original = OwnerFlow.finish

    def observe(self, status):
        original(self, status)
        seen.append(self.snapshot())

    monkeypatch.setattr(OwnerFlow, "finish", observe)
    return seen


@pytest.fixture
def short_approval(monkeypatch):
    """End a failed read's follow-up approval quickly instead of waiting 90 seconds."""
    monkeypatch.setattr(approval, "APPROVAL_TIMEOUT_S", 1)


def gated_transport(monkeypatch, gate, *, status, failure=None):
    """Route every tools/call at the wire to a gated 200 or 503 response."""
    reply = transport._open_http

    def opened(request, *, timeout):
        payload = json.loads(request.data)
        response = reply(request, timeout=timeout)
        if payload["method"] != "tools/call":
            return response
        raw = response.getvalue()
        if status == 200:
            return GatedResponse(request.full_url, raw, gate, failure)
        response.close()
        raise HTTPError(request.full_url, 503, "synthetic", {"Content-Type": "application/json"},
                        GatedBody(raw or b'{"error":"unavailable"}', gate, failure))

    monkeypatch.setattr(transport, "_open_http", opened)


def drive_to_the_body(client, route, pool):
    route_id, work = start(client, route, pool)
    challenge = pending(client, route_id)
    assert decision(client, route_id, challenge).status_code == 200
    return route_id, work, challenge


@pytest.mark.parametrize("status", [200, 503])
def test_in_flight_survives_until_the_body_is_read(harness, db, monkeypatch, finished, status):
    client, route, model = harness
    gate = Gate()
    gated_transport(monkeypatch, gate, status=status)
    with ThreadPoolExecutor(2) as pool:
        route_id, work, challenge = drive_to_the_body(client, route, pool)
        try:
            assert gate.reached.wait(8)
            assert client.get(route_id).json() == {
                "state": "SYNCING", "challenge": None,
                "request_in_flight": True, "dispatched_reads": 1,
            }
            assert len(model["calls"]) == 1 and not work.done()
            assert client.delete(route_id).status_code == 204
            assert client.get(route_id).json() == {
                "state": "CANCELLING", "challenge": None,
                "request_in_flight": True, "dispatched_reads": 1,
            }
            assert decision(client, route_id, challenge).status_code == 409
        finally:
            gate.release.set()
        job = work.result(12).json()

    assert (job["status"], job["mcp_dispatched_reads"]) == ("cancelled", 1)
    assert finished[-1] == {"state": "CANCELLED", "challenge": None,
                            "request_in_flight": False, "dispatched_reads": 1}
    assert rows(db) == 0


@pytest.mark.parametrize("failure", ["read", "close"])
@pytest.mark.parametrize("status", [200, 503])
def test_response_failure_still_clears_the_lease(harness, db, monkeypatch, finished, short_approval,
                                                 failure, status):
    client, route, model = harness
    gate = Gate()
    gated_transport(monkeypatch, gate, status=status, failure=failure)
    with ThreadPoolExecutor(1) as pool:
        route_id, work, _ = drive_to_the_body(client, route, pool)
        assert gate.reached.wait(8)
        assert client.get(route_id).json()["request_in_flight"] is True
        gate.release.set()
        job = work.result(15).json()

    assert job["status"] == "cancelled" and job["error_code"] == "OWNER_APPROVAL_TIMEOUT"
    assert job["mcp_dispatched_reads"] == 1
    assert finished[-1]["request_in_flight"] is False
    assert finished[-1]["dispatched_reads"] == 1
    assert len(model["calls"]) == 1
    assert rows(db) == 0


def test_transport_failure_before_a_response_is_not_counted(harness, db, monkeypatch, finished, short_approval):
    client, route, model = harness
    reached = Event()
    reply = transport._open_http

    def refused(request, *, timeout):
        if json.loads(request.data)["method"] == "tools/call":
            reached.set()
            raise ConnectionResetError("synthetic transport failure")
        return reply(request, timeout=timeout)

    monkeypatch.setattr(transport, "_open_http", refused)
    with ThreadPoolExecutor(1) as pool:
        route_id, work, _ = drive_to_the_body(client, route, pool)
        assert reached.wait(8)
        assert client.get(route_id).json()["request_in_flight"] is False
        job = work.result(15).json()

    assert job["status"] == "cancelled" and job["mcp_dispatched_reads"] == 0
    assert finished[-1]["dispatched_reads"] == 0 and finished[-1]["request_in_flight"] is False
    assert model["calls"] == [] and rows(db) == 0


def test_parallel_reads_keep_separate_in_flight_counts():
    """Two flows on the wire at the same time each report exactly one read."""
    flows = [approved_flow(), approved_flow("coros", "querySleepOverview")]
    gates = [Gate(), Gate()]
    opened = []

    def run(index):
        flow, gate = flows[index], gates[index]

        def enter(accept):
            accept()
            opened.append(index)
            gate.stop()
            return "response", None

        with flow.dispatch():
            flow.enter_transport(enter)
            assert gate.release.wait(10)

    threads = [Thread(target=run, args=(index,)) for index in range(2)]
    for thread in threads:
        thread.start()
    try:
        assert all(gate.reached.wait(8) for gate in gates)
        for flow in flows:
            assert snapshot(flow) == {"challenge": None, "request_in_flight": True,
                                      "dispatched_reads": 1}
        assert len(opened) == 2
    finally:
        for gate in gates:
            gate.release.set()
        for thread in threads:
            thread.join(10)
    for flow in flows:
        assert snapshot(flow)["request_in_flight"] is False
        flow.finish("succeeded")


def test_body_read_cancel_keeps_the_read_visible_after_the_release(harness, db, monkeypatch, finished):
    """Cancel during the body read keeps CANCELLING until the lease is finally released."""
    client, route, model = harness
    gate = Gate()
    gated_transport(monkeypatch, gate, status=503)
    with ThreadPoolExecutor(2) as pool:
        route_id, work, _ = drive_to_the_body(client, route, pool)
        assert gate.reached.wait(8)
        assert client.delete(route_id).status_code == 204
        for _ in range(3):
            view = client.get(route_id).json()
            assert view["state"] == "CANCELLING" and view["request_in_flight"] is True
            assert view["dispatched_reads"] == 1
            sleep(.05)
        gate.release.set()
        job = work.result(12).json()

    assert job["status"] == "cancelled" and job["mcp_dispatched_reads"] == 1
    assert finished[-1]["state"] == "CANCELLED" and not finished[-1]["request_in_flight"]
    assert rows(db) == 0
