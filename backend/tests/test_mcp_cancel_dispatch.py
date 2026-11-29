"""Deterministic cancellation at the desktop API and both transport entry points."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
import json
from threading import Barrier, Event

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select

from app.adapters import coros_mcp_client as transport, garmin_contract
from app.desktop import local_application
from app.models.activity import Activity
from app.models.source import SyncEvent
from app.repository import sync as repo
from app.services import sync as sync_service
from app.services.mcp_owner_approval import OwnerFlow
from tests.test_mcp_owner_approval import BINDING, DAY, ORIGIN, Response, decision, harness, pending, rows, start


def cancel(client, route, *, in_flight=False, dispatched=0):
    assert client.delete(route).status_code == 204
    status = client.get(route)
    if status.status_code == 404:
        # The owning sync finished and released its flow before this poll.
        assert not in_flight
    else:
        snapshot = status.json()
        assert snapshot.pop("state") in ({"CANCELLING"} if in_flight else {"CANCELLING", "CANCELLED"})
        assert snapshot == {"challenge": None, "request_in_flight": in_flight, "dispatched_reads": dispatched}


@pytest.fixture
def terminal(monkeypatch):
    finished = []
    original = OwnerFlow.finish

    def observe(self, status):
        original(self, status)
        finished.append(self.snapshot())

    monkeypatch.setattr(OwnerFlow, "finish", observe)
    return finished


def result(work, db, model, terminal, expected):
    response = work.result(timeout=12)
    assert response.status_code == 202, response.text
    job = response.json()
    assert job["status"] == "cancelled"
    assert job["error_code"] == "OWNER_APPROVAL_CANCELLED"
    assert job["mcp_dispatched_reads"] == expected
    assert terminal[-1] == {"state": "CANCELLED", "challenge": None,
                            "request_in_flight": False, "dispatched_reads": expected}
    assert len(model["calls"]) == expected
    assert job["created"] == 0 and rows(db) == 0
    return job


@pytest.mark.parametrize("completed", [0, 1, 2])
def test_cancel_after_approval_before_dispatch(harness, db, monkeypatch, terminal, completed):
    client, path, model = harness
    ready, release = Event(), Event()
    target = model["tools"][completed]
    original = transport._owner_approved_call

    @contextmanager
    def pause_after_consumption(endpoint, params):
        with original(endpoint, params):
            if params["name"] == target:
                ready.set()
                assert release.wait(10)
            yield

    monkeypatch.setattr(transport, "_owner_approved_call", pause_after_consumption)
    with ThreadPoolExecutor(1) as executor:
        route, work = start(client, path, executor)
        try:
            last = None
            for name in model["tools"][:completed + 1]:
                item = pending(client, route, last)
                assert item["tool"] == name
                assert decision(client, route, item).status_code == 200
                last = item["id"]
            assert ready.wait(7)
            assert client.get(route).json()["state"] == "APPROVED"
            assert len(model["calls"]) == completed
            cancel(client, route, dispatched=completed)
            assert decision(client, route, item).status_code == 409
            assert len(model["calls"]) == completed
        finally:
            release.set()
        job = result(work, db, model, terminal, completed)
    assert len(model["calls"]) == completed  # Includes the required zero-dispatch case.
    events = db.scalars(select(SyncEvent).where(SyncEvent.sync_job_id == job["id"],
               SyncEvent.code == "MCP_APPROVAL_CALL_FAILED")).all()
    assert [event.payload["dispatched"] for event in events] == [False]
    assert client.get(route).status_code == 404


def test_cancel_already_dispatched_and_concurrent_delete(harness, db, monkeypatch, terminal):
    client, path, model = harness
    sent, return_response = Event(), Event()
    direct_open = transport._direct_open

    def held_response(request, *, timeout):
        response = direct_open(request, timeout=timeout)
        if json.loads(request.data)["method"] == "tools/call":
            sent.set()
            assert return_response.wait(10)
        return response

    monkeypatch.setattr(transport, "_direct_open", held_response)
    with ThreadPoolExecutor(5) as executor:
        route, work = start(client, path, executor)
        try:
            item = pending(client, route)
            assert decision(client, route, item).status_code == 200
            assert sent.wait(7)
            replies = [executor.submit(client.delete, route) for _ in range(4)]
            assert [reply.result(5).status_code for reply in replies] == [204] * 4
            assert client.get(route).json() == {"state": "CANCELLING", "challenge": None,
                                                 "request_in_flight": True, "dispatched_reads": 1}
            assert [call["name"] for call in model["calls"]] == [item["tool"]]
            assert not work.done()
            assert decision(client, route, item).status_code == 409
        finally:
            return_response.set()
        job = result(work, db, model, terminal, 1)
    events = db.scalars(select(SyncEvent).where(SyncEvent.sync_job_id == job["id"],
               SyncEvent.code == "MCP_APPROVAL_CALL_FINISHED")).all()
    assert [event.payload["dispatched"] for event in events] == [True]


def test_dispatch_and_cancel_race_linearizes(harness, db, monkeypatch, terminal):
    client, path, model = harness
    barrier = Barrier(2)
    entered = Event()
    dispatch = OwnerFlow.dispatch

    @contextmanager
    def race(self):
        entered.set()
        barrier.wait(8)
        with dispatch(self):
            yield

    def competing_cancel(route):
        barrier.wait(8)
        return client.delete(route)

    monkeypatch.setattr(OwnerFlow, "dispatch", race)
    with ThreadPoolExecutor(2) as executor:
        route, work = start(client, path, executor)
        item = pending(client, route)
        assert decision(client, route, item).status_code == 200
        assert entered.wait(7)
        reply = executor.submit(competing_cancel, route)
        assert reply.result(8).status_code == 204
        # The acknowledgement may only claim what the mock transport already received.
        observed = client.get(route)
        if observed.status_code == 200:
            assert observed.json()["dispatched_reads"] == len(model["calls"])
        job = work.result(timeout=12).json()
        assert job["mcp_dispatched_reads"] in (0, 1)
        result(work, db, model, terminal, job["mcp_dispatched_reads"])
    assert client.get(route).status_code == 404


@pytest.mark.parametrize("restart", [False, True])
def test_new_sync_after_cancellation_requires_new_approval(harness, db, monkeypatch, terminal, tmp_path, seeded_user, restart):
    client, path, model = harness
    with ThreadPoolExecutor(1) as executor:
        route, work = start(client, path, executor)
        first = pending(client, route)
        cancel(client, route)
        obsolete = result(work, db, model, terminal, 0)
    source_id = int(path.rsplit("/", 1)[1])
    assert repo.get_sync_job(seeded_user.id, db, obsolete["id"]).status == "cancelled"
    if restart:
        monkeypatch.setattr(sync_service, "DESKTOP_RUN", "test-restarted-process")
        app, bootstrap = local_application(tmp_path / "dist", 8765, "test-restarted-session")
        with TestClient(app, base_url=ORIGIN) as second:
            assert second.get(bootstrap, follow_redirects=False).status_code == 303
            second.headers["Origin"] = ORIGIN
            verify_new_flow(second, route, path, first, db, model, terminal)
    else:
        verify_new_flow(client, route, path, first, db, model, terminal)


def verify_new_flow(client, old_route, source_path, old_challenge, db, model, terminal):
    with ThreadPoolExecutor(1) as executor:
        route, work = start(client, source_path, executor)
        new = pending(client, route)
        assert new["id"] != old_challenge["id"]
        assert all(new[key] == old_challenge[key] for key in BINDING)
        assert decision(client, old_route, old_challenge).status_code == 404
        assert decision(client, route, old_challenge).status_code == 409
        cancel(client, route)
        result(work, db, model, terminal, 0)


def test_failed_cancellation_commit_does_not_publish_cancelled(harness, db, monkeypatch, terminal):
    client, path, model = harness
    finish = repo.mark_job_finished

    def fail_cancel(*args, **kwargs):
        if kwargs["status"] == "cancelled":
            raise RuntimeError("synthetic cancellation write failure")
        return finish(*args, **kwargs)

    monkeypatch.setattr(repo, "mark_job_finished", fail_cancel)
    with ThreadPoolExecutor(1) as executor:
        route, work = start(client, path, executor)
        pending(client, route)
        assert client.delete(route).status_code == 204
        with pytest.raises(RuntimeError, match="synthetic cancellation write failure"):
            work.result(10)
    assert terminal == [] and model["calls"] == [] and rows(db) == 0


@pytest.mark.parametrize("harness", ["garmin"], indirect=True)
def test_cancelling_training_read_preserves_committed_activity_and_retry_counts(harness, db, monkeypatch, terminal):
    client, path, model = harness
    list_tool, training_tool = "get_activities_by_date", "get_training_load_trend"
    for name in (list_tool, training_tool):
        descriptor = {**deepcopy(model["inventory"][0]), "name": name}
        model["inventory"].append(descriptor)
        monkeypatch.setitem(garmin_contract.PINNED_FINGERPRINTS, name, garmin_contract.fingerprint_tool(descriptor))
    open_mock = transport._direct_open

    def one_activity(request, *, timeout):
        response = open_mock(request, timeout=timeout)
        if json.loads(request.data).get("params", {}).get("name") != list_tool:
            return response
        with response:
            body = json.load(response)
        activity = {"id": 12345678, "name": "Synthetic walk", "type": "walking",
                    "start_time": f"{DAY}T07:30:00+08:00", "distance_meters": 3200, "duration_seconds": 1800}
        body["result"]["content"][0]["text"] = json.dumps({"activities": [activity], "has_more": False})
        return Response(request, 200, body)

    monkeypatch.setattr(transport, "_direct_open", one_activity)
    for created, duplicate in ((1, 0), (0, 1)):
        with ThreadPoolExecutor(1) as executor:
            route, work = start(client, path, executor, scope="activities")
            item = pending(client, route)
            assert item["tool"] == list_tool
            assert decision(client, route, item).status_code == 200
            assert pending(client, route, item["id"])["tool"] == training_tool
            cancel(client, route, dispatched=1)
            job = work.result(10).json()
        assert job["status"] == "cancelled" and job["mcp_dispatched_reads"] == 1
        assert (job["fetched"], job["created"], job["skipped_duplicate"]) == (1, created, duplicate)
        assert db.scalar(select(func.count()).select_from(Activity)) == 1
        assert terminal[-1]["state"] == "CANCELLED" and not terminal[-1]["request_in_flight"]
    assert [call["name"] for call in model["calls"]] == [list_tool, list_tool]
