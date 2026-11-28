"""Phase 1 客户端与门禁测试：全部 fake HTTP，无网络、无数据库依赖（除 conftest 夹具）。"""

from __future__ import annotations

import hashlib
import json
import urllib.error

import pytest

from app.adapters import coros_contract as contract, coros_gate as gate
from app.adapters import coros_mcp_client as client
from app.adapters.base import AdapterError
from app.adapters.coros import CorosMCPAdapter
from tests.coros_fakes import install_http, pin_sport_records

RECORDS_ARGUMENTS = {"startDate": "20260101", "endDate": "20260102", "limit": 1}
RECORDS_SHAPE = contract.ShapeSpec("querySportRecords", ("records",), "VERIFIED", "synthetic")

# ---------------------------------------------------------------------------
# 客户端：解码 / 哈希 / 会话
# ---------------------------------------------------------------------------


def test_decode_http_body_prefers_utf8_and_falls_back_to_replace() -> None:
    text, mode = client.decode_http_body(b'{"a":"\xff"}')
    assert mode == "utf8_replace"
    assert "\ufffd" in text

    text, mode = client.decode_http_body("中文".encode())
    assert mode == "utf8" and text == "中文"


def test_parse_body_json_object() -> None:
    body = client.parse_body('{"result": {"content": []}}', "application/json")
    assert body == {"result": {"content": []}}


def test_parse_body_sse_uses_last_json_event() -> None:
    raw = 'event: message\ndata: {"a": 1}\n\nevent: message\ndata: {"a": 2}\n'
    assert client.parse_body(raw, "text/event-stream") == {"a": 2}


def test_parse_body_never_returns_raw_text() -> None:
    assert client.parse_body("not json SECRET", "application/json") == {"error": "non_json_response"}
    assert client.parse_body("[1, 2]", "application/json") == {"error": "non_object_response"}


def test_mcp_post_hashes_raw_bytes_before_decode() -> None:
    raw = b'{"result": {"content": [{"type": "text", "text": "\xff"}]}}'

    def fake_raw(payload, token, session_id):  # noqa: ANN001
        return 200, raw, {"Content-Type": "application/json", "Mcp-Session-Id": "sess-1"}

    status, body, meta = client.mcp_post({"jsonrpc": "2.0", "method": "tools/list"}, "TOKEN-SECRET", None, raw=fake_raw)
    assert status == 200
    assert meta.raw_sha256 == hashlib.sha256(raw).hexdigest()
    assert meta.raw_sha256 != hashlib.sha256(meta.decoded_chars and b"").hexdigest()
    assert meta.raw_bytes_len == len(raw)
    assert meta.decode_mode == "utf8_replace"
    assert meta.session_id == "sess-1"
    assert "TOKEN-SECRET" not in json.dumps(meta.as_dict())
    assert isinstance(body, dict)


def test_raw_post_maps_transport_error_without_leaking_token(monkeypatch) -> None:
    # 开发机可能配置了 COROS 代理；该用例验证的是直连传输错误映射，
    # 必须显式清空代理变量，否则会先命中 COROS_PROXY_UNAVAILABLE。
    monkeypatch.delenv("RUNNERDATA_COROS_PROXY", raising=False)
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)
    monkeypatch.delenv("https_proxy", raising=False)

    def boom(request, timeout):  # noqa: ANN001
        raise OSError("connection reset")

    monkeypatch.setattr(client, "_direct_open", boom)
    with pytest.raises(AdapterError) as excinfo:
        client.raw_post({"jsonrpc": "2.0", "method": "tools/list"}, "TOKEN-SECRET", None)
    assert excinfo.value.code == "TRANSPORT_ERROR"
    assert excinfo.value.retryable is True
    assert "TOKEN-SECRET" not in str(excinfo.value)


def test_raw_post_maps_http_error_status(monkeypatch) -> None:
    import io

    def http_error(request, timeout):  # noqa: ANN001
        raise urllib.error.HTTPError("http://x", 401, "unauthorized", {}, io.BytesIO(b'{"error":"invalid_token"}'))

    monkeypatch.setattr(client, "_direct_open", http_error)
    status, raw, _ = client.raw_post({"jsonrpc": "2.0", "method": "tools/list"}, "t", None)
    assert status == 401 and raw == b'{"error":"invalid_token"}'


def test_rpc_builds_jsonrpc_envelope() -> None:
    captured: dict = {}

    def fake_http(payload, token, session_id):  # noqa: ANN001
        captured.update(payload=payload, token=token, session_id=session_id)
        return 200, {"result": {}}, client.HttpMeta(status=200)

    body, meta = client.rpc("tok", "tools/list", {"cursor": None}, "sess", http=fake_http, request_id=7)
    assert body == {"result": {}} and meta.status == 200
    assert captured["payload"] == {"jsonrpc": "2.0", "id": 7, "method": "tools/list", "params": {"cursor": None}}
    assert captured["token"] == "tok" and captured["session_id"] == "sess"


def test_start_session_returns_session_and_sends_initialized() -> None:
    calls: list[dict] = []

    def fake_http(payload, token, session_id):  # noqa: ANN001
        calls.append({"method": payload.get("method"), "session": session_id})
        if payload.get("method") == "initialize":
            return 200, {"result": {"protocolVersion": client.PROTOCOL_VERSION}}, client.HttpMeta(
                status=200, session_id="sess-42")
        return 202, {}, client.HttpMeta(status=202)

    session_id, error = client.start_session("tok", http=fake_http)
    assert error is None and session_id == "sess-42"
    assert [c["method"] for c in calls] == ["initialize", "notifications/initialized"]
    assert calls[1]["session"] == "sess-42"


@pytest.mark.parametrize(("status", "code", "retryable"), [
    (401, "AUTH_EXPIRED", False),
    (500, "INITIALIZE_HTTP_500", True),
])
def test_start_session_error_mapping(status: int, code: str, retryable: bool) -> None:
    def fake_http(payload, token, session_id):  # noqa: ANN001
        return status, {}, client.HttpMeta(status=status)

    with pytest.raises(AdapterError) as excinfo:
        client.start_session("tok", http=fake_http)
    assert excinfo.value.code == code and excinfo.value.retryable is retryable


def test_start_session_rejects_jsonrpc_error_and_missing_result() -> None:
    def fake_error(payload, token, session_id):  # noqa: ANN001
        return 200, {"error": {"code": -32600}}, client.HttpMeta(status=200)

    with pytest.raises(AdapterError) as excinfo:
        client.start_session("tok", http=fake_error)
    assert excinfo.value.code == "INITIALIZE_JSONRPC_ERROR"

    def fake_missing(payload, token, session_id):  # noqa: ANN001
        return 200, {}, client.HttpMeta(status=200)

    with pytest.raises(AdapterError) as excinfo:
        client.start_session("tok", http=fake_missing)
    assert excinfo.value.code == "INITIALIZE_MISSING_RESULT"


def test_public_low_level_entries_block_tools_call_before_transport(monkeypatch) -> None:
    captured: dict = {}

    def fake_http(payload, token, session_id):  # noqa: ANN001
        captured.update(payload)
        return 200, {"result": {"content": []}}, client.HttpMeta(status=200)

    params = {"name": "queryDevices", "arguments": {}}
    payload = {"jsonrpc": "2.0", "method": "tools/call", "params": params}
    assert not hasattr(client, "call_tool")
    monkeypatch.setattr(client, "_direct_open", lambda *_args, **_kwargs: pytest.fail("HTTP reached"))
    for send in (
        lambda: client.rpc("tok", "tools/call", params, "sess", http=fake_http),
        lambda: client.mcp_post(payload, "tok", "sess", raw=fake_http),
        lambda: client.raw_post(payload, "tok", "sess"),
    ):
        with pytest.raises(AdapterError, match="tool policy"):
            send()
    assert not captured


def test_records_policy_stops_on_redirect_during_handshake(monkeypatch):
    calls = []

    def fake_http(payload, token, session_id):
        calls.append(payload["method"])
        if payload["method"] == "initialize":
            return 200, {"result": {}}, client.HttpMeta(status=200, session_id="fake")
        return 302, {}, client.HttpMeta(status=302)

    pin_sport_records(monkeypatch, _tool("querySportRecords"), RECORDS_SHAPE)
    install_http(monkeypatch, fake_http)
    with pytest.raises(AdapterError, match="HTTP 302"):
        client.call_readonly_records("tok", RECORDS_ARGUMENTS)
    assert calls == ["initialize", "notifications/initialized"]


def test_records_public_entries_reject_transport_and_pin_injection(monkeypatch):
    monkeypatch.setattr(client, "_wire_post", lambda *_a, **_kw: pytest.fail("HTTP reached"))
    for extra, value in (("http", object()), ("pinned", {})):
        with pytest.raises(TypeError, match=extra):
            client.call_readonly_records("tok", RECORDS_ARGUMENTS, **{extra: value})
        with pytest.raises(TypeError, match=extra):
            CorosMCPAdapter(**{extra: value})


def test_records_missing_complete_pin_stops_before_any_http(monkeypatch):
    monkeypatch.setitem(contract.SHAPES, "querySportRecords", RECORDS_SHAPE)
    monkeypatch.setattr(contract, "SPORT_RECORDS_FULL_TOOL_SHA256", None)
    monkeypatch.setattr(client, "_wire_post", lambda *_a, **_kw: pytest.fail("HTTP reached"))
    with pytest.raises(AdapterError) as exc:
        client.call_readonly_records("tok", RECORDS_ARGUMENTS)
    assert exc.value.code == "COROS_TOOL_GATE_REJECTED"


@pytest.mark.parametrize("scenario", ["full_schema_drift", "duplicate_key", "non_object_schema"])
def test_records_rejects_invalid_inventory_before_tools_call(monkeypatch, scenario):
    approved = _tool("querySportRecords")
    drifted = _tool("querySportRecords")
    drifted["inputSchema"]["minProperties"] = 4
    assert gate.sanitize_tool(approved) == gate.sanitize_tool(drifted)
    if scenario == "non_object_schema":
        approved["inputSchema"]["type"] = "array"
    pin_sport_records(monkeypatch, approved, RECORDS_SHAPE)
    calls = []

    def wire(payload, token, session_id, *, url):
        method = payload["method"]
        calls.append(method)
        assert url == client.DEFAULT_MCP_URL
        if method == "initialize":
            return 200, b'{"result":{}}', {"Mcp-Session-Id": "test"}
        if method == "notifications/initialized":
            return 202, b"", {}
        assert method == "tools/list" and session_id == "test"
        tool = drifted if scenario == "full_schema_drift" else approved
        body = json.dumps({"result": {"tools": [tool]}}).encode()
        if scenario == "duplicate_key":
            body = body.replace(b'"type": "object"', b'"type":"array","type":"object"', 1)
        return 200, body, {}

    monkeypatch.setattr(client, "_wire_post", wire)
    with pytest.raises(AdapterError) as exc:
        client.call_readonly_records("tok", RECORDS_ARGUMENTS)
    assert exc.value.code == "COROS_TOOL_GATE_REJECTED"
    assert calls == ["initialize", "notifications/initialized", "tools/list"]


# ---------------------------------------------------------------------------
# 工具门禁
# ---------------------------------------------------------------------------

def _tool(name: str = "queryDevices", *, read_only: object = True, destructive: object = False,
          param: str = "unused") -> dict:
    return {
        "name": name,
        "description": "d",
        "inputSchema": {"type": "object", "properties": {param: {"type": "string"}}, "required": []},
        "annotations": {"readOnlyHint": read_only, "destructiveHint": destructive},
    }


def test_verify_tools_accepts_allowed_read_only_tools() -> None:
    result = gate.verify_tools([_tool("queryDevices"), _tool("querySportRecords")])
    assert result.ok is True and result.violations == []
    assert set(result.hashes) == {"queryDevices", "querySportRecords"}
    assert all(len(h) == 64 for h in result.hashes.values())


def test_verify_tools_rejects_missing_tool() -> None:
    result = gate.verify_tools([_tool("queryDevices")])
    assert result.ok is False and gate.MISSING_TOOL in result.violations


@pytest.mark.parametrize(("read_only", "destructive", "expected"), [
    (False, False, gate.NOT_READ_ONLY),
    ("true", False, gate.NOT_READ_ONLY),
    (None, False, gate.NOT_READ_ONLY),
    (True, True, gate.DESTRUCTIVE_TOOL),
])
def test_verify_tools_rejects_unsafe_annotations(read_only, destructive, expected) -> None:
    result = gate.verify_tools([_tool("queryDevices", read_only=read_only, destructive=destructive)])
    assert result.ok is False and expected in result.violations


def test_verify_tools_pins_schema_hash() -> None:
    tool = _tool("queryDevices")
    digest = gate.schema_hash(gate.sanitize_tool(tool))
    assert gate.verify_tools([tool, _tool("querySportRecords")],
                             pinned={"queryDevices": digest}).ok is True

    changed = _tool("queryDevices", param="newParam")
    result = gate.verify_tools([changed], pinned={"queryDevices": digest})
    assert result.ok is False and gate.SCHEMA_HASH_MISMATCH in result.violations


# ---------------------------------------------------------------------------
# 响应门禁
# ---------------------------------------------------------------------------

def _body(text: str, *, extra: dict | None = None, is_error: bool = False,
          structured: object = "__absent__") -> dict:
    entry: dict = {"type": "text", "text": text}
    result: dict = {"isError": is_error, "content": [entry]}
    if structured != "__absent__":
        result["structuredContent"] = structured
    if extra:
        result.update(extra)
    return {"jsonrpc": "2.0", "result": result}


def test_parse_records_from_container_dict() -> None:
    body = _body(json.dumps({"data": [{"labelId": "a", "sportType": 100}], "total": 1}))
    outcome = gate.parse_records(body)
    assert outcome.ok is True and outcome.records == [{"labelId": "a", "sportType": 100}]


def test_parse_records_from_root_array() -> None:
    body = _body(json.dumps([{"labelId": "a"}, {"labelId": "b"}]))
    outcome = gate.parse_records(body)
    assert outcome.ok is True and len(outcome.records) == 2


@pytest.mark.parametrize(("text", "reason"), [
    ('{"data": []}', gate.EXTRA_CONTENT),
])
def test_parse_records_rejects_extra_content(text: str, reason: str) -> None:
    body = _body(text)
    body["result"]["content"].append({"type": "image", "data": "x"})
    outcome = gate.parse_records(body)
    assert outcome.ok is False and outcome.reason == reason


def test_parse_records_rejects_non_text_and_empty() -> None:
    body = {"result": {"content": [{"type": "image", "data": "x"}]}}
    assert gate.parse_records(body).reason == gate.NON_TEXT_CONTENT
    assert gate.parse_records({"result": {"content": [{"type": "text", "text": ""}]}}).reason == gate.EMPTY_TEXT


@pytest.mark.parametrize(("text", "reason"), [
    ("PLAIN-TEXT", gate.NOT_JSON),
    ("123", gate.JSON_SCALAR),
    ('"abc"', gate.NOT_JSON),
])
def test_parse_records_rejects_non_object_payloads(text: str, reason: str) -> None:
    assert gate.parse_records(_body(text)).reason == reason


def test_parse_records_supports_double_encoded_json_and_stops_at_two_layers() -> None:
    once = json.dumps({"data": [{"a": 1}]})
    twice = json.dumps(once)
    outcome = gate.parse_records(_body(twice))
    assert outcome.ok is True and outcome.json_layers == 2 and outcome.records == [{"a": 1}]

    thrice = json.dumps(twice)
    assert gate.parse_records(_body(thrice)).reason == gate.JSON_LAYERS_EXCEEDED


def test_parse_records_structured_content_must_match() -> None:
    payload = {"data": [{"a": 1}]}
    same = gate.parse_records(_body(json.dumps(payload), structured=payload))
    assert same.ok is True
    conflict = gate.parse_records(_body(json.dumps(payload), structured={"data": [{"a": 2}]}))
    assert conflict.reason == gate.STRUCTURED_CONFLICT
    non_container = gate.parse_records(_body(json.dumps(payload), structured="text"))
    assert non_container.reason == gate.STRUCTURED_NON_CONTAINER


@pytest.mark.parametrize(("body", "reason"), [
    ("not-a-dict", gate.NOT_OBJECT_BODY),
    ({"error": {"message": "boom"}}, gate.BODY_ERROR),
    ({"result": []}, gate.NO_RESULT),
    (_body('{"data": []}', is_error=True), gate.TOOL_ERROR),
    ({"result": {"content": []}}, gate.NO_CONTENT),
    ({"result": {"isError": False}}, gate.NO_CONTENT),
    (_body(json.dumps({"meta": {"n": 1}})), gate.RESPONSE_SHAPE_UNKNOWN),
    (_body(json.dumps({"data": [1, 2]})), gate.RECORD_NOT_OBJECT),
])
def test_parse_records_fail_closed_matrix(body, reason) -> None:
    assert gate.parse_records(body).reason == reason


def test_parse_records_does_not_interpret_or_guess_fields() -> None:
    raw = {"data": [{"labelId": "x", "sportType": 100, "distance": 12.5, "startTimestamp": 1700000000}]}
    outcome = gate.parse_records(_body(json.dumps(raw)))
    assert outcome.ok is True
    # Phase 1 不做任何单位/类型推断：键名与值原样返回
    assert outcome.records[0] == raw["data"][0]
