"""Exercise the cancel timeout while transport admission is held before _direct_open."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event

from app.adapters import coros_mcp_client as transport
from app.services.mcp_owner_approval import OwnerFlow, active_flow
from tests.test_mcp_owner_approval import decision, harness, rows, start


def test_pre_transport_timeout_preserves_retry_and_reports_actual_dispatch(harness, db, monkeypatch):
    client, source, model = harness
    approval_ready = Event()
    before_open, release_before_open = Event(), Event()
    in_transport, release_transport = Event(), Event()
    order = []
    request_read = OwnerFlow.request
    open_wire, direct_open, open_http = transport._open_wire, transport._direct_open, transport._open_http

    def signal_challenge(flow, proposed):
        wait_for = flow.condition.wait_for

        def signal(*args, **kwargs):
            approval_ready.set()
            return wait_for(*args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(flow.condition, "wait_for", signal)
            return request_read(flow, proposed)

    def business_read(request):
        return json.loads(request.data)["method"] == "tools/call"

    def pause_before_direct_open(request, *, timeout, accept=None):
        if business_read(request):
            flow = active_flow.get()
            assert flow._admission.locked()
            before_open.set()
            assert release_before_open.wait(12)
        return open_wire(request, timeout=timeout, accept=accept)

    def observe_direct_open(request, *, timeout, accept=None):
        if business_read(request):
            order.append("direct_open")
        return direct_open(request, timeout=timeout, accept=accept)

    def hold_http_response(request, *, timeout):
        response = open_http(request, timeout=timeout)
        if business_read(request):
            in_transport.set()
            assert release_transport.wait(12)
        return response

    def snapshot(route, state, calls, in_flight):
        response = client.get(route)
        assert response.status_code == 200
        assert response.json() == {
            "state": state, "challenge": None,
            "dispatched_reads": calls, "request_in_flight": in_flight,
        }

    def running_job():
        response = client.get(source + "/sync-jobs")
        assert response.status_code == 200
        job, = response.json()["items"]
        assert job["status"] == "running" and job["finished_at"] is None
        return job

    monkeypatch.setattr(OwnerFlow, "request", signal_challenge)
    monkeypatch.setattr(transport, "_open_wire", pause_before_direct_open)
    monkeypatch.setattr(transport, "_direct_open", observe_direct_open)
    monkeypatch.setattr(transport, "_open_http", hold_http_response)

    with ThreadPoolExecutor(1) as pool:
        route, work = start(client, source, pool)
        try:
            assert approval_ready.wait(8)
            challenge = client.get(route).json()["challenge"]
            assert decision(client, route, challenge).status_code == 200
            assert before_open.wait(8)

            for _ in range(2):
                reply = client.delete(route)
                order.append(f"delete:{reply.status_code}")
                assert reply.status_code == 409
                assert reply.json()["code"] == "MCP_CANCEL_ADMISSION_BUSY"
                assert reply.json()["detail"] == {"retryable": True}
                snapshot(route, "APPROVED", 0, False)
                assert running_job()["mcp_dispatched_reads"] == 0
                assert not model["calls"] and not work.done()

            release_before_open.set()
            assert in_transport.wait(8)
            snapshot(route, "SYNCING", 1, True)
            assert len(model["calls"]) == 1

            for _ in range(2):
                reply = client.delete(route)
                order.append(f"delete:{reply.status_code}")
                assert reply.status_code == 204
                snapshot(route, "CANCELLING", 1, True)
                running_job()
                assert len(model["calls"]) == 1 and not work.done()
        finally:
            release_before_open.set()
            release_transport.set()
        result = work.result(12)

    assert result.status_code == 202
    job = result.json()
    assert (job["status"], job["error_code"], job["mcp_dispatched_reads"]) == (
        "cancelled", "OWNER_APPROVAL_CANCELLED", 1,
    )
    assert job["finished_at"] is not None and job["created"] == 0 and rows(db) == 0
    assert order == ["delete:409", "delete:409", "direct_open", "delete:204", "delete:204"]
    assert len(model["calls"]) == 1 and client.get(route).status_code == 404
