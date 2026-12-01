"""Owner-interactive MCP audits and the legacy COROS inventory launcher."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
import json
from pathlib import Path
import re
from secrets import token_hex
import sys
from uuid import uuid4

from app.adapters import coros_gate as gate, coros_mcp_client as client, garmin_mcp_client as garmin
from app.adapters import coros_retry as retry_policy
from app.adapters.base import AdapterError
from app.adapters.coros_audit_evidence import AcceptanceEvidence, PrivateEvidence
from app.adapters.coros_activity_detail_text import parse_detail_response
from app.adapters.coros_records_text import find_record, parse_records_response
from app.adapters.coros_contract import (
    ACTIVITY_TOOL_SCHEMA_HASHES,
    PINNED_SCHEMA_HASHES,
)
from app.adapters.real_acceptance_contract import acceptance_arguments, acceptance_tool, verify_descriptor

TOOL = "queryDevices"
MAX_LIST_PAGES = 6
DEVICE_CALL = "query_devices"
RECORDS_CALL = "query_sport_records"
DETAIL_CALL = "get_activity_detail"
LAP_CALL = "query_activity_lap_data"
SCHEMA_PROBE = "schema_probe"
RECORDS_TOOL = "querySportRecords"
DETAIL_TOOL = "getActivityDetail"
LAP_TOOL = "queryActivityLapData"
AUDIT_TOOLS = frozenset({TOOL, RECORDS_TOOL, DETAIL_TOOL, LAP_TOOL})


def _operation_tool(operation: str) -> str:
    return {
        DEVICE_CALL: TOOL,
        RECORDS_CALL: RECORDS_TOOL,
        DETAIL_CALL: DETAIL_TOOL,
        LAP_CALL: LAP_TOOL,
    }[operation]


def _tool_pin(tool: str) -> str | None:
    return PINNED_SCHEMA_HASHES.get(tool) or ACTIVITY_TOOL_SCHEMA_HASHES.get(tool)


def _validate_activity_arguments(arguments: dict) -> dict:
    if (not isinstance(arguments, dict)
            or set(arguments) != {"labelId", "sportType"}
            or type(arguments["labelId"]) is not str
            or not 1 <= len(arguments["labelId"]) <= 32
            or not arguments["labelId"].isdigit()
            or type(arguments["sportType"]) is not int
            or not 0 <= arguments["sportType"] <= 65535):
        raise ValueError("Invalid activity reference")
    return dict(arguments)



@dataclass(frozen=True, slots=True)
class DeviceApproval:
    approval_id: str
    tool: str
    full_tool_sha256: str | None
    purpose: str
    max_calls: int
    expires_utc: str
    evidence_directory: str
    evidence_identity: str
    endpoint: str
    operation: str = DEVICE_CALL

    normalized_schema_sha256: str | None = None
    arguments_json: str = "{}"

    def check_expiry(self) -> None:
        try:
            valid = datetime.fromisoformat(self.expires_utc) > datetime.now(UTC)
        except (ValueError, TypeError):
            valid = False
        if not valid:
            raise _blocked("AUDIT_APPROVAL_EXPIRED")


def _validate_approval_scope(approval: DeviceApproval, store: PrivateEvidence, operation: str) -> dict:
    acceptance = acceptance_tool(operation)
    if acceptance:
        tool, spec = acceptance
        pin = spec.normalized_sha256
        endpoint = garmin.DEFAULT_ENDPOINT if spec.vendor == "garmin" else client.DEFAULT_MCP_URL
    else:
        tool = TOOL if operation == SCHEMA_PROBE else _operation_tool(operation)
        pin = _tool_pin(tool)
        endpoint = client.DEFAULT_MCP_URL
    if (
        approval.tool != tool or (not acceptance and approval.tool not in AUDIT_TOOLS) or pin is None
        or not isinstance(approval.approval_id, str) or not re.fullmatch(r"[0-9a-f]{32}", approval.approval_id)
        or not isinstance(approval.purpose, str) or not 1 <= len(approval.purpose.strip()) <= 256
        or approval.operation != operation or type(approval.max_calls) is not int
        or approval.evidence_directory != str(store.root) or approval.evidence_identity != store.identity
        or approval.endpoint != endpoint
    ):
        raise _blocked("AUDIT_APPROVAL_SCOPE_INVALID")
    try:
        arguments = json.loads(approval.arguments_json, object_pairs_hook=client._object_pairs,
                               parse_constant=client._nonfinite)
        if acceptance:
            arguments = acceptance_arguments(tool, arguments)
        elif operation == RECORDS_CALL:
            arguments = client.validate_records_arguments(arguments)
            start = date.fromisoformat(arguments["startDate"])
            end = date.fromisoformat(arguments["endDate"])
            if (end - start).days > 6 or arguments["limit"] > 20:
                raise ValueError("Records acceptance scope exceeds seven days or twenty records")
        elif operation in (DETAIL_CALL, LAP_CALL):
            arguments = _validate_activity_arguments(arguments)
        elif arguments != {}:
            raise ValueError("Devices and inventory take no arguments")
    except (ValueError, TypeError, RecursionError, AdapterError):
        raise _blocked("AUDIT_APPROVAL_SCOPE_INVALID") from None
    if operation == SCHEMA_PROBE:
        if (approval.max_calls != 0 or approval.full_tool_sha256 is not None
                or approval.normalized_schema_sha256 is not None):
            raise _blocked("AUDIT_APPROVAL_SCOPE_INVALID")
    elif (approval.max_calls != 1 or not isinstance(approval.full_tool_sha256, str)
          or not re.fullmatch(r"[0-9a-f]{64}", approval.full_tool_sha256)
          or approval.normalized_schema_sha256 != pin
          or (acceptance and approval.full_tool_sha256 != spec.full_sha256)):
        raise _blocked("AUDIT_APPROVAL_SCOPE_INVALID")
    approval.check_expiry()
    return arguments


def _blocked(code: str) -> AdapterError:
    return AdapterError("MCP owner audit stopped", code=code, retryable=False)


def _confirm_in_console(approval: DeviceApproval, arguments: dict) -> None:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise _blocked("AUDIT_OWNER_CONSOLE_REQUIRED")
    scope = {
        "approval_id": approval.approval_id,
        "operation": approval.operation, "endpoint": approval.endpoint,
        "evidence_directory": approval.evidence_directory, "evidence_identity": approval.evidence_identity,
        "tool": approval.tool, "schema_sha256": approval.normalized_schema_sha256,
        "full_tool_sha256": approval.full_tool_sha256, "arguments": arguments,
        "purpose": approval.purpose, "expires_utc": approval.expires_utc,
        "max_calls": approval.max_calls,
    }
    phrase = "批准 " + token_hex(4)
    print(json.dumps(scope, ensure_ascii=False, indent=2))
    try:
        entered = input(f"请负责人本人输入本次审批短语「{phrase}」：")
    except (EOFError, OSError, KeyboardInterrupt):
        raise _blocked("AUDIT_OWNER_APPROVAL_REQUIRED") from None
    if entered != phrase:
        raise _blocked("AUDIT_OWNER_APPROVAL_REQUIRED")


def _launch(operation, access_token, evidence_directory, approval, *, store=None):
    acceptance = acceptance_tool(operation)
    is_garmin = acceptance is not None and acceptance[1].vendor == "garmin"
    if not is_garmin and (not isinstance(access_token, str) or not access_token.strip()):
        return {"state": "blocked", "error": "AUTH_REQUIRED", "approval_consumed": False}

    # The request machinery exists only inside the fixed launcher. The only
    # execution path below requires local confirmation and consumes the grant first.
    if store is None:
        store = PrivateEvidence(evidence_directory)

    class _AuditRun:
        def __init__(self):
            self.store = store
            self.approval = approval
            self.tool = acceptance[0] if acceptance else (
                _operation_tool(operation) if operation != SCHEMA_PROBE else TOOL
            )
            self.audit_id = uuid4().hex
            self.report = {
                "audit_id": self.audit_id, "tool": self.tool, "request_arguments": {},
                "approved_full_tool_sha256": None, "observed_full_tool_sha256": None,
                "normalized_schema_sha256": None,
                "approval_consumed": False,
                "state": "blocked", "error": None, "auto_accept_ready": False, "exchanges": [],
            }

        def exchange(self, method: str, params: dict, session_id: str | None = None):
            sequence = len(self.report["exchanges"]) + 1
            notification = method == "notifications/initialized"
            record = {
                "audit_id": self.audit_id, "sequence": sequence, "method": method, "tool": self.tool,
                "full_tool_sha256": self.approval.full_tool_sha256, "timestamp_utc": datetime.now(UTC).isoformat(),
                "http_status": None, "response_raw_sha256": None, "response_raw_bytes_len": None,
                "response_hash_basis": None, "raw_stored": False, "parse_state": "not_attempted",
            }
            path = f"{self.audit_id}-{sequence}"
            self.report["exchanges"].append(record)
            self.store.record(path + "-request.json", record)
            payload = {"jsonrpc": "2.0", "method": method}
            if not notification:
                payload.update(id=sequence, params=params)

            def post(request, session):
                if is_garmin:
                    return garmin.t10_raw_post(request, access_token, session, url=garmin.DEFAULT_ENDPOINT,
                                               complete_event=True)
                # 审计期间关闭传输重试：一次审计请求 = 一次真实往返，
                # 否则证据里会出现多条 exchange，把"重试"记成"多次请求"。
                with retry_policy.no_retry():
                    return client._fixed_coros_post(request, access_token, session)

            def capture(request, token, session):
                try:
                    if operation == SCHEMA_PROBE:
                        client._discovery_only(request.get("method"))
                    if method == "tools/call":
                        with client._owner_approved_call(self.approval.endpoint, params):
                            status, raw, headers = post(request, session)
                    else:
                        status, raw, headers = post(request, session)
                except TimeoutError:
                    raise _blocked("AUDIT_TIMEOUT") from None
                except Exception:
                    raise _blocked("AUDIT_TRANSPORT_FAILED") from None
                record.update(http_status=status, response_raw_sha256=client.sha256_bytes(raw),
                              response_raw_bytes_len=len(raw), response_hash_basis="raw_http_body")
                if is_garmin and "text/event-stream" in (client._header(headers, "Content-Type") or ""):
                    record["response_hash_basis"] = "raw_sse_event"
                self.store.save(path + ".bin", raw)
                record["raw_stored"] = True
                if (client._header(headers, "Content-Encoding") or "identity").lower() != "identity":
                    raise _blocked("AUDIT_CONTENT_ENCODING")
                return status, raw, headers

            try:
                if method == "tools/call":
                    if acceptance:
                        self.store.verify_approved_directory()
                    self.approval.check_expiry()
                    self.report["state"] = "call_attempted"
                status, body, meta = client._decode_exchange(payload, None, session_id, raw=capture,
                                                             parser=client._parse_strict_body)
                if status not in ((200, 202, 204) if notification else (200,)):
                    raise _blocked("AUDIT_DEVICE_HTTP_ERROR" if method == "tools/call" else "AUDIT_PROBE_HTTP_ERROR")
                if method != "initialize" and meta.session_id not in (None, session_id):
                    raise _blocked("AUDIT_SESSION_MISMATCH")
                if notification:
                    if record["response_raw_bytes_len"] != 0:
                        raise _blocked("AUDIT_NOTIFY_BODY")
                    record["parse_state"] = "empty"
                    return {}, meta.session_id
                if meta.decode_mode != "utf8" or body.get("audit_invalid_body"):
                    record["parse_state"] = "invalid_body"
                    raise _blocked("AUDIT_INVALID_BODY")
                if body.get("jsonrpc") != "2.0" or type(body.get("id")) is not int or body["id"] != sequence:
                    raise _blocked("AUDIT_RPC_MISMATCH")
                if "error" in body:
                    record["parse_state"] = "rpc_error"
                    raise _blocked("AUDIT_RPC_ERROR")
                result = body.get("result")
                if not isinstance(result, dict):
                    raise _blocked("AUDIT_INVALID_BODY")
                record["parse_state"] = "tool_error" if result.get("isError") else "result"
                if record["parse_state"] == "tool_error" and method != "tools/call":
                    raise _blocked("AUDIT_PROBE_RESULT_ERROR")
                return body, meta.session_id
            except AdapterError as exc:
                record["error"] = exc.code
                raise
            except OSError:
                record["error"] = "AUDIT_STORAGE_FAILED"
                raise
            finally:
                self.store.record(path + "-response.json", record)

        def list_target(self, session_id: str | None) -> dict:
            matches = []
            cursor = None
            seen = set()
            count = 0
            for _ in range(MAX_LIST_PAGES):
                body, _ = self.exchange("tools/list", {"cursor": cursor} if cursor else {}, session_id)
                result = body["result"]
                tools = result.get("tools")
                if not isinstance(tools, list) or not all(isinstance(tool, dict) for tool in tools):
                    raise _blocked("AUDIT_INVALID_TOOL_LIST")
                count += len(tools)
                matches.extend(tool for tool in tools if tool.get("name") == self.tool)
                cursor = result.get("nextCursor")
                if cursor is None or cursor == "":
                    break
                if not isinstance(cursor, str) or cursor in seen:
                    raise _blocked("AUDIT_INVALID_TOOL_LIST")
                seen.add(cursor)
            else:
                raise _blocked("AUDIT_TOOL_LIST_INCOMPLETE")
            if len(matches) != 1:
                raise _blocked("AUDIT_DEVICE_TOOL_COUNT")
            self.report["tool_count"] = count
            self.report["inventory_pages"] = len([record for record in self.report["exchanges"]
                                                   if record["method"] == "tools/list"])
            return matches[0]

        def run(self) -> None:
            body, session_id = self.exchange("initialize", {
                "protocolVersion": client.PROTOCOL_VERSION, "capabilities": {},
                "clientInfo": {"name": "RunnerData", "version": "0.5"},
            })
            if body["result"].get("protocolVersion") != client.PROTOCOL_VERSION:
                raise _blocked("AUDIT_PROTOCOL_VERSION")
            if is_garmin and not session_id:
                raise _blocked("AUDIT_SESSION_MISSING")
            self.exchange("notifications/initialized", {}, session_id)
            tool = self.list_target(session_id)
            try:
                full_digest = gate.full_tool_sha256(tool)
            except (ValueError, TypeError, UnicodeError, RecursionError):
                raise _blocked("AUDIT_INVALID_SCHEMA") from None
            self.report["observed_full_tool_sha256"] = full_digest
            if operation == SCHEMA_PROBE:
                if not isinstance(tool.get("inputSchema"), dict):
                    raise _blocked("AUDIT_INVALID_SCHEMA")
                self.store.record(self.audit_id + "-tool-definition.json", tool)
                self.report["definition_file"] = self.audit_id + "-tool-definition.json"
                self.report["collected_at_utc"] = datetime.now(UTC).isoformat()
                self.report["state"] = "schema_collected"
                return
            if full_digest != self.approval.full_tool_sha256:
                raise _blocked("AUDIT_FULL_SCHEMA_MISMATCH")
            if (operation == DEVICE_CALL and not gate.accepts_device_empty_arguments(tool)):
                raise _blocked("AUDIT_UNSUPPORTED_DEVICE_SCHEMA")
            if operation in (RECORDS_CALL, DETAIL_CALL, LAP_CALL) and (
                    not isinstance(tool.get("inputSchema"), dict)
                    or tool["inputSchema"].get("type") != "object"):
                raise _blocked("AUDIT_INVALID_SCHEMA")
            if acceptance:
                try:
                    digest = verify_descriptor(self.tool, acceptance[1], tool)
                except (TypeError, ValueError, AttributeError, RecursionError):
                    raise _blocked("AUDIT_INVALID_SCHEMA") from None
                if digest is None:
                    raise _blocked("AUDIT_TOOL_GATE_REJECTED")
                self.report["normalized_schema_sha256"] = digest
            else:
                check = gate.verify_tools([tool], required=(self.tool,),
                                          pinned={self.tool: self.approval.normalized_schema_sha256})
                self.report["normalized_schema_sha256"] = check.hashes.get(self.tool)
                if not check.ok:
                    raise _blocked("AUDIT_TOOL_GATE_REJECTED")
            body, _ = self.exchange("tools/call", {"name": self.tool, "arguments": self.report["request_arguments"]}, session_id)
            if acceptance:
                if body["result"].get("isError", False) is not False:
                    raise _blocked("AUDIT_TOOL_RESULT_ERROR")
                self.report["state"] = "review_required"
                return
            if operation == RECORDS_CALL:
                parsed = parse_records_response(body)
                self.report["result"] = parsed.as_report()
                if not parsed.ok:
                    raise _blocked("AUDIT_RECORDS_TEXT_" + (parsed.error or "INVALID"))
                self.store.save(self.audit_id + "-records-source-text.txt",
                                parsed.source_text.encode("utf-8"))
                self.store.save(self.audit_id + "-records-text.txt",
                                parsed.decoded_text.encode("utf-8"))
                self.store.record(self.audit_id + "-records-parse.json", {
                    **parsed.as_report(),
                    "records": [dict(record) for record in parsed.records],
                })
                self.report["record_count"] = len(parsed.records)
                self.report["records_text_sha256"] = parsed.decoded_text_sha256
                self.report["records_source_text_sha256"] = parsed.source_text_sha256
                self.report["target_record"] = find_record(
                    parsed.records, "480563699665371841", 103)
                self.report["state"] = "review_required"
                return
            if operation == DETAIL_CALL:
                detail = parse_detail_response(body)
                self.report["result"] = detail.as_report()
                if not detail.ok:
                    raise _blocked("AUDIT_DETAIL_TEXT_" + (detail.error or "INVALID"))
                self.report["state"] = "review_required"
                return
            _, failure, _, layers = gate.parse_payload(body)
            entries = body["result"].get("content")
            lengths = []
            if isinstance(entries, list):
                lengths = [len(entry["text"]) for entry in entries
                           if isinstance(entry, dict) and isinstance(entry.get("text"), str)]
            self.report["result"] = {
                "envelope_error": failure.reason if failure else None, "json_layers": layers,
                "content_text_lengths": lengths, "text_len": sum(lengths),
                "joined_text_len": sum(lengths) + max(0, len(lengths) - 1),
            }
            if failure:
                raise _blocked("AUDIT_DEVICE_ENVELOPE_REJECTED")
            self.report["state"] = "review_required"

    audit = _AuditRun()
    report = audit.report
    persist_final = False
    try:
        if type(approval) is not DeviceApproval:
            raise _blocked("AUDIT_APPROVAL_SCOPE_INVALID")
        store.preflight()
        arguments = _validate_approval_scope(approval, store, operation)
        report["request_arguments"] = arguments
        report["approved_normalized_schema_sha256"] = approval.normalized_schema_sha256
        report["operation"] = operation
        report["endpoint"] = approval.endpoint
        if store.already_consumed(approval.approval_id):
            raise _blocked("AUDIT_APPROVAL_USED")
        report["approved_full_tool_sha256"] = approval.full_tool_sha256
        # Prove durable save, hard-link support and readback before any HTTP.
        store.record(audit.audit_id + "-start.json", report)
        persist_final = True
        _confirm_in_console(approval, arguments)
        if acceptance:
            store.verify_approved_directory()
        approval.check_expiry()
        report["approved_at_utc"] = datetime.now(UTC).isoformat()
        store.consume(approval.approval_id, {
            "audit_id": audit.audit_id, "tool": audit.tool,
            "endpoint": approval.endpoint, "operation": approval.operation,
            "arguments": arguments, "purpose": approval.purpose, "expires_utc": approval.expires_utc,
            "normalized_schema_sha256": approval.normalized_schema_sha256,
            "full_tool_sha256": approval.full_tool_sha256, "timestamp_utc": report["approved_at_utc"],
            **({"approval_id": approval.approval_id, "max_calls": approval.max_calls,
                "evidence_directory": approval.evidence_directory,
                "evidence_identity": approval.evidence_identity,
                "approval_consumed": True} if acceptance else {}),
        })
        report["approval_consumed"] = True
        audit.run()
    except AdapterError as exc:
        report["error"] = exc.code
    except OSError:
        report["error"] = "AUDIT_STORAGE_FAILED"
    if report["error"] is not None and report["state"] == "call_attempted":
        report["state"] = "failed_after_attempt"
    if persist_final:
        try:
            store.record(audit.audit_id + "-report.json", report)
        except OSError:
            report["state"] = ("failed_after_attempt" if operation != SCHEMA_PROBE
                               and report["state"] != "blocked" else "blocked")
            report["error"] = "AUDIT_STORAGE_FAILED"
    return report


def audit_query_devices(*, access_token: str, evidence_directory: Path,
                        approval: DeviceApproval) -> dict:
    return _launch(DEVICE_CALL, access_token, evidence_directory, approval)


def resolve_audit_access_token(user_id: int, source_id: int, *, service=None):
    """显式审计入口的授权状态接线。

    只解析本地 OAuth 令牌；不调用 queryDevices/querySportRecords。调用方仍需
    原有 DeviceApproval、控制台确认和一次性授权。缺少授权时返回明确错误，
    不伪造 token，也不发起真实业务请求。
    """
    from app.services.coros_oauth import CorosOAuthError, CorosOAuthService

    try:
        return (service or CorosOAuthService()).get_access_token(int(user_id), int(source_id))
    except CorosOAuthError as exc:
        code = "AUTH_REQUIRED" if exc.code == "AUTH_REQUIRED" else "AUTH_EXPIRED"
        raise AdapterError(str(exc), code=code, retryable=False) from None


def audit_query_sport_records(*, access_token: str, evidence_directory: Path,
                              approval: DeviceApproval) -> dict:
    return _launch(RECORDS_CALL, access_token, evidence_directory, approval)


def audit_activity_detail(*, access_token: str, evidence_directory: Path,
                          approval: DeviceApproval) -> dict:
    return _launch(DETAIL_CALL, access_token, evidence_directory, approval)


def audit_activity_laps(*, access_token: str, evidence_directory: Path,
                        approval: DeviceApproval) -> dict:
    return _launch(LAP_CALL, access_token, evidence_directory, approval)


def collect_query_devices_schema(*, access_token: str, evidence_directory: Path,
                                 approval: DeviceApproval) -> dict:
    return _launch(SCHEMA_PROBE, access_token, evidence_directory, approval)


def audit_acceptance_tool(*, approval: DeviceApproval, evidence_directory: Path,
                          access_token: str | None = None) -> dict:
    """Owner-terminal entry point. Only accepts the V1 acceptance operations.

    Tokens, when supplied by the operator, are used in memory. This entry point
    never loads or refreshes credentials and never retries a business request.
    """
    if type(approval) is not DeviceApproval or acceptance_tool(approval.operation) is None:
        return {"state": "blocked", "error": "AUDIT_APPROVAL_SCOPE_INVALID", "approval_consumed": False}
    store = AcceptanceEvidence(evidence_directory)
    try:
        with store.pinned():
            return _launch(approval.operation, access_token, evidence_directory, approval, store=store)
    except (AdapterError, OSError):
        return {"state": "blocked", "error": "AUDIT_STORAGE_UNAVAILABLE", "approval_consumed": False}
