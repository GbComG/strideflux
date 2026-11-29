"""Deterministic proof that an HTTP 204 never precedes the transport taking the request.

Every case drives the shipped desktop API and the real handoff path: the temporary opener
stands in for the network only, and each side of the race is pinned with an ``Event`` or a
``Barrier`` instead of a sleep. The local handoff moment and, in the last case, the server
receipt moment are recorded separately, because receipt always lags acceptance.
"""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Barrier, Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
from urllib.request import Request

import pytest

from app.adapters import coros_mcp_client as transport
from app.services.mcp_owner_approval import OwnerFlow, active_flow
from tests.test_mcp_owner_approval import decision, harness, pending, rows, start


#: Captured before the fixture replaces the transport with its synthetic vendor reply.
REAL_OPEN_HTTP = transport._open_http


def business(request) -> bool:
    return json.loads(request.data)["method"] == "tools/call"


def view(client, route):
    response = client.get(route)
    if response.status_code == 404:
        return None
    assert response.status_code == 200
    info = response.json()
    return {key: info[key] for key in
            ("state", "challenge", "request_in_flight", "dispatched_reads")}


def job(client, source):
    response = client.get(source + "/sync-jobs")
    assert response.status_code == 200
    record, = response.json()["items"]
    return record


def wait_for(predicate, timeout=8):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if predicate():
            return True
        sleep(.01)
    return False


def settle(client, route):
    """Best effort: never leave the worker waiting for its next approval."""
    try:
        client.delete(route)
    except Exception:  # noqa: BLE001 - cleanup only
        pass


def restoring(monkeypatch, builder):
    """Use the shipped transport with a temporary opener factory."""
    monkeypatch.setattr(transport, "_open_http", REAL_OPEN_HTTP)
    monkeypatch.setattr(transport.network, "build_proxy_opener", builder)


def paused_construction(monkeypatch, opener):
    """Pause inside the shipped transport while the opener is still being built."""
    built, release = Event(), Event()

    def build(proxy_url, *handlers):
        flow = active_flow.get()
        if flow is not None and flow._dispatching:
            built.set()
            release.wait(10)
        return opener

    restoring(monkeypatch, build)
    return built, release


class Holding:
    """Answer like the synthetic vendor, then hold the handle until the case lets go."""

    def __init__(self, reply, handoffs=(), hold=None):
        self.reply = reply
        self.handoffs = handoffs
        self.hold = hold

    def open(self, request, *, timeout):
        response = self.reply(request, timeout=timeout)
        if business(request) and self.hold is not None:
            self.handoffs.append(monotonic())
            self.hold.wait(10)
        return response


@pytest.fixture
def finished(monkeypatch):
    """The observer the other MCP suites share: the snapshot published by finish()."""
    seen = []
    original = OwnerFlow.finish

    def observe(self, status):
        original(self, status)
        seen.append(self.snapshot())

    monkeypatch.setattr(OwnerFlow, "finish", observe)
    return seen


def test_cancel_before_the_transport_takes_the_request(harness, db, monkeypatch, finished):
    """A: an admitted but not yet handed read cannot be cancelled with a 204."""
    client, source, model = harness
    reply = transport._open_http
    handoffs, hold = [], Event()
    opener = Holding(reply, handoffs, hold)
    built, release = paused_construction(monkeypatch, opener)
    with ThreadPoolExecutor(2) as pool:
        route, work = start(client, source, pool)
        try:
            challenge = pending(client, route)
            assert decision(client, route, challenge).status_code == 200
            assert built.wait(8)
            for _ in range(2):
                response = client.delete(route)
                assert response.status_code == 409
                assert response.json()["code"] == "MCP_CANCEL_ADMISSION_BUSY"
                assert response.json()["detail"] == {"retryable": True}
                assert view(client, route) == {"state": "APPROVED", "challenge": None,
                                               "request_in_flight": False, "dispatched_reads": 0}
                assert job(client, source)["mcp_dispatched_reads"] == 0
                assert handoffs == [] and model["calls"] == []
            release.set()
            assert wait_for(lambda: handoffs)
            assert view(client, route) == {"state": "SYNCING", "challenge": None,
                                           "request_in_flight": True, "dispatched_reads": 1}
            assert len(model["calls"]) == 1
            assert client.delete(route).status_code == 204
            assert view(client, route) == {"state": "CANCELLING", "challenge": None,
                                           "request_in_flight": True, "dispatched_reads": 1}
            hold.set()
            result = work.result(12).json()
        finally:
            release.set()
            hold.set()
            settle(client, route)

    assert (result["status"], result["mcp_dispatched_reads"], len(model["calls"])) == ("cancelled", 1, 1)
    assert finished[-1]["dispatched_reads"] == 1 and not finished[-1]["request_in_flight"]
    assert rows(db) == 0


def test_transport_first_is_counted_before_the_acknowledgement(harness, db, monkeypatch, finished):
    """B: once the transport holds the request, the 204 must already report it."""
    client, source, model = harness
    reply = transport._open_http
    entered, release = Event(), Event()

    class FirstThrough(Holding):
        def open(self, request, *, timeout):
            response = super().open(request, timeout=timeout)
            if business(request):
                entered.set()
                release.wait(10)
            return response

    restoring(monkeypatch, lambda *handlers: FirstThrough(reply))
    with ThreadPoolExecutor(2) as pool:
        route, work = start(client, source, pool)
        try:
            challenge = pending(client, route)
            assert decision(client, route, challenge).status_code == 200
            assert entered.wait(8)
            assert view(client, route) == {"state": "SYNCING", "challenge": None,
                                           "request_in_flight": True, "dispatched_reads": 1}
            assert len(model["calls"]) == 1
            assert client.delete(route).status_code == 204
            assert view(client, route) == {"state": "CANCELLING", "challenge": None,
                                           "request_in_flight": True, "dispatched_reads": 1}
            assert decision(client, route, challenge).status_code == 409
            release.set()
            result = work.result(12).json()
        finally:
            release.set()
            settle(client, route)

    assert (result["status"], result["mcp_dispatched_reads"], len(model["calls"])) == ("cancelled", 1, 1)
    assert finished[-1]["dispatched_reads"] == 1
    assert rows(db) == 0


def test_handoff_and_cancel_race_keeps_the_ledger_truthful(harness, db, monkeypatch, finished):
    """C: cancellation and the handoff start together; only two orders are possible."""
    client, source, model = harness
    reply = transport._open_http
    barrier = Barrier(2)
    handoffs, hold = [], Event()
    opener = Holding(reply, handoffs, hold)
    built, release = paused_construction(monkeypatch, opener)
    with ThreadPoolExecutor(3) as pool:
        route, work = start(client, source, pool)
        first = {}
        try:
            challenge = pending(client, route)
            assert decision(client, route, challenge).status_code == 200
            assert built.wait(8)

            def acknowledge():
                barrier.wait(8)
                response = client.delete(route)
                first["status"] = response.status_code
                first["at"] = view(client, route)

            cancelled = pool.submit(acknowledge)
            barrier.wait(8)
            release.set()
            cancelled.result(12)
            assert first["status"] in (204, 409)
            if first["status"] == 204:
                # Admission is held until the handoff publishes, so an accepted
                # cancellation must already see the read as handed over.
                assert first["at"] == {"state": "CANCELLING", "challenge": None,
                                       "request_in_flight": True, "dispatched_reads": 1}
                assert handoffs
            else:
                assert first["at"] == {"state": "APPROVED", "challenge": None,
                                       "request_in_flight": False, "dispatched_reads": 0}
                assert wait_for(lambda: handoffs)
                assert client.delete(route).status_code == 204
                assert view(client, route) == {"state": "CANCELLING", "challenge": None,
                                               "request_in_flight": True, "dispatched_reads": 1}
            hold.set()
            result = work.result(12).json()
        finally:
            release.set()
            hold.set()
            settle(client, route)

    assert (result["status"], result["mcp_dispatched_reads"], len(model["calls"])) == ("cancelled", 1, 1)
    assert len(handoffs) == 1 and rows(db) == 0


def test_no_old_post_reaches_the_server_after_the_acknowledgement(harness, db, monkeypatch, finished):
    """D: local acceptance precedes server receipt, and neither follows a 204."""
    client, source, model = harness
    reply = transport._open_http
    handoffs, received = [], []
    release_server = Event()
    build_real = transport.network.build_proxy_opener

    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append(monotonic())
            handle = reply(SimpleNamespace(data=body, full_url=self.headers["X-Synthetic-Target"]),
                           timeout=2)
            release_server.wait(10)
            payload = handle.getvalue()
            self.send_response(handle.status)
            for key, value in handle.headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
        local = f"http://127.0.0.1:{server.server_port}/synthetic"

        class Forwarding:
            def __init__(self, inner):
                self.inner = inner

            def open(self, request, *, timeout):
                if not business(request):
                    return reply(request, timeout=timeout)
                handoffs.append(monotonic())
                response = self.inner.open(
                    Request(local, data=request.data, method="POST",
                            headers={"X-Synthetic-Target": request.full_url}), timeout=timeout)
                response.geturl = request.get_full_url
                return response

        built, release_build = Event(), Event()

        def build(proxy_url, *handlers):
            flow = active_flow.get()
            if flow is not None and flow._dispatching:
                built.set()
                release_build.wait(10)
            return Forwarding(build_real(proxy_url, *handlers))

        restoring(monkeypatch, build)
        listener = Thread(target=server.serve_forever)
        listener.start()
        try:
            with ThreadPoolExecutor(2) as pool:
                route, work = start(client, source, pool)
                try:
                    challenge = pending(client, route)
                    assert decision(client, route, challenge).status_code == 200
                    assert built.wait(8)
                    response = client.delete(route)
                    assert response.status_code == 409
                    assert response.json()["code"] == "MCP_CANCEL_ADMISSION_BUSY"
                    assert received == [] and handoffs == []
                    release_build.set()
                    assert wait_for(lambda: received)
                    assert handoffs[0] <= received[0]
                    assert view(client, route) == {"state": "SYNCING", "challenge": None,
                                                   "request_in_flight": True, "dispatched_reads": 1}
                    assert client.delete(route).status_code == 204
                    assert len(received) == 1
                    result = work.result(12).json()
                finally:
                    release_build.set()
                    release_server.set()
                    settle(client, route)
        finally:
            server.shutdown()
            listener.join(10)

    assert (result["status"], result["mcp_dispatched_reads"], len(model["calls"])) == ("cancelled", 1, 1)
    assert len(received) == len(handoffs) == 1
    assert finished[-1]["dispatched_reads"] == 1
    assert rows(db) == 0
