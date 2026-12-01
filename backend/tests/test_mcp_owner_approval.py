"""Product approval tests using the real provider adapters, gate and desktop API."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, UTC
from io import BytesIO
import json
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select

from app.adapters import coros_contract, coros_gate, coros_mcp_client, garmin_contract, garmin_health
from app.core.context import UserContext
from app.desktop import local_application
from app.models.metric import DailyHealth, VendorMetric
from app.models.source import SyncEvent
from app.repository import sync as repo
from app.services import mcp_owner_approval as approval
from app.services.coros_oauth import CorosOAuthService
from app.tools.registry import get_tool_registry

ORIGIN = "http://127.0.0.1:8765"
DAY = "2026-11-22"
WINDOW = {"scope": "health", "since": DAY + "T00:00:00+08:00", "until": DAY + "T20:00:00+08:00"}
GARMIN = ["get_sleep_data", "get_hrv_data", "get_lactate_threshold", "get_body_battery"]
COROS = ["querySleepOverview", "querySleepHrv", "queryFitnessAssessmentOverview"]
BINDING = ("provider", "tool", "schema_hash", "arguments_hash")


class Response(BytesIO):
    def __init__(self, request, status, body):
        super().__init__(json.dumps(body).encode() if body else b"")
        self.status = status
        self.headers = {"Content-Type": "application/json", "Mcp-Session-Id": "mock-session"}
        self.url = request.full_url

    def geturl(self):
        return self.url


@pytest.fixture(params=["garmin", "coros"])
def harness(request, db, seeded_user, tmp_path, monkeypatch):
    provider = request.param
    tools = GARMIN if provider == "garmin" else COROS
    descriptors = [{
        "name": name, "description": "Synthetic read",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    } for name in tools]
    for tool in descriptors:
        if provider == "garmin":
            monkeypatch.setitem(garmin_health.TOOL_PINS, tool["name"], garmin_contract.fingerprint_tool(tool))
        else:
            monkeypatch.setitem(coros_mcp_client._HEALTH_PINS, tool["name"], (
                coros_gate.full_tool_sha256(tool), coros_gate.schema_hash(coros_gate.sanitize_tool(tool)),
            ))
    monkeypatch.setattr(CorosOAuthService, "get_access_token", lambda *args, **kwargs: "synthetic-token")
    model = {"calls": [], "tools": tools, "mode": "valid", "changed": None, "inventory": descriptors}
    bodies = {
        "get_sleep_data": {"dailySleepDTO": {"calendarDate": DAY, "sleepTimeSeconds": 25000}},
        "get_hrv_data": {"date": DAY, "last_night_avg_hrv_ms": 61, "status": "Balanced"},
        "get_lactate_threshold": {"start_date": DAY, "end_date": DAY, "heart_rate_history": [], "speed_history": []},
        "get_body_battery": [],
        "querySleepOverview": "Sleep Overview\n" + DAY + "\nMain Sleep (asleep): 7h 15min\nSleep Score: 81",
        "querySleepHrv": "Sleep HRV — " + DAY + " to " + DAY + "\nHRV Assessment — Last 6 days\n"
                         + DAY + ":\n  HRV Avg: 105 ms — Normal\n",
        "queryFitnessAssessmentOverview": "Fitness Assessment Overview\nVO2max: 63\n5 km Prediction: 21:14",
    }

    def reply(req, *, timeout):
        payload = json.loads(req.data)
        if payload["method"] == "notifications/initialized":
            return Response(req, 202, None)
        if payload["method"] == "initialize":
            result = {"protocolVersion": coros_mcp_client.PROTOCOL_VERSION}
        elif payload["method"] == "tools/list":
            result = {"tools": deepcopy(descriptors)}
            if model["changed"]:
                for tool in result["tools"]:
                    if tool["name"] == model["changed"]:
                        tool["inputSchema"]["additionalProperties"] = False
        else:
            assert payload["method"] == "tools/call"
            assert req.full_url in (coros_mcp_client.DEFAULT_MCP_URL, "http://127.0.0.1:8771/mcp")
            name = payload["params"]["name"]
            model["calls"].append(payload["params"])
            if model["mode"] == "disconnect":
                raise ConnectionResetError
            params = payload["params"]["arguments"]
            if name == "querySportRecords":
                data = f"Sport Records — {DAY} to {DAY} (0 records)\n========================\n\n"
            elif name == "get_activities_by_date":
                data = {"activities": [], "has_more": False, "next_page": None}
            elif name == "get_training_load_trend":
                data = {**params, "days_with_data": 0, "trend": []}
            else:
                data = bodies[name]
            if model["mode"] == "invalid":
                data = 444
            if model["mode"] == "empty":
                data = ("Sleep Overview" if name == "querySleepOverview"
                        else {"dailySleepDTO": None} if name == "get_sleep_data" else None)
            result = {"content": [{"type": "text", "text": json.dumps(data)}], "isError": False}
        return Response(req, 200, {"jsonrpc": "2.0", "id": payload["id"], "result": result})

    monkeypatch.setattr(coros_mcp_client, "_open_http", reply)
    src = repo.create_data_source(seeded_user.id, db, source_type=provider + "_mcp", name="Synthetic",
                                  config_json={"tz_offset_min": 480}, is_enabled=1, status="connected")
    db.commit()
    frontend = tmp_path / "dist"
    (frontend / "assets").mkdir(parents=True)
    (frontend / "index.html").write_text("<p>Mock</p>", encoding="utf-8")
    app, bootstrap = local_application(frontend, 8765, "synthetic-desktop-session")
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get(bootstrap, follow_redirects=False).status_code == 303
        client.headers["Origin"] = ORIGIN
        yield client, f"/api/v1/sources/{src.id}", model


def pending(client, route, previous=None):
    deadline = monotonic() + 15
    while monotonic() < deadline:
        response = client.get(route)
        if response.status_code == 200:
            challenge = response.json().get("challenge")
            if challenge and challenge["id"] != previous:
                assert response.json()["state"] == "APPROVAL_REQUIRED"
                return challenge
        sleep(.015)
    pytest.fail("No pending approval")


def decision(client, route, challenge, *, action="approve", **change):
    return client.post(route, json={"challenge_id": challenge["id"], "decision": action,
                                   **{key: challenge[key] for key in BINDING}, **change})


def start(client, path, executor, scope="health"):
    ticket = str(uuid4())
    return (f"{path}/sync-approvals/{ticket}",
            executor.submit(client.post, path + "/sync", json={**WINDOW, "scope": scope, "approval_flow_id": ticket}))


def rows(db):
    return db.scalar(select(func.count()).select_from(VendorMetric))


def test_missing_approval_never_reaches_wire_or_db(harness, db):
    client, path, model = harness
    job = client.post(path + "/sync", json=WINDOW).json()
    assert job["status"] == "failed" and job["error_code"] == "OWNER_APPROVAL_REQUIRED"
    assert not model["calls"] and rows(db) == 0


def test_manual_activity_path_uses_same_approval_for_empty_supported_window(harness, db, monkeypatch):
    client, path, model = harness
    garmin = model["tools"] == GARMIN
    names = ["get_activities_by_date", "get_training_load_trend"] if garmin else ["querySportRecords"]
    for name in names:
        descriptor = {**deepcopy(model["inventory"][0]), "name": name}
        model["inventory"].append(descriptor)
        if garmin:
            monkeypatch.setitem(garmin_contract.PINNED_FINGERPRINTS, name, garmin_contract.fingerprint_tool(descriptor))
        else:
            monkeypatch.setattr(coros_contract, "PRODUCTION_RECORDS_FULL_SHA256", coros_gate.full_tool_sha256(descriptor))
            monkeypatch.setitem(coros_contract.PINNED_SCHEMA_HASHES, name,
                                coros_gate.schema_hash(coros_gate.sanitize_tool(descriptor)))

    no_approval = client.post(path + "/sync", json={**WINDOW, "scope": "activities"}).json()
    assert no_approval["status"] == "failed" and no_approval["error_code"] == "OWNER_APPROVAL_REQUIRED"
    assert not model["calls"]
    with ThreadPoolExecutor(1) as executor:
        route, work = start(client, path, executor, scope="activities")
        last = None
        for name in names:
            challenge = pending(client, route, last)
            assert (challenge["tool"], challenge["purpose"]) == (name, "activities")
            last = challenge["id"]
            assert decision(client, route, challenge).status_code == 200
        job = work.result(timeout=10).json()
    assert job["status"] == "succeeded", job
    assert job["fetched"] == job["created"] == 0 and rows(db) == 0
    assert [call["name"] for call in model["calls"]] == names


def test_exact_continuous_approvals_and_agent_projection(harness, db, seeded_user):
    client, path, model = harness
    with ThreadPoolExecutor(1) as executor:
        route, work = start(client, path, executor)
        last = None
        for name in model["tools"]:
            challenge = pending(client, route, last)
            assert challenge["tool"] == name
            last = challenge["id"]
            assert decision(client, route, challenge).status_code == 200
        response = work.result(timeout=10)
    assert response.status_code == 202, response.text
    job = response.json()
    assert job["status"] in {"partial", "succeeded"} and job["health"]["created"] >= 2, job
    assert [call["name"] for call in model["calls"]] == model["tools"]
    assert db.scalar(select(func.count()).select_from(DailyHealth)) == 1
    events = db.scalars(select(SyncEvent).where(SyncEvent.sync_job_id == job["id"],
                                                SyncEvent.event_type == "mcp_approval")).all()
    assert len(events) == len(model["tools"]) * 4
    assert {event.code for event in events} == {
        "MCP_APPROVAL_REQUESTED", "MCP_APPROVAL_APPROVED",
        "MCP_APPROVAL_CONSUMED", "MCP_APPROVAL_CALL_FINISHED",
    }
    assert all("arguments" not in event.payload and len(event.payload["arguments_hash"]) == 64 for event in events)
    agent = get_tool_registry().execute("vendor_health", UserContext(seeded_user.id),
                                       range="custom", start=DAY + "T00:00:00+08:00", end=DAY + "T23:59:59+08:00")
    assert agent.ok, agent
    assert "observations" in agent.data
    assert agent.data["observations"][0]["hrv_nightly_ms"] in (61, 105)
    if model["tools"] == COROS:
        snapshot, = agent.data["undated_fitness_snapshots"]
        assert snapshot["vo2max"] == 63 and snapshot["predictions_s"] == {"5k": 1274}
        assert snapshot["local_date"] is None and snapshot["date_verified"] is False
        assert "coros_fitness_snapshot" not in job["health"]
    forbidden = get_tool_registry().execute(model["tools"][0], UserContext(seeded_user.id))
    assert not forbidden.ok


@pytest.mark.parametrize("mode", ["reject", "timeout", "cancel", "wrong_binding"])
def test_no_data_written_after_rejection_timeout_or_wrong_binding(harness, db, monkeypatch, mode):
    client, path, model = harness
    if mode == "timeout":
        monkeypatch.setattr(approval, "APPROVAL_TIMEOUT_S", .2)
    with ThreadPoolExecutor(1) as executor:
        route, work = start(client, path, executor)
        challenge = pending(client, route)
        if mode == "wrong_binding":
            for field, value in (("tool", "otherTool"), ("schema_hash", "0" * 64),
                                 ("arguments_hash", "a" * 64),
                                 ("provider", "coros" if model["tools"] == GARMIN else "garmin")):
                mismatch = decision(client, route, challenge, **{field: value})
                assert mismatch.status_code == 409
            assert not model["calls"]
        if mode == "cancel":
            assert client.delete(route).status_code == 204
        elif mode != "timeout":
            assert decision(client, route, challenge, action="reject").status_code == 200
        job = work.result(timeout=8).json()
    assert job["status"] == "cancelled" and job["fetched"] == 0, job
    assert not model["calls"] and rows(db) == 0
    assert client.get(route).status_code == 404


@pytest.mark.parametrize("mode", ["drift", "disconnect", "empty", "invalid"])
def test_drift_disconnect_and_invalid_data(harness, db, mode):
    client, path, model = harness
    model["mode"] = mode
    with ThreadPoolExecutor(1) as executor:
        route, work = start(client, path, executor)
        last = None
        for name in model["tools"]:
            challenge = pending(client, route, last)
            assert challenge["tool"] == name
            last = challenge["id"]
            if mode == "drift":
                model["changed"] = name
            assert decision(client, route, challenge).status_code == 200
        job = work.result(timeout=10).json()
    assert job["fetched"] == 0 and rows(db) == 0
    assert (not model["calls"]) == (mode == "drift")
    assert job["status"] in {"partial", "failed", "succeeded"}
    assert job["health"]["created"] == 0


def test_restart_reclaims_unfinished_job_and_requires_new_owner(harness, db, seeded_user):
    client, path, model = harness
    source_id = int(path.rsplit("/", 1)[1])
    old = repo.create_sync_job(seeded_user.id, db, data_source_id=source_id, trigger_type="manual")
    old.status = "running"
    old.checkpoint = {"mcp_desktop_run": "previous-process",
                      "phase": "approval_required", "heartbeat_at": datetime.now(UTC).isoformat()}
    db.commit()
    previous = old.id
    with ThreadPoolExecutor(1) as executor:
        route, work = start(client, path, executor)
        challenge = pending(client, route)
        assert decision(client, route, challenge, action="reject").status_code == 200
        assert work.result(timeout=8).json()["status"] == "cancelled"
    db.expire_all()
    assert repo.get_sync_job(seeded_user.id, db, previous).error_code == "MCP_APPROVAL_INTERRUPTED"
    assert not model["calls"] and rows(db) == 0


def test_owner_endpoint_checks_session_origin_and_source(harness):
    client, path, _ = harness
    with ThreadPoolExecutor(1) as executor:
        route, work = start(client, path, executor)
        challenge = pending(client, route)
        assert client.get(route.replace(path, "/api/v1/sources/9999")).status_code == 404
        body = {"challenge_id": challenge["id"], "decision": "approve", **{key: challenge[key] for key in BINDING}}
        assert client.post(route, json=body, headers={"Origin": "http://example.invalid"}).status_code == 403
        assert client.post(route, json=body, headers={"Cookie": "runnerdata_local=invalid"}).status_code == 401
        assert decision(client, route, challenge, action="reject").status_code == 200
        assert work.result(timeout=8).json()["status"] == "cancelled"
