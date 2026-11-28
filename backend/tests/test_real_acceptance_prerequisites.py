from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
import copy
import hashlib
import io
import json
import os
import subprocess
from uuid import uuid4

import pytest

from app.adapters import coros_audit_evidence as evidence
from app.adapters import coros_gate, coros_mcp_client, coros_query_devices_audit as launcher
from app.adapters import garmin_contract, garmin_mcp_client, real_acceptance_contract as contract
from app.adapters.base import AdapterError
from tests.test_coros_query_devices_audit import private_root


@pytest.fixture(params=["coros", "garmin"])
def acceptance(request, private_root, monkeypatch):
    name, arguments, endpoint = {
        "coros": ("querySleepOverview", {"startDate": "20260922", "endDate": "20260927"},
                  coros_mcp_client.DEFAULT_MCP_URL),
        "garmin": ("get_hrv_data", {"date": "2026-10-06", "return_timeseries": True},
                   garmin_mcp_client.DEFAULT_ENDPOINT),
    }[request.param]
    descriptor = {
        "name": name,
        "description": "synthetic read operation",
        "inputSchema": {"type": "object", "properties": {
            key: {"type": "boolean" if isinstance(value, bool) else "string"}
            for key, value in arguments.items()
        }, "required": list(arguments)},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    }
    digest = (coros_gate.schema_hash(coros_gate.sanitize_tool(descriptor)) if request.param == "coros"
              else garmin_contract.fingerprint_tool(descriptor))
    spec = contract.AcceptanceTool(request.param, digest, coros_gate.full_tool_sha256(descriptor))
    monkeypatch.setitem(contract._TOOLS, name, spec)
    monkeypatch.setattr(evidence, "acceptance_evidence_root", lambda: private_root)
    # Exercise the real NTFS pin. ACL checks are separately exercised below.
    monkeypatch.setattr(evidence, "_private_permissions", lambda *_: True)
    monkeypatch.setattr(launcher, "_confirm_in_console", lambda *_: None)

    marker = evidence.AcceptanceEvidence(private_root).preflight()
    grant = launcher.DeviceApproval(
        approval_id=uuid4().hex, tool=name, operation="v1_acceptance:" + name,
        full_tool_sha256=spec.full_sha256, normalized_schema_sha256=digest,
        purpose="synthetic prerequisite test", max_calls=1, endpoint=endpoint,
        expires_utc=(datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
        evidence_directory=str(private_root), evidence_identity=marker,
        arguments_json=json.dumps(arguments),
    )
    responses = {}
    methods = []

    def fake(payload, token, session, **options):
        if request.param == "garmin":
            assert token is None and options == {"url": endpoint, "complete_event": True}
        else:
            assert token == "synthetic" and options == {}
        coros_mcp_client._require_owner_approval(payload, endpoint)
        method = payload["method"]
        methods.append(method)
        headers = {}
        if method == "notifications/initialized":
            assert session == "fake-session"
            return 202, b"", {}
        if method == "initialize":
            result = {"protocolVersion": coros_mcp_client.PROTOCOL_VERSION}
            headers = {"Mcp-Session-Id": "fake-session"}
        elif method == "tools/list":
            result = {"tools": [descriptor]}
        elif method == "tools/call":
            assert session == "fake-session"
            assert payload["params"] == {"name": name, "arguments": arguments}
            assert (private_root / f"used-{grant.approval_id}.json").is_file()
            with pytest.raises(AdapterError, match="负责人"):
                coros_mcp_client._require_owner_approval(payload, endpoint)
            result = {"content": [{"type": "text", "text": "synthetic response"}]}
        else:
            pytest.fail(method)
        raw = json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": result}).encode()
        if request.param == "garmin":
            raw = b"event: message\r\ndata: " + raw + b"\r\n\r\n"
            headers["Content-Type"] = "text/event-stream"
        responses[method] = raw
        return 200, raw, headers

    monkeypatch.setattr(coros_mcp_client, "_fixed_coros_post", fake)
    monkeypatch.setattr(garmin_mcp_client, "t10_raw_post", fake)

    def run(approval=grant):
        return launcher.audit_acceptance_tool(
            approval=approval, evidence_directory=private_root,
            access_token=None if request.param == "garmin" else "synthetic",
        )

    return run, grant, descriptor, methods, responses, private_root


@pytest.mark.skipif(os.name != "nt", reason="V1 protected Windows evidence")
def test_approved_exact_scope_captures_raw_once(acceptance):
    run, grant, _, methods, responses, root = acceptance
    report = run()
    assert report["state"] == "review_required" and report["approval_consumed"]
    assert methods == ["initialize", "notifications/initialized", "tools/list", "tools/call"]
    response = report["exchanges"][-1]
    raw = responses["tools/call"]
    assert response["response_raw_sha256"] == hashlib.sha256(raw).hexdigest()
    assert response["response_hash_basis"] == ("raw_sse_event" if raw.startswith(b"event:") else "raw_http_body")
    assert (root / f'{report["audit_id"]}-4.bin').read_bytes() == raw
    marker = json.loads((root / f"used-{grant.approval_id}.json").read_bytes())
    assert marker["arguments"] == json.loads(grant.arguments_json)
    assert marker["evidence_identity"] == grant.evidence_identity
    assert marker["max_calls"] == 1 and marker["approval_id"] == grant.approval_id
    assert marker["approval_consumed"] is True
    assert run()["error"] == "AUDIT_APPROVAL_USED"
    assert methods.count("tools/call") == 1


@pytest.mark.skipif(os.name != "nt", reason="V1 protected Windows evidence")
@pytest.mark.parametrize(("edits", "expected"), [
    ({"operation": "v1_acceptance:unknown"}, "AUDIT_APPROVAL_SCOPE_INVALID"),
    ({"tool": "unknown"}, "AUDIT_APPROVAL_SCOPE_INVALID"),
    ({"arguments_json": '{"extra":true}'}, "AUDIT_APPROVAL_SCOPE_INVALID"),
    ({"normalized_schema_sha256": "a" * 64}, "AUDIT_APPROVAL_SCOPE_INVALID"),
    ({"full_tool_sha256": "a" * 64}, "AUDIT_APPROVAL_SCOPE_INVALID"),
    ({"endpoint": "http://127.0.0.1:8871/mcp"}, "AUDIT_APPROVAL_SCOPE_INVALID"),
    ({"max_calls": 2}, "AUDIT_APPROVAL_SCOPE_INVALID"),
    ({"max_calls": True}, "AUDIT_APPROVAL_SCOPE_INVALID"),
    ({"expires_utc": "2001-01-01T00:00:00+00:00"}, "AUDIT_APPROVAL_EXPIRED"),
    ({"evidence_identity": "0:0"}, "AUDIT_APPROVAL_SCOPE_INVALID"),
])
def test_invalid_scope_stops_before_http(acceptance, edits, expected):
    run, grant, _, methods, _, _ = acceptance
    report = run(replace(grant, **edits))
    assert report["error"] == expected and not report["approval_consumed"]
    assert methods == []


@pytest.mark.skipif(os.name != "nt", reason="V1 protected Windows evidence")
def test_live_descriptor_drift_consumes_without_dispatch(acceptance):
    run, _, descriptor, methods, _, _ = acceptance
    descriptor["description"] += " drift"
    report = run()
    assert report["error"] == "AUDIT_FULL_SCHEMA_MISMATCH" and report["approval_consumed"]
    assert methods == ["initialize", "notifications/initialized", "tools/list"]
    assert run()["error"] == "AUDIT_APPROVAL_USED"


@pytest.mark.skipif(os.name != "nt", reason="V1 protected Windows evidence")
def test_live_normalized_gate_still_rejects_with_matching_full_pin(acceptance, monkeypatch):
    run, grant, descriptor, methods, _, _ = acceptance
    schema = copy.deepcopy(descriptor["inputSchema"])
    schema["required"] = []
    descriptor["inputSchema"] = schema
    corrupted_pin = coros_gate.full_tool_sha256(descriptor)
    spec = replace(contract._TOOLS[grant.tool], full_sha256=corrupted_pin)
    monkeypatch.setitem(contract._TOOLS, grant.tool, spec)
    report = run(replace(grant, full_tool_sha256=corrupted_pin))
    assert report["error"] == "AUDIT_TOOL_GATE_REJECTED" and report["approval_consumed"]
    assert methods == ["initialize", "notifications/initialized", "tools/list"]


def test_only_reported_operations_and_bounded_argument_types():
    assert set(contract._TOOLS) == {
        "querySleepOverview", "querySleepHrv", "queryFitnessAssessmentOverview", "downloadActivityFitFiles",
        "get_activities_by_date", "get_activity", "get_activity_splits", "get_activity_fit_data",
        "get_sleep_data", "get_hrv_data", "get_lactate_threshold", "get_body_battery", "get_recovery_time_remaining",
    }
    for tool, exact, expansion in (
        ("downloadActivityFitFiles", {"labelId": "41", "sportType": 103, "limit": 1}, {"limit": 2}),
        ("get_activity_fit_data", {"activity_id": 421, "include_records": True}, {"include_records": 1}),
        ("get_hrv_data", {"date": "2026-10-06", "return_timeseries": True}, {"date": "2026-10-07"}),
        ("querySleepHrv", {"startDate": "20260922", "endDate": "20260927"}, {"days": 7}),
    ):
        assert contract.acceptance_arguments(tool, exact) == exact
        with pytest.raises(ValueError):
            contract.acceptance_arguments(tool, {**exact, **expansion})


@pytest.mark.skipif(os.name != "nt", reason="requires Windows NTFS")
def test_native_evidence_permissions_identity_and_atomic_publication(private_root, tmp_path, monkeypatch):
    store = evidence.AcceptanceEvidence(private_root)
    with pytest.raises(AdapterError, match="V1 acceptance evidence"):
        store.preflight()

    monkeypatch.setattr(evidence, "acceptance_evidence_root", lambda: tmp_path)
    with pytest.raises(AdapterError, match="Private evidence storage"):
        evidence.AcceptanceEvidence(tmp_path).preflight()

    monkeypatch.setattr(evidence, "acceptance_evidence_root", lambda: private_root)
    identity = store.preflight()
    renamed = private_root.with_name(private_root.name + "-renamed")
    name = "test-native-v1.bin"
    data = b"synthetic private evidence"
    with store.pinned():
        with pytest.raises(OSError):
            private_root.rename(renamed)
        store.save(name, data)
        with pytest.raises(FileExistsError):
            store.save(name, b"would replace")
        assert hashlib.sha256((private_root / name).read_bytes()).digest() == hashlib.sha256(data).digest()

        def broken_write(stream, content):
            stream.write(content[:2])
            raise OSError("synthetic interrupted write")

        monkeypatch.setattr(store, "_write", broken_write)
        with pytest.raises(OSError, match="synthetic interrupted write"):
            store.save("failed-write.bin", data)
        assert not (private_root / "failed-write.bin").exists()
        assert not list(private_root.glob(".partial-*"))

    private_root.rename(renamed)
    try:
        private_root.mkdir()
        try:
            assert private_root.stat().st_ino != renamed.stat().st_ino
            with pytest.raises(OSError, match="directory changed"):
                store.verify_approved_directory()
        finally:
            private_root.rmdir()
    finally:
        renamed.rename(private_root)
    assert store.preflight() == identity


@pytest.mark.skipif(os.name != "nt", reason="requires Windows junctions")
def test_approved_path_cannot_be_a_junction(private_root, tmp_path, monkeypatch):
    junction = tmp_path / "evidence-alias"
    subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(junction), str(private_root)],
                   check=True, capture_output=True)
    try:
        monkeypatch.setattr(evidence, "acceptance_evidence_root", lambda: junction)
        with pytest.raises(AdapterError, match="Private evidence storage"):
            evidence.AcceptanceEvidence(junction).preflight()
    finally:
        junction.rmdir()


def test_audit_sse_capture_preserves_the_complete_event_and_bounds(monkeypatch):
    first = b": ping\r\n\r\nevent: message\r\ndata: one\r\ndata: two\r\n\r\n"
    second = b"data: next event\r\n\r\n"
    content_type = "text/event-stream"
    reader = io.BytesIO(first + second)
    assert garmin_mcp_client._read_response(reader, content_type, complete_event=True) == first
    assert reader.read() == second
    monkeypatch.setattr(garmin_mcp_client, "MAX_SSE_EVENT_BYTES", 16)
    with pytest.raises(AdapterError) as exc:
        garmin_mcp_client._read_response(io.BytesIO(first), content_type, complete_event=True)
    assert exc.value.code == "TRANSPORT_EVENT_TOO_LARGE"
