"""Managed Garmin launch, registration and health approval using isolated data."""
import ast
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

from fastapi.testclient import TestClient
from pydantic import create_model
import pytest

from app.adapters import coros_mcp_client as transport, garmin_health, garmin_mcp_client
from app.adapters.base import AdapterError
from app.adapters.garmin_contract import READ_TOOLS, T10_READ_TOOLS, fingerprint_tool
from app.desktop import local_application
from app.repository import sync as repo
from app.services import garmin_sidecar as sidecar
from tests.test_garmin_sidecar import _bundle
from tests.test_mcp_owner_approval import DAY, ORIGIN, WINDOW, Response, decision, pending, rows, start

# These signatures come from the frozen upstream release. Compare with product
# pins rather than installing synthetic pins into the adapters.
HEALTH_FIELDS = {
    "get_sleep_data": {"date": (str, ...)},
    "get_hrv_data": {"date": (str, ...), "return_timeseries": (bool, False)},
    "get_lactate_threshold": {"start_date": (str | None, None), "end_date": (str | None, None)},
    "get_body_battery": {"start_date": (str, ...), "end_date": (str, ...)},
    "get_recovery_time_remaining": {"date": (str, "")},
}
ARCHIVE_SHA256 = "e9c37e477d55fc3efc012ba08368a68dd63c5a90cef10212c9ebb6af97239dca"


def register_inventory(env, descriptors):
    """Build inventory from the environment received by the Sidecar subprocess."""
    archived = os.getenv("RUNNERDATA_TEST_GARMIN_UPSTREAM_ARCHIVE")
    if not archived:
        enabled = set(env["GARMIN_ENABLED_TOOLS"].split(","))
        return {name: item for name, item in descriptors.items() if name in enabled}

    # Exercise the exact frozen upstream filter in the release-config run.
    # Only these pure registration functions load. Server and vendor login code never runs.
    path = Path(archived)
    assert sha256(path.read_bytes()).hexdigest() == ARCHIVE_SHA256
    member = f"garmin_mcp-{sidecar.UPSTREAM}/src/garmin_mcp/__init__.py"
    with ZipFile(path) as archive:
        tree = ast.parse(archive.read(member))
    wanted = {"_ToolFilter", "_parse_tool_set", "_resolve_tool_filters"}
    selected = [node for node in tree.body if getattr(node, "name", None) in wanted]
    assert {node.name for node in selected} == wanted

    registry = {}

    def register(*args, **kwargs):
        name = kwargs["name"]

        def decorator(fn):
            registry[name] = descriptors[name]
            return fn

        return decorator

    isolated = {"os": SimpleNamespace(getenv=env.get), "_off_event_loop": lambda fn: fn,
                "annotations_for": lambda name: descriptors[name]["annotations"]}
    exec(compile(ast.Module(body=selected, type_ignores=[]), member, "exec"), isolated)
    enabled, disabled = isolated["_resolve_tool_filters"]()
    filtered = isolated["_ToolFilter"](SimpleNamespace(tool=register), enabled, disabled, None)
    for name in descriptors:
        filtered.tool(name=name)(lambda: None)
    assert not filtered.unknown_filter_names()
    return registry


@pytest.mark.parametrize("schema_drift", [False, True])
def test_managed_health_uses_release_launch_allowlist(db, seeded_user, tmp_path, monkeypatch, schema_drift):
    expected = set((*READ_TOOLS, *T10_READ_TOOLS, *HEALTH_FIELDS))
    excluded = {"delete_activity", "create_workout", "get_user_profile", "get_activity_fit_data"}
    descriptors = {}
    for name in sorted(expected | excluded):
        descriptor = {
            "name": name, "description": f"Test registry for {name}",
            "inputSchema": create_model(name, **HEALTH_FIELDS.get(name, {})).model_json_schema(),
            "annotations": {"readOnlyHint": name not in excluded, "destructiveHint": name == "delete_activity"},
        }
        if name in HEALTH_FIELDS:
            assert fingerprint_tool(descriptor) == garmin_health.TOOL_PINS[name]
        descriptors[name] = descriptor

    bundle = _bundle(tmp_path / "sidecar")
    manager = sidecar.GarminSidecar(bundle, tmp_path, owner=seeded_user.id)
    child = Mock()
    child.poll.return_value = None
    popen = Mock(return_value=child)
    monkeypatch.setattr(sidecar.subprocess, "Popen", popen)
    monkeypatch.setattr(sidecar, "_make_private", lambda path: path.mkdir(parents=True, exist_ok=True))
    monkeypatch.setattr(sidecar, "_active", manager)
    monkeypatch.setattr(manager, "_ready", lambda: manager._server is child)
    monkeypatch.setenv("GARMIN_TOOL_PROFILE", "all")
    monkeypatch.setenv("GARMIN_ENABLED_TOOLS", "delete_activity")
    (manager.data / "credentials").mkdir(parents=True)
    (manager.data / "credentials" / "garmin_tokens.json").write_text("{}", encoding="utf-8")

    src = repo.create_data_source(seeded_user.id, db, source_type="garmin_mcp", name="Managed synthetic source",
                                  implementation=sidecar.MANAGED, is_enabled=1, status="connected",
                                  config_json={"tz_offset_min": 480})
    db.commit()
    route = f"/api/v1/sources/{src.id}"
    frontend = tmp_path / "frontend"
    (frontend / "assets").mkdir(parents=True)
    app, bootstrap = local_application(frontend, 8765, "managed-garmin-mock")
    app.state.garmin_sidecar = manager
    dispatched, discoveries = [], []

    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get(bootstrap, follow_redirects=False).status_code == 303
        client.headers["Origin"] = ORIGIN
        assert client.post("/api/v1/desktop/garmin-sidecar/start").json()["state"] == "ready"
        args, kwargs = popen.call_args
        assert args == ([str(bundle / sidecar._SERVER)],)
        env = kwargs["env"]
        assert env["GARMIN_MCP_TRANSPORT"] == "streamable-http"
        assert env["GARMIN_MCP_HOST"] == "127.0.0.1"
        assert "GARMIN_TOOL_PROFILE" not in env and "GARMIN_DISABLED_TOOLS" not in env
        registered = register_inventory(env, descriptors)
        assert set(registered) == expected
        assert not excluded & registered.keys()

        if schema_drift:
            for name in HEALTH_FIELDS:
                registered[name]["inputSchema"]["properties"]["unexpected"] = {"type": "number"}

        endpoint, token = manager.binding(seeded_user.id)
        values = {
            "get_sleep_data": {"dailySleepDTO": {"calendarDate": DAY, "sleepTimeSeconds": 23400}},
            "get_hrv_data": {"date": DAY, "last_night_avg_hrv_ms": 59, "status": "Balanced"},
            "get_lactate_threshold": {"start_date": DAY, "end_date": DAY, "heart_rate_history": [], "speed_history": []},
            "get_body_battery": [],
            "get_recovery_time_remaining": {"date": DAY, "value_type": "snapshot",
                                             "remaining_hours_at_snapshot": 2.25, "source": "training_readiness"},
        }

        def open_mock(request, *, timeout):
            assert request.full_url == endpoint
            assert request.get_header("Authorization") == "Bearer " + token
            payload = json.loads(request.data)
            method = payload["method"]
            if method == "notifications/initialized":
                return Response(request, 202, None)
            if method == "tools/list":
                discoveries.append(tuple(registered))
                data = {"tools": list(registered.values())}
            elif method == "initialize":
                data = {"protocolVersion": transport.PROTOCOL_VERSION}
            else:
                assert method == "tools/call"
                name = payload["params"]["name"]
                assert name in registered and name in HEALTH_FIELDS
                dispatched.append(payload["params"])
                data = {"content": [{"type": "text", "text": json.dumps(values[name])}], "isError": False}
            return Response(request, 200, {"jsonrpc": "2.0", "id": payload["id"], "result": data})

        monkeypatch.setattr(transport, "_direct_open", open_mock)
        with pytest.raises(AdapterError) as blocked:
            garmin_mcp_client.t10_raw_post(
                {"method": "tools/call", "params": {"name": "delete_activity", "arguments": {}}},
                token, None, url=endpoint,
            )
        assert blocked.value.code == "OWNER_APPROVAL_REQUIRED"
        if not schema_drift:
            denied = client.post(route + "/sync", json=WINDOW).json()
            assert denied["error_code"] == "OWNER_APPROVAL_REQUIRED"
            assert denied["status"] == "failed"
        assert not dispatched and rows(db) == 0
        # End the assertion's read snapshot before polling writes from the API connection.
        db.rollback()
        with ThreadPoolExecutor(1) as executor:
            approval_route, work = start(client, route, executor)
            last = None
            if not schema_drift:
                for index, name in enumerate(HEALTH_FIELDS):
                    challenge = pending(client, approval_route, last)
                    assert challenge["tool"] == name
                    assert challenge["schema"] == registered[name]["inputSchema"]
                    assert len(dispatched) == index
                    assert decision(client, approval_route, challenge).status_code == 200
                    last = challenge["id"]
            job_response = work.result(12)
        assert job_response.status_code == 202
        job = job_response.json()
        if schema_drift:
            assert job["status"] == "failed"
            assert job["mcp_dispatched_reads"] == 0
            assert set(job["health"]["issues"]) == set(HEALTH_FIELDS)
            assert set(job["health"]["issues"].values()) == {"TOOL_NOT_VERIFIED"}
            assert [event for event in client.get(route + "/logs", params={"job_id": job["id"]}).json()["items"]
                    if event["event_type"] == "mcp_approval"] == []
            assert not dispatched and rows(db) == 0
        else:
            assert job["status"] == "succeeded" and job["health"]["created"] == rows(db) > 0, job
            assert [call["name"] for call in dispatched] == list(HEALTH_FIELDS)
            assert job["mcp_dispatched_reads"] == len(HEALTH_FIELDS)
        assert discoveries and all(set(listed) == expected for listed in discoveries)
        assert client.post("/api/v1/desktop/garmin-sidecar/stop").json()["state"] == "stopped"
