from __future__ import annotations

import copy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
import urllib.error
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from app.adapters import coros_gate as gate, coros_mcp_client as client
from app.adapters.base import AdapterError
from app.adapters.coros_audit_evidence import PrivateEvidence
from app.adapters.coros_contract import PINNED_SCHEMA_HASHES
from app.adapters import coros_query_devices_audit as launcher
from app.adapters.coros_query_devices_audit import DeviceApproval


from tests.coros_schema_fixtures import load_private_descriptor, synthetic_descriptor

PIN = PINNED_SCHEMA_HASHES["queryDevices"]
SYNTHETIC_DEVICE_PIN = "14032c161888d1471664c50f634fdca5b0edcb2161dab65ddb4dfb91ee735621"
PRIVATE_MARKER = "synthetic-private-marker"
SYNTHETIC_TOKEN = "synthetic-only"
CONSOLE_CHALLENGE = "6d8d1eb4"
RECORDS_TEXT_ONE = """Sport Records — 2026-11-20 to 2026-11-26 (1 records)
========================

1. Track Run — 2026-11-22
   Location: 测试地点
   Start Coordinates: 31.000000, 104.000000
   Time Window: startTimestamp=1790000000 | endTimestamp=1790003600
   Duration: 60:00 | Distance: 10.00 km
   Average Pace: 6:00 /km | Avg HR: 140 bpm | Calories: 600 kcal
   LabelId: 123456789 | SportType: 103"""


def _records_result(text: str = RECORDS_TEXT_ONE) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(text, ensure_ascii=False)}]}


@pytest.fixture(autouse=True)
def synthetic_owner_console(monkeypatch):
    console = Mock(isatty=lambda: True)
    monkeypatch.setattr(launcher, "sys", Mock(stdin=console, stdout=console))
    monkeypatch.setattr(launcher, "token_hex", lambda _: CONSOLE_CHALLENGE)
    monkeypatch.setattr("builtins.input", lambda _: "批准 " + CONSOLE_CHALLENGE)


def _launch_with_fake(fake, **grant):
    call = {
        launcher.SCHEMA_PROBE: launcher.collect_query_devices_schema,
        launcher.DEVICE_CALL: launcher.audit_query_devices,
        launcher.RECORDS_CALL: launcher.audit_query_sport_records,
    }[grant["approval"].operation]
    with patch.object(client, "_fixed_coros_post", fake):
        return call(**grant)


@pytest.fixture(scope="module")
def private_root(tmp_path_factory):
    # 产品守卫要求私有证据目录位于 Git 工作区之外（见 `_physical_directory`）。
    # 受限环境下 `%TEMP%` 不可写时 conftest 会把 pytest 临时根固定到仓库内，
    # 而 `tmp_path_factory` 正是在其下建目录，会让该守卫必然拒绝；
    # 这里显式在用户本地目录下开一个独立目录，避免测试受临时目录位置影响。
    configured_base = os.environ.get("RUNNERDATA_TEST_PRIVATE_ROOT")
    base = (Path(configured_base) if configured_base else
            Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RunnerData" / "pytest-private")
    base.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="coros-private-", dir=base.resolve(strict=True)))
    if os.name == "nt":
        script = r"""
$ErrorActionPreference = 'Stop'
$principal = [Security.Principal.WindowsIdentity]::GetCurrent().User
$directory = [System.IO.DirectoryInfo]::new($env:RUNNERDATA_COROS_TEST_PRIVATE_ROOT)
$acl = $directory.GetAccessControl([Security.AccessControl.AccessControlSections]'Access,Owner')
$acl.SetOwner($principal)
$acl.SetAccessRuleProtection($true, $false)
foreach ($entry in $acl.GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier])) {
    $acl.PurgeAccessRules($entry.IdentityReference)
}
$rule = [Security.AccessControl.FileSystemAccessRule]::new(
    $principal, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
$acl.AddAccessRule($rule)
$directory.SetAccessControl($acl)
$written = $directory.GetAccessControl([Security.AccessControl.AccessControlSections]::Owner)
if ($written.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $principal.Value) {
    throw "Synthetic evidence directory ownership differs from the test runner identity."
}
"""
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        provision = subprocess.run(
            [str(shell), "-NoProfile", "-NonInteractive", "-Command", script],
            env={**os.environ, "PSModulePath": str(shell.parent / "Modules"),
                 "RUNNERDATA_COROS_TEST_PRIVATE_ROOT": str(root)},
            capture_output=True, timeout=15,
        )
        assert provision.returncode == 0, provision.stderr
    else:
        root.chmod(0o700)
    yield root
    shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def device_tool(monkeypatch):
    tool = load_private_descriptor("queryDevices")
    if tool is not None:
        assert gate.schema_hash(gate.sanitize_tool(tool)) == PIN
        return tool

    tool = synthetic_descriptor("queryDevices")
    assert gate.schema_hash(gate.sanitize_tool(tool)) == SYNTHETIC_DEVICE_PIN
    monkeypatch.setattr(sys.modules[__name__], "PIN", SYNTHETIC_DEVICE_PIN)
    monkeypatch.setitem(launcher.PINNED_SCHEMA_HASHES, "queryDevices", SYNTHETIC_DEVICE_PIN)
    return tool


def _grant(root, descriptor, **updates):
    metadata = root.stat()
    approval = replace(DeviceApproval(
        approval_id=uuid4().hex, tool="queryDevices", full_tool_sha256=gate.full_tool_sha256(descriptor),
        purpose="synthetic audit test", max_calls=1,
        expires_utc=(datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
        evidence_directory=str(root), evidence_identity=f"{metadata.st_dev}:{metadata.st_ino}",
        endpoint=client.DEFAULT_MCP_URL,
        normalized_schema_sha256=PIN if updates.get("operation") != launcher.SCHEMA_PROBE else None,
    ), **updates)
    return {"approval": approval, "access_token": SYNTHETIC_TOKEN, "evidence_directory": root}


def _wire(request, result):
    return json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result},
                      ensure_ascii=False).encode()


class FakeHttp:
    def __init__(self, tool, *, result=None, intercept=None, pages=None):
        self.calls = []
        self.bodies = []
        self.pages = list(pages) if pages is not None else [{"tools": [tool]}]
        self.result = result if result is not None else {"content": [{"type": "text", "text": '{"devices":[]}'}]}
        self.intercept = intercept

    @property
    def device_calls(self):
        return [request for request, _ in self.calls if request["method"] == "tools/call"]

    def __call__(self, request, token, session):
        assert token == SYNTHETIC_TOKEN
        self.calls.append((request, session))
        method = request["method"]
        response = None if self.intercept is None else self.intercept(request)
        if response is None:
            if method == "initialize":
                response = (200, _wire(request, {"protocolVersion": client.PROTOCOL_VERSION}),
                            {"Mcp-Session-Id": PRIVATE_MARKER})
            elif method == "notifications/initialized":
                response = 202, b"", {}
            elif method == "tools/list":
                response = 200, _wire(request, self.pages.pop(0)), {}
            else:
                response = 200, _wire(request, self.result), {}
        self.bodies.append(response[1])
        return response


def _response(root, report, sequence):
    return root / f'{report["audit_id"]}-{sequence}.bin'


def test_fake_probe_and_device_persist_exact_entities(private_root, device_tool):
    fake = FakeHttp(device_tool, pages=[{"tools": [], "nextCursor": PRIVATE_MARKER},
                                       {"tools": [device_tool]}],
                    result={"content": [{"type": "text", "text": '{"devices":[{"名称":"表🏃","nested":[{}]}]}'}]})
    report = _launch_with_fake(fake, **_grant(private_root, device_tool))
    assert report["state"] == "review_required" and not report["auto_accept_ready"]
    assert report["observed_full_tool_sha256"] == gate.full_tool_sha256(device_tool)
    assert report["normalized_schema_sha256"] == PIN != report["observed_full_tool_sha256"]
    assert len(fake.calls) == 5 and fake.device_calls[0]["params"] == {"name": "queryDevices", "arguments": {}}
    assert all(session == PRIVATE_MARKER for _, session in fake.calls[1:])
    for exchange, raw in zip(report["exchanges"], fake.bodies, strict=True):
        assert exchange["raw_stored"] and exchange["response_hash_basis"] == "raw_http_body"
        assert exchange["response_raw_bytes_len"] == len(raw)
        assert exchange["response_raw_sha256"] == hashlib.sha256(raw).hexdigest()
        assert _response(private_root, report, exchange["sequence"]).read_bytes() == raw
        assert exchange["audit_id"] == report["audit_id"] and exchange["tool"] == "queryDevices"
        assert exchange["full_tool_sha256"] == report["observed_full_tool_sha256"]
        assert datetime.fromisoformat(exchange["timestamp_utc"]).tzinfo is not None
    assert PRIVATE_MARKER not in json.dumps(report)
    assert report == json.loads((private_root / f'{report["audit_id"]}-report.json').read_bytes())
    assert fake.bodies[1] == b""


def _set_schema(tool, **updates):
    tool["inputSchema"].update(updates)


@pytest.mark.parametrize("edit", [
    lambda tool: _set_schema(tool, minProperties=1),
    lambda tool: _set_schema(tool, maxProperties=0),
    lambda tool: tool["inputSchema"].pop("required"),
    lambda tool: _set_schema(tool, type="array"),
    lambda tool: _set_schema(tool, enum=[{"kind": "a"}]),
    lambda tool: _set_schema(tool, additionalProperties=False),
    lambda tool: _set_schema(tool, properties={"nested": {"type": "object", "minProperties": 1}}),
    lambda tool: _set_schema(tool, unknownKeyword=True),
    lambda tool: tool["annotations"].update(destructiveHint=True),
])
def test_published_schema_drift_never_dispatches(private_root, device_tool, edit):
    grant = _grant(private_root, device_tool)
    changed = copy.deepcopy(device_tool)
    edit(changed)
    fake = FakeHttp(changed)
    report = _launch_with_fake(fake, **grant)
    assert report["state"] == "blocked"
    assert report["error"] == "AUDIT_FULL_SCHEMA_MISMATCH"
    assert report["approved_full_tool_sha256"] != report["observed_full_tool_sha256"]
    assert not fake.device_calls


@pytest.mark.parametrize(("field", "original", "changed"), [
    ("required", [], ["x"]),
    ("properties", {"x": {"type": "string"}}, {"x": {"type": "integer"}}),
    ("properties", {"x": {"type": "string", "enum": ["a"]}}, {"x": {"type": "string", "enum": ["b"]}}),
    ("properties", {"x": {"type": "object", "properties": {"n": {"minimum": 1}}}},
                   {"x": {"type": "object", "properties": {"n": {"minimum": 2}}}}),
])
def test_raw_property_changes_survive_fingerprint(private_root, device_tool, field, original, changed):
    device_tool["inputSchema"][field] = original
    grant = _grant(private_root, device_tool)
    device_tool["inputSchema"][field] = changed
    fake = FakeHttp(device_tool)
    assert _launch_with_fake(fake, **grant)["error"] == "AUDIT_FULL_SCHEMA_MISMATCH"
    assert not fake.device_calls


@pytest.mark.parametrize("unsupported", [
    {"minProperties": 1}, {"required": ["absent"]}, {"unknownKeyword": True},
    {"additionalProperties": {"type": "string"}}, {"type": "array"}, {"minProperties": True},
])
def test_matching_approval_does_not_override_empty_parameter_validation(private_root, device_tool, unsupported):
    device_tool["inputSchema"].update(unsupported)
    fake = FakeHttp(device_tool)
    assert _launch_with_fake(fake, **_grant(private_root, device_tool))["error"] == "AUDIT_UNSUPPORTED_DEVICE_SCHEMA"
    assert not fake.device_calls


def test_key_order_is_immaterial(private_root, device_tool):
    grant = _grant(private_root, device_tool)
    reversed_keys = dict(reversed(list(device_tool.items())))
    reversed_keys["inputSchema"] = dict(reversed(list(device_tool["inputSchema"].items())))
    fake = FakeHttp(reversed_keys)
    assert _launch_with_fake(fake, **grant)["state"] == "review_required"
    assert len(fake.device_calls) == 1


def test_drift_invalidates_the_grant_even_if_original_schema_returns(private_root, device_tool):
    grant = _grant(private_root, device_tool)
    altered = copy.deepcopy(device_tool)
    _set_schema(altered, minProperties=1)
    fake = FakeHttp(altered)
    report = _launch_with_fake(fake, **grant)
    assert report["error"] == "AUDIT_FULL_SCHEMA_MISMATCH" and report["approval_consumed"]
    assert not fake.device_calls
    restore = FakeHttp(device_tool)
    assert _launch_with_fake(restore, **grant)["error"] == "AUDIT_APPROVAL_USED"
    assert not restore.calls


def test_normalized_inventory_is_not_a_full_contract(private_root, device_tool):
    normalized = gate.sanitize_tool(device_tool)
    assert gate.schema_hash(normalized) == PIN
    fake = FakeHttp(normalized)
    assert _launch_with_fake(fake, **_grant(private_root, normalized))["error"] == "AUDIT_UNSUPPORTED_DEVICE_SCHEMA"
    assert not fake.device_calls


@pytest.mark.parametrize("changes,error", [
    ({"tool": "querySportRecords"}, "AUDIT_APPROVAL_SCOPE_INVALID"),
    ({"normalized_schema_sha256": "0" * 64}, "AUDIT_APPROVAL_SCOPE_INVALID"),
    ({"arguments_json": '{"unexpected": true}'}, "AUDIT_APPROVAL_SCOPE_INVALID"),
    ({"max_calls": 2}, "AUDIT_APPROVAL_SCOPE_INVALID"),
    ({"expires_utc": "2000-01-01T00:00:00+00:00"}, "AUDIT_APPROVAL_EXPIRED"),
    ({"purpose": ""}, "AUDIT_APPROVAL_SCOPE_INVALID"),
    ({"evidence_identity": "0:0"}, "AUDIT_APPROVAL_SCOPE_INVALID"),
    ({"endpoint": "https://invalid.example"}, "AUDIT_APPROVAL_SCOPE_INVALID"),
])
def test_approval_rejects_wrong_scope_before_http(private_root, device_tool, changes, error):
    fake = FakeHttp(device_tool)
    assert _launch_with_fake(fake, **_grant(private_root, device_tool, **changes))["error"] == error
    assert not fake.calls


@pytest.mark.parametrize("failure", ["redirected", "wrong_phrase", "closed"])
def test_live_owner_input_required_before_http(private_root, device_tool, monkeypatch, failure):
    fake = FakeHttp(device_tool)
    grant = _grant(private_root, device_tool)
    if failure == "redirected":
        launcher.sys.stdin.isatty = lambda: False
        monkeypatch.setattr("builtins.input", lambda _: pytest.fail("Read redirected stdin"))
    elif failure == "closed":
        monkeypatch.setattr("builtins.input", Mock(side_effect=EOFError))
    else:
        monkeypatch.setattr("builtins.input", lambda _: "incorrect")
    report = _launch_with_fake(fake, **grant)
    assert report["state"] == "blocked"
    assert report["error"] == ("AUDIT_OWNER_CONSOLE_REQUIRED" if failure == "redirected"
                               else "AUDIT_OWNER_APPROVAL_REQUIRED")
    assert not fake.calls
    assert not (private_root / f'used-{grant["approval"].approval_id}.json').exists()


def test_owner_repeat_confirmation_after_expiry(private_root, device_tool, monkeypatch):
    grant = _grant(private_root, device_tool)
    calls = []

    def expire_while_owner_reads(approval):
        calls.append(approval.approval_id)
        if len(calls) == 2:
            raise AdapterError("expired", code="AUDIT_APPROVAL_EXPIRED")

    with monkeypatch.context() as scoped:
        scoped.setattr(DeviceApproval, "check_expiry", expire_while_owner_reads)
        fake = FakeHttp(device_tool)
        assert _launch_with_fake(fake, **grant)["error"] == "AUDIT_APPROVAL_EXPIRED"
        assert not fake.calls
    fresh = _grant(private_root, device_tool)
    assert fresh["approval"].approval_id != grant["approval"].approval_id
    assert _launch_with_fake(FakeHttp(device_tool), **fresh)["state"] == "review_required"


@pytest.mark.parametrize("limit,end,allowed", [(20,"20261126",True),(21,"20261126",False),(20,"20261127",False)])
def test_records_bounded_owner_request(private_root, device_tool, monkeypatch, limit, end, allowed):
    tool = {**device_tool, "name": "querySportRecords", "inputSchema": {
        "type": "object", "properties": {
            "startDate": {"type": "string"}, "endDate": {"type": "string"}, "limit": {"type": "integer"},
        }, "required": ["startDate", "endDate", "limit"],
    }}
    digest = gate.schema_hash(gate.sanitize_tool(tool))
    monkeypatch.setitem(launcher.PINNED_SCHEMA_HASHES, "querySportRecords", digest)
    arguments = {"startDate": "20261120", "endDate": end, "limit": limit}
    grant = _grant(private_root, tool, tool="querySportRecords", operation=launcher.RECORDS_CALL,
                   arguments_json=json.dumps(arguments), normalized_schema_sha256=digest)
    fake = FakeHttp(tool, result=_records_result())
    report = _launch_with_fake(fake, **grant)
    if allowed:
        assert report["state"] == "review_required" and report["approved_at_utc"]
        assert report["record_count"] == 1
        assert report["result"]["parser"] == "records_text_v1"
        assert report["target_record"] is None
        assert len(fake.device_calls) == 1
        assert fake.device_calls[0]["params"] == {"name": "querySportRecords", "arguments": arguments}
        assert report["request_arguments"] == arguments
    else:
        assert report["error"] == "AUDIT_APPROVAL_SCOPE_INVALID"
        assert not fake.calls


@pytest.mark.parametrize("failure,error", [
    (None, None), (TimeoutError(PRIVATE_MARKER), "AUDIT_TIMEOUT"),
    (ConnectionError(PRIVATE_MARKER), "AUDIT_TRANSPORT_FAILED"),
])
def test_approval_is_consumed_before_dispatch_and_never_reused(private_root, device_tool, failure, error):
    grant = _grant(private_root, device_tool)
    marker = private_root / f'used-{grant["approval"].approval_id}.json'

    def intercept(request):
        if request["method"] == "tools/call":
            attempt = json.loads(marker.read_bytes())
            assert attempt["tool"] == "queryDevices" and attempt["timestamp_utc"]
            assert (private_root / f'{attempt["audit_id"]}-{request["id"]}-request.json').is_file()
            if failure:
                raise failure

    fake = FakeHttp(device_tool, intercept=intercept)
    report = _launch_with_fake(fake, **grant)
    assert len(fake.device_calls) == 1 and report["error"] == error
    assert report["state"] == ("failed_after_attempt" if failure else "review_required")
    assert report["approval_consumed"] is True
    assert PRIVATE_MARKER not in json.dumps(report)
    replay = FakeHttp(device_tool)
    assert _launch_with_fake(replay, **grant)["error"] == "AUDIT_APPROVAL_USED"
    assert not replay.calls


def test_two_runners_compete_for_one_approval(private_root, device_tool):
    grant = _grant(private_root, device_tool)
    fake = FakeHttp(device_tool)
    with patch.object(client, "_fixed_coros_post", fake), ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(launcher.audit_query_devices, **grant) for _ in range(2)]
        reports = [job.result() for job in jobs]
    assert len(fake.device_calls) == 1
    assert len(fake.calls) == 4
    assert {report["error"] for report in reports} == {None, "AUDIT_APPROVAL_USED"}


def test_atomic_claim_between_two_os_processes(private_root):
    approval_id = uuid4().hex
    script = """
from pathlib import Path
import sys
import time
from app.adapters.coros_audit_evidence import PrivateEvidence
from app.adapters.base import AdapterError
root = Path(sys.argv[1])
store = PrivateEvidence(root)
store.preflight()
ready = root / (sys.argv[2] + "-" + sys.argv[3] + "-ready")
ready.touch(exist_ok=False)
deadline = time.monotonic() + 25
while len(list(root.glob(sys.argv[2] + "-*-ready"))) != 2:
    if time.monotonic() > deadline:
        raise RuntimeError("process barrier timed out")
    time.sleep(.02)
try:
    store.consume(sys.argv[2], {"attempt": sys.argv[3]})
except AdapterError as exc:
    print(exc.code)
else:
    print("claimed")
"""
    runs = [subprocess.Popen([sys.executable, "-B", "-c", script, str(private_root), approval_id, str(i)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(2)]
    try:
        replies = [job.communicate(timeout=45) for job in runs]
    finally:
        for job in runs:
            if job.poll() is None:
                job.kill()
                job.wait()
    assert all(job.returncode == 0 for job in runs), replies
    assert sorted(out.strip() for out, _ in replies) == ["AUDIT_APPROVAL_USED", "claimed"]


def test_http_error_is_saved_before_decode_and_has_no_public_secret(private_root, device_tool, monkeypatch):
    raw = f'{{"jsonrpc":"2.0","error":{{"message":"{PRIVATE_MARKER} 設備'.encode() + b'\xff"}}'

    def fake_open(request, *, timeout):
        raise urllib.error.HTTPError(request.full_url, 503, "untrusted", {}, io.BytesIO(raw))

    def intercept(request):
        if request["method"] == "tools/call":
            return client._wire_post(request, SYNTHETIC_TOKEN, None, url=client.DEFAULT_MCP_URL)

    original = client.decode_http_body

    def decode(data):
        if data == raw:
            assert any(item.read_bytes() == raw for item in private_root.glob("*-4.bin"))
        return original(data)

    monkeypatch.setattr(client, "decode_http_body", decode)
    monkeypatch.setattr(client, "_direct_open", fake_open)
    report = _launch_with_fake(FakeHttp(device_tool, intercept=intercept), **_grant(private_root, device_tool))
    exchange = report["exchanges"][-1]
    assert exchange["http_status"] == 503 and exchange["response_hash_basis"] == "raw_http_body"
    assert exchange["raw_stored"] and exchange["response_raw_sha256"] == hashlib.sha256(raw).hexdigest()
    assert exchange["response_raw_bytes_len"] == len(raw)
    assert _response(private_root, report, exchange["sequence"]).read_bytes() == raw
    assert report["error"] == "AUDIT_DEVICE_HTTP_ERROR" and PRIVATE_MARKER not in json.dumps(report)


def test_no_transport_response_has_no_digest(private_root, device_tool):
    def fail(_request):
        raise AdapterError(PRIVATE_MARKER, code=PRIVATE_MARKER)

    report = _launch_with_fake(FakeHttp(device_tool, intercept=fail), **_grant(private_root, device_tool))
    exchange = report["exchanges"][0]
    assert report["error"] == "AUDIT_TRANSPORT_FAILED" and PRIVATE_MARKER not in json.dumps(report)
    assert exchange["response_raw_sha256"] is exchange["response_raw_bytes_len"] is exchange["response_hash_basis"] is None
    assert not exchange["raw_stored"] and not _response(private_root, report, 1).exists()


def test_private_permissions_and_repository_location_block_before_http(tmp_path, private_root, device_tool):
    invalid = tmp_path / "inherited"
    invalid.mkdir()
    if os.name != "nt":
        invalid.chmod(0o755)
    fake = FakeHttp(device_tool)
    assert _launch_with_fake(fake, **_grant(invalid, device_tool))["error"] == "AUDIT_STORAGE_UNAVAILABLE"
    (tmp_path / ".git").write_text("synthetic worktree marker", encoding="utf-8")
    assert _launch_with_fake(fake, **_grant(invalid, device_tool))["error"] == "AUDIT_STORAGE_UNAVAILABLE"
    assert not fake.calls
    assert PrivateEvidence(private_root).preflight()


def test_unwritable_storage_blocks_before_http(private_root, device_tool, monkeypatch):
    def disk_failure(*_args):
        raise OSError("synthetic disk failure")

    monkeypatch.setattr(PrivateEvidence, "_write", disk_failure)
    fake = FakeHttp(device_tool)
    assert _launch_with_fake(fake, **_grant(private_root, device_tool))["error"] == "AUDIT_STORAGE_FAILED"
    assert not fake.calls


def test_partial_response_is_not_published_or_parsed(private_root, device_tool, monkeypatch):
    raw = b'{"not":"complete"}'
    write = PrivateEvidence._write

    def short_write(stream, data):
        if data == raw:
            stream.write(data[:3])
            raise OSError("synthetic partial write")
        write(stream, data)

    monkeypatch.setattr(PrivateEvidence, "_write", staticmethod(short_write))
    report = _launch_with_fake(FakeHttp(device_tool, intercept=lambda _: (200, raw, {})),
                                 **_grant(private_root, device_tool))
    assert report["error"] == "AUDIT_STORAGE_FAILED"
    assert not _response(private_root, report, 1).exists()
    exchange = report["exchanges"][0]
    assert not exchange["raw_stored"] and exchange["parse_state"] == "not_attempted"


def test_readback_mismatch_does_not_publish_a_body(private_root, device_tool, monkeypatch):
    raw = b'{"check":"synthetic verification"}'
    real_read = Path.read_bytes

    def read(path):
        value = real_read(path)
        return b"corrupted" if path.name.startswith(".partial-") and value == raw else value

    monkeypatch.setattr(Path, "read_bytes", read)
    fake = FakeHttp(device_tool, intercept=lambda _: (200, raw, {}))
    report = _launch_with_fake(fake, **_grant(private_root, device_tool))
    assert report["error"] == "AUDIT_STORAGE_FAILED"
    assert len(fake.calls) == 1 and not fake.device_calls
    assert not report["exchanges"][0]["raw_stored"]
    assert not _response(private_root, report, 1).exists()


def test_partial_claim_blocks_all_http_and_cannot_be_retried(private_root, device_tool, monkeypatch):
    grant = _grant(private_root, device_tool)
    real_write = PrivateEvidence._write

    def write(stream, data):
        fields = json.loads(data)
        if "expires_utc" in fields and "timestamp_utc" in fields:
            assert fields["normalized_schema_sha256"] == PIN and fields["arguments"] == {}
            stream.write(data[:4])
            raise OSError("synthetic ledger failure")
        real_write(stream, data)

    fake = FakeHttp(device_tool)
    with monkeypatch.context() as patch:
        patch.setattr(PrivateEvidence, "_write", staticmethod(write))
        assert _launch_with_fake(fake, **grant)["error"] == "AUDIT_STORAGE_FAILED"
    assert _launch_with_fake(fake, **grant)["error"] == "AUDIT_APPROVAL_USED"
    assert not fake.calls


def test_private_publisher_never_overwrites_and_reopens(private_root):
    store = PrivateEvidence(private_root)
    store.preflight()
    name = "never-overwrite-" + uuid4().hex + ".bin"
    store.save(name, b"first")
    with pytest.raises(FileExistsError):
        store.save(name, b"different")
    assert (private_root / name).read_bytes() == b"first"
    if os.name == "posix":
        assert ((private_root / name).stat().st_mode & 0o077) == 0


@pytest.mark.parametrize("event_stream", [False, True])
def test_deep_json_hits_real_recursion_limit_and_is_contained(event_stream):
    deep_json = '{"value":' + "[" * 20000 + "0" + "]" * 20000 + "}"
    with pytest.raises(RecursionError):
        json.loads(deep_json)
    text = "event: message\ndata: " + deep_json + "\n\n" if event_stream else deep_json
    media_type = "text/event-stream" if event_stream else "application/json"
    assert client.parse_body(text, media_type) == {
        "error": "sse_parse_failed" if event_stream else "non_json_response",
    }


def test_mixed_valid_and_invalid_sse_cannot_become_a_list(private_root, device_tool):
    def partial(request):
        if request["method"] == "tools/list":
            valid = _wire(request, {"tools": [device_tool]})
            nested = b'{"x":' + b"[" * 20000 + b"0" + b"]" * 20000 + b"}"
            return 200, b"data: " + valid + b"\n\ndata: " + nested + b"\n\n", {"Content-Type": "text/event-stream"}

    fake = FakeHttp(device_tool, intercept=partial)
    report = _launch_with_fake(fake, **_grant(private_root, device_tool))
    assert report["error"] == "AUDIT_INVALID_BODY" and not fake.device_calls
    assert report["exchanges"][-1]["raw_stored"] and report["exchanges"][-1]["parse_state"] == "invalid_body"


@pytest.mark.parametrize("scenario,error", [
    ("rpc_id", "AUDIT_RPC_MISMATCH"), ("version", "AUDIT_PROTOCOL_VERSION"),
    ("notification", "AUDIT_NOTIFY_BODY"), ("duplicate_key", "AUDIT_INVALID_BODY"),
    ("redirect", "AUDIT_PROBE_HTTP_ERROR"),
])
def test_uncertain_probe_is_fail_closed(private_root, device_tool, scenario, error):
    def response(request):
        if request["method"] == "initialize":
            if scenario == "rpc_id":
                return 200, _wire({**request, "id": 400}, {}), {}
            if scenario == "version":
                return 200, _wire(request, {"protocolVersion": "invalid"}), {}
            if scenario == "redirect":
                return 307, b"", {}
        if request["method"] == "notifications/initialized" and scenario == "notification":
            return 202, b"junk", {}
        if request["method"] == "tools/list" and scenario == "duplicate_key":
            return 200, b'{"id":3,"id":3,"jsonrpc":"2.0","result":{}}', {}

    fake = FakeHttp(device_tool, intercept=response)
    assert _launch_with_fake(fake, **_grant(private_root, device_tool))["error"] == error
    assert not fake.device_calls


@pytest.mark.parametrize("pages,error", [
    ([{"tools": [], "nextCursor": "same"}] * 2, "AUDIT_INVALID_TOOL_LIST"),
    ([{"tools": [], "nextCursor": str(i)} for i in range(6)], "AUDIT_TOOL_LIST_INCOMPLETE"),
    ([{"tools": []}], "AUDIT_DEVICE_TOOL_COUNT"),
])
def test_incomplete_tool_list_stops(private_root, device_tool, pages, error):
    fake = FakeHttp(device_tool, pages=pages)
    assert _launch_with_fake(fake, **_grant(private_root, device_tool))["error"] == error
    assert not fake.device_calls


def test_duplicate_device_definitions_block_dispatch(private_root, device_tool):
    fake = FakeHttp(device_tool, pages=[{"tools": [device_tool, device_tool]}])
    assert _launch_with_fake(fake, **_grant(private_root, device_tool))["error"] == "AUDIT_DEVICE_TOOL_COUNT"
    assert not fake.device_calls


@pytest.mark.parametrize("texts,lengths,total,joined", [
    (["🏃🏿‍♀️", "🇨🇳", "e\u0301"], [5, 2, 2], 9, 11),
    (["abc", "", "def"], [3, 0, 3], 6, 8),
    (['{"a":1}', '{"b":2}'], [7, 7], 14, 15),
])
def test_d6_code_points_empty_fragments_and_json_fragments(private_root, device_tool, texts, lengths, total, joined):
    fake = FakeHttp(device_tool, result={"content": [{"type": "text", "text": text} for text in texts]})
    report = _launch_with_fake(fake, **_grant(private_root, device_tool))
    assert report["result"] == {
        "envelope_error": "EXTRA_CONTENT", "json_layers": 0, "content_text_lengths": lengths,
        "text_len": total, "joined_text_len": joined,
    }
    assert report["state"] == "failed_after_attempt" and report["auto_accept_ready"] is False


def test_client_hashes_before_decode_and_never_hashes_decoded_text(monkeypatch):
    binary = b'{"name":"\xff"}'
    real_decode = client.decode_http_body
    real_hash = client.sha256_bytes
    calls = []

    def digest(raw):
        calls.append("hash")
        return real_hash(raw)

    def decode(raw):
        calls.append("decode")
        return real_decode(raw)

    monkeypatch.setattr(client, "sha256_bytes", digest)
    monkeypatch.setattr(client, "decode_http_body", decode)
    _, _, meta = client.mcp_post({"method": "tools/list"}, None, None, raw=lambda *_: (200, binary, {}))
    assert calls == ["hash", "decode"]
    assert meta.raw_sha256 == hashlib.sha256(binary).hexdigest()


def test_nested_json_key_order_preserves_complete_fingerprint(device_tool):
    variant = copy.deepcopy(device_tool)
    device_tool["inputSchema"]["properties"] = {"x": {"enum": [{"a": 1, "b": 2}], "type": "object"}}
    variant["inputSchema"]["properties"] = {"x": {"type": "object", "enum": [{"b": 2, "a": 1}]}}
    assert gate.full_tool_sha256(device_tool) == gate.full_tool_sha256(variant)


def test_private_evidence_rejects_special_filenames(private_root):
    store = PrivateEvidence(private_root)
    store.preflight()
    for name in (".", "..", "sub/response.bin", r"sub\response.bin", "root:stream", "alias.", "NUL.bin"):
        with pytest.raises(OSError, match="Unsafe evidence"):
            store.save(name, b"synthetic")


@pytest.mark.parametrize("target", [launcher.audit_query_devices, launcher.audit_query_sport_records,
                                    launcher.collect_query_devices_schema])
def test_public_launcher_cannot_take_an_approval_phrase_or_transport(private_root, device_tool, monkeypatch, target):
    fake = FakeHttp(device_tool)
    monkeypatch.setattr(client, "_fixed_coros_post", fake)
    grant = _grant(private_root, device_tool)
    for extra in ("approval_phrase", "approval_signature", "confirmed", "transport"):
        with pytest.raises(TypeError, match=extra):
            target(**grant, **{extra: object()})
    assert not hasattr(launcher, "_run_device_operation")
    assert not hasattr(launcher, "_AuditRun")
    assert not hasattr(DeviceApproval, "signing_bytes")
    assert not fake.calls


def test_public_inventory_probe_preserves_raw_schema_without_a_tool_call(private_root, device_tool, monkeypatch):
    device_tool["inputSchema"]["minProperties"] = 1
    device_tool["inputSchema"]["examples"] = [{"原始": "设备🏃"}]
    grant = _grant(private_root, device_tool, operation=launcher.SCHEMA_PROBE, max_calls=0,
                   full_tool_sha256=None)
    fake = FakeHttp(device_tool, pages=[{"tools": [{"name": "other"}], "nextCursor": "cursor"},
                                       {"tools": [device_tool]}])

    monkeypatch.setattr(client, "_fixed_coros_post", fake)
    assert launcher.audit_query_devices(**grant)["error"] == "AUDIT_APPROVAL_SCOPE_INVALID"
    assert not fake.calls
    report = launcher.collect_query_devices_schema(**grant)
    assert report["state"] == "schema_collected" and report["tool_count"] == 2 and report["inventory_pages"] == 2
    assert datetime.fromisoformat(report["collected_at_utc"]).tzinfo == UTC
    assert report["approved_at_utc"] and report["approval_consumed"]
    assert report["observed_full_tool_sha256"] == gate.full_tool_sha256(device_tool)
    assert json.loads((private_root / report["definition_file"]).read_bytes()) == device_tool
    assert not fake.device_calls
    for record, raw in zip(report["exchanges"], fake.bodies, strict=True):
        assert record["raw_stored"] and record["response_raw_sha256"] == hashlib.sha256(raw).hexdigest()
        assert _response(private_root, report, record["sequence"]).read_bytes() == raw


def test_schema_probe_stops_when_server_changes_session(private_root, device_tool):
    def change_session(request):
        if request["method"] == "tools/list":
            return 200, _wire(request, {"tools": [device_tool]}), {"Mcp-Session-Id": "new-session"}
        return None

    fake = FakeHttp(device_tool, intercept=change_session)
    grant = _grant(private_root, device_tool, operation=launcher.SCHEMA_PROBE, max_calls=0,
                   full_tool_sha256=None)
    report = _launch_with_fake(fake, **grant)
    assert report["error"] == "AUDIT_SESSION_MISMATCH"
    assert report["exchanges"][-1]["raw_stored"] and not fake.device_calls


@pytest.fixture
def local_http(monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    calls = []
    state = {"tool": None, "redirect": None, "destination": None}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            calls.append(("GET", self.path, None))
            self.send_response(200)
            self.end_headers()

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = request["method"]
            calls.append((method, self.path, self.headers.get("Mcp-Session-Id")))
            headers = {}
            if method == "initialize":
                status, raw = 200, _wire(request, {"protocolVersion": client.PROTOCOL_VERSION})
                headers["Mcp-Session-Id"] = "synthetic-session"
            elif method == "notifications/initialized":
                status, raw = 202, b""
            elif method == "tools/list":
                status, raw = 200, _wire(request, {"tools": [state["tool"]]})
            elif state["redirect"]:
                status, raw = state["redirect"], b"redirect forbidden"
                headers["Location"] = state["destination"]
            else:
                status, raw = 200, _wire(request, {"content": [{"type": "text", "text": '{"devices":[]}'}]})
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(raw)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        port = server.server_port
        monkeypatch.setenv("RUNNERDATA_COROS_TEST_LOOPBACK_PORT", str(port))
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        origin = f"http://127.0.0.1:{port}"
        try:
            yield origin, state, calls
        finally:
            server.shutdown()
            worker.join(timeout=10)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_local_http_redirect_stops_at_approved_endpoint(private_root, device_tool, local_http, monkeypatch, status):
    origin, state, calls = local_http
    endpoint = origin + "/mcp"
    state.update(tool=device_tool, redirect=status, destination=origin + "/different")
    monkeypatch.setattr(client, "DEFAULT_MCP_URL", endpoint)
    monkeypatch.setenv("HTTP_PROXY", origin + "/proxy")
    monkeypatch.setenv("NO_PROXY", "")
    grant = _grant(private_root, device_tool)
    result = launcher.audit_query_devices(**grant)
    assert result["state"] == "failed_after_attempt" and result["error"] == "AUDIT_DEVICE_HTTP_ERROR"
    assert result["approval_consumed"] and result["exchanges"][-1]["http_status"] == status
    assert launcher.audit_query_devices(**grant)["error"] == "AUDIT_APPROVAL_USED"
    assert [entry[0] for entry in calls] == ["initialize", "notifications/initialized", "tools/list", "tools/call"]
    assert all(path == "/mcp" for _, path, _ in calls)
    assert all(session == "synthetic-session" for _, _, session in calls[1:])


def test_two_processes_run_full_launcher_with_one_http_chain(private_root, device_tool, local_http, monkeypatch):
    from dataclasses import asdict

    origin, state, calls = local_http
    state["tool"] = device_tool
    monkeypatch.setattr(client, "DEFAULT_MCP_URL", origin + "/mcp")
    grant = _grant(private_root, device_tool)
    script = """
import json, sys, time
from pathlib import Path
from app.adapters import coros_query_devices_audit as launch, coros_mcp_client as client
approval = launch.DeviceApproval(**json.loads(sys.argv[1]))
root = Path(approval.evidence_directory)
launch._confirm_in_console = lambda *_: None  # child uses a synthetic owner
client.DEFAULT_MCP_URL = approval.endpoint
launch.PINNED_SCHEMA_HASHES["queryDevices"] = sys.argv[3]
(root / (approval.approval_id + "-runner-" + sys.argv[2])).touch(exist_ok=False)
deadline = time.monotonic() + 20
while len(list(root.glob(approval.approval_id + "-runner-*"))) != 2:
    if time.monotonic() > deadline:
        raise RuntimeError("child barrier timeout")
    time.sleep(.02)
result = launch.audit_query_devices(access_token="synthetic-only", evidence_directory=root,
    approval=approval)
print(json.dumps([result["state"], result["error"]]))
"""
    args = [sys.executable, "-B", "-c", script, json.dumps(asdict(grant["approval"]))]
    jobs = [subprocess.Popen([*args, str(i), PIN], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for i in range(2)]
    try:
        responses = [job.communicate(timeout=45) for job in jobs]
    finally:
        for job in jobs:
            if job.poll() is None:
                job.kill()
                job.wait()
    assert all(job.returncode == 0 for job in jobs), responses
    assert {tuple(json.loads(out)) for out, _ in responses} == {
        ("review_required", None), ("blocked", "AUDIT_APPROVAL_USED"),
    }
    assert [method for method, _, _ in calls] == ["initialize", "notifications/initialized", "tools/list", "tools/call"]


def test_production_has_no_other_coros_wire_or_spike_call_sites():
    import ast

    backend = Path(__file__).resolve().parents[1]
    allowed = {
        "coros_mcp_client.py": {"_wire_post", "_fixed_coros_post", "_invoke_checked_tool", "_garmin_loopback_post", "_owner_approved_call",
                                "_require_garmin_loopback", "_direct_open", "_open_http", "_require_owner_approval"},
        "coros_query_devices_audit.py": {"_fixed_coros_post", "_owner_approved_call"},
        "garmin_mcp_client.py": {"_invoke_checked_tool", "_garmin_loopback_post",
                                 "_require_garmin_loopback", "_direct_open", "_require_owner_approval"},
    }
    restricted = set.union(*allowed.values()) | {"_run_device_operation"}
    for base in (backend / "app", backend / "scripts"):
        for path in base.rglob("*.py"):
            tree = ast.parse(path.read_bytes(), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr in restricted:
                    assert node.attr in allowed.get(path.name, set()), (path, node.lineno)
                if isinstance(node, ast.Name) and node.id in restricted:
                    assert node.id in allowed.get(path.name, set()), (path, node.lineno)
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    names = [alias.name for alias in node.names] + [getattr(node, "module", "") or ""]
                    assert all("spike_c_oauth" not in name for name in names), path
                    assert not set(names) & restricted, (path, node.lineno)

