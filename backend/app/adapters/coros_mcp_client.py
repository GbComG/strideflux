"""COROS MCP 只读客户端（Phase 1）。

职责边界（刻意保持最小）：
- 只做「HTTP 传输 + MCP 会话 + JSON-RPC 外壳」；
- **不做**业务字段解析、单位换算、类型映射（那些在 Phase 2）；
- **不读写 Token 存储**：调用方传入 access token；Token 的加密/刷新属于授权模块；
- **不落盘、不打印**任何响应正文、Token 或 Authorization 头。

安全约束：
- 传输层永远先对**原始字节**求哈希，再解码；SSE 分支不回退成明文正文；
- 解析失败不抛异常原文（避免把服务端正文带进日志），只返回结构化错误标记；
- 所有对外 URL/协议版本集中在本模块常量，便于后续配置化。

与 Spike 的关系：本模块是 `backend/tmp_pytest/spike05/spike_c_oauth.py` 中
``mcp_post`` / ``rpc`` / ``start_session`` 的产品化搬移（逻辑一致、去掉 CLI 与打印），
Spike 继续作为审计证据保留，不被产品代码导入。
"""

from __future__ import annotations

import hashlib
import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlsplit

from app.adapters import coros_retry as retry
from app.adapters.base import AdapterError
from app.core import network
from app.core.coros_region import CorosRegion, DEFAULT_COROS_REGION
from app.services.mcp_owner_approval import ApprovalStopped, ProposedRead, active_flow

logger = logging.getLogger("runnerdata.coros_transport")

#: 最近一次传输实际尝试了几次（1 = 无重试）。供同步作业记录"重试了几次"。
_transport_attempts: ContextVar[int] = ContextVar("coros_transport_attempts", default=0)


def last_transport_attempts() -> int:
    return _transport_attempts.get()


#: COROS CN MCP 端点（与 Spike 实测目标一致；US/Global 未接入）。
DEFAULT_MCP_URL = DEFAULT_COROS_REGION.resource
_COROS_RESOURCES = frozenset(region.resource for region in CorosRegion)

#: MCP 协议版本（Spike initialize 实测通过）。
PROTOCOL_VERSION = "2025-06-18"

_DEFAULT_TIMEOUT_S = 60
_RUNNERDATA_META_PREFIX = "_runnerdata_"

#: FIT 配额拒绝的措辞（厂商原话实测："You have reached the daily limit of 50 activity FIT files."）。
#: 只用于分类，不当作额度声明：额度数字取自厂商文本本身。
FIT_QUOTA_WORDS = (
    "daily limit", "quota", "rate limit", "too many", "try again later",
    "上限", "配额", "限流", "次数已用完",
)

# Full and normalized pins from the verified COROS CN health inventory.
_HEALTH_PINS = {
    "querySleepOverview": (
        "097c732e8339316245eb479e9330f5de4d9f12ae2f62520ca9fe0686e5f4321a",
        "649e39ca9c4ee5b6140f0e7d02d458d92545263d0ff0bf6981d9170822bb3695",
    ),
    "querySleepHrv": (
        "149605fb0c4865592b280f18544ebdaf95f37f300d7ac5ee0be7406a6bb553b0",
        "fd4fe45726cb8905db4566eac310adf88260a43c6cccfb38a607c7228ae4b620",
    ),
    "queryFitnessAssessmentOverview": (
        "217a8934526dcd2265decbb4ebf7c23b4692a3c09310dbdfb9f67136c2485131",
        "c5f1ea5574c078dc616225ef7cf277c7f2c16524feb8081fb41a5ba551732154",
    ),
}

#: 传输层注入点：返回 (HTTP 状态, 原始响应字节, 响应头)。测试用 fake 实现。
RawTransport = Callable[[dict, str | None, str | None], tuple[int, bytes, Mapping[str, str]]]


@dataclass(slots=True)
class HttpMeta:
    """一次 HTTP 往返的审计元数据（不含任何响应正文）。"""

    status: int
    raw_sha256: str | None = None
    raw_bytes_len: int | None = None
    decoded_chars: int | None = None
    decode_mode: str | None = None
    content_type: str | None = None
    session_id: str | None = None

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "raw_sha256": self.raw_sha256,
            "raw_bytes_len": self.raw_bytes_len,
            "decoded_chars": self.decoded_chars,
            "decode_mode": self.decode_mode,
            "content_type": self.content_type,
            "session_id": self.session_id,
        }


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def decode_http_body(raw: bytes) -> tuple[str, str]:
    """先量字节、后解码：哈希永远针对原始 bytes（非法 UTF-8 用 replace 兜底）。"""
    try:
        return raw.decode("utf-8"), "utf8"
    except UnicodeDecodeError:
        return raw.decode("utf-8", "replace"), "utf8_replace"


def parse_body(raw_text: str, content_type: str) -> dict:
    """把响应文本解析成 dict；失败返回结构化错误标记，绝不回传正文。"""
    if "text/event-stream" in (content_type or "") or raw_text.lstrip().startswith("event:"):
        events = [line[5:].strip() for line in raw_text.splitlines() if line.startswith("data:")]
        for event in reversed(events):
            try:
                parsed = json.loads(event)
            except Exception:  # noqa: BLE001 - 解析边界
                continue
            return parsed if isinstance(parsed, dict) else {"error": "non_object_sse_event"}
        return {"error": "sse_parse_failed"}
    try:
        parsed = json.loads(raw_text)
    except Exception:  # noqa: BLE001 - 含 RecursionError
        return {"error": "non_json_response"}
    return parsed if isinstance(parsed, dict) else {"error": "non_object_response"}


def _object_pairs(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return result


def _nonfinite(_: str) -> None:
    raise ValueError("Non-finite JSON number")


def _parse_strict_body(raw_text: str, content_type: str) -> dict:
    """Require exactly one unambiguous JSON-RPC body, even when transported via SSE."""
    if not raw_text:
        return {}
    try:
        if "text/event-stream" in content_type.lower():
            lines = raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            data = []
            ended = False
            for line in lines:
                if not line:
                    ended = ended or bool(data)
                elif not line.startswith(":"):
                    if ended or (not line.startswith("data:") and line != "event: message"):
                        raise ValueError("Unexpected SSE event")
                    if line.startswith("data:"):
                        data.append(line[5:].removeprefix(" "))
            raw_text = "\n".join(data)
        body = json.loads(raw_text, object_pairs_hook=_object_pairs, parse_constant=_nonfinite)
    except (ValueError, RecursionError):
        return {"audit_invalid_body": True}
    return body if isinstance(body, dict) else {"audit_invalid_body": True}


class _RejectRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


#: Set for the duration of one transport call so the built-in transport can report the
#: exact moment it takes the request (``opener.open``), instead of the caller guessing it.
_accepting: ContextVar[Callable[[], None] | None] = ContextVar("mcp_accepting", default=None)


class _AcceptingOpener:
    """The transport acceptance point: announce the handoff, then hand over the request.

    ``accept`` runs here, immediately before the urllib opener takes the request, so the
    owner flow keeps transport admission right up to the handoff and never publishes a
    dispatch that the opener has not received. It runs on the thread that holds admission.
    """

    __slots__ = ("_opener", "_accept")

    def __init__(self, opener, accept: Callable[[], None]):
        self._opener = opener
        self._accept = accept

    def open(self, request, *, timeout):
        self._accept()
        return self._opener.open(request, timeout=timeout)


def _direct_open(request, *, timeout, accept: Callable[[], None] | None = None):
    if accept is None:
        return _open_http(request, timeout=timeout)
    if getattr(_open_http, "handoff_at_opener", False):
        # Keep admission until the opener below actually receives the request.
        token = _accepting.set(accept)
        try:
            return _open_http(request, timeout=timeout)
        finally:
            _accepting.reset(token)
    # A transport without the handoff protocol (a replaced or alternate client) can only
    # be accepted on entry; nothing between here and its call can be revoked anyway.
    accept()
    return _open_http(request, timeout=timeout)


def _open_http(request, *, timeout):
    # 只对 COROS MCP 端点使用统一代理；Garmin loopback 等其他链路保持直连。
    proxy_url = network.coros_proxy_url() if request.full_url in _COROS_RESOURCES else None
    # 未配置代理时用空映射显式禁用环境代理；HTTPSHandler 保留证书和主机名校验。
    opener = network.build_proxy_opener(proxy_url, _RejectRedirect())
    accept = _accepting.get()
    if accept is not None:
        opener = _AcceptingOpener(opener, accept)
    return opener.open(request, timeout=timeout)


#: This transport reports the handoff at ``opener.open`` rather than on call entry.
_open_http.handoff_at_opener = True


# Consumed at the wire. The audit launcher and the checked product dispatcher
# open separate, one-shot scopes.
_owner_request: ContextVar[tuple[str, str] | None] = ContextVar("mcp_owner_request", default=None)


@contextmanager
def _owner_approved_call(endpoint: str, params: dict):
    marker = _owner_request.set((endpoint, _approval_params(params)))
    try:
        yield
    finally:
        _owner_request.reset(marker)


def _approval_params(params: dict) -> str:
    return json.dumps(params, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _require_owner_approval(payload: dict, endpoint: str) -> None:
    if payload.get("method") in {"initialize", "notifications/initialized", "tools/list"}:
        return
    approved = _owner_request.get()
    if (payload.get("method") != "tools/call" or approved is None
            or approved != (endpoint, _approval_params(payload.get("params")))):
        raise AdapterError("此 MCP 业务请求需要负责人对当前工具和参数逐次批准",
                           code="OWNER_APPROVAL_REQUIRED", retryable=False)
    _owner_request.set(None)


def _open_wire(request, *, timeout: int, accept: Callable[[], None] | None = None):
    """Return ``(response, error)``. An HTTPError is a received response, not a failure."""
    try:
        if accept is None:
            return _direct_open(request, timeout=timeout), None
        return _direct_open(request, timeout=timeout, accept=accept), None
    except urllib.error.HTTPError as exc:
        return None, exc


@contextmanager
def _open_mcp_post(payload: dict, request, *, timeout: int):
    """Keep the read lifecycle open across the entry, the body read and the close.

    Yields ``(response, error)``; callers must consume and close the handle inside the
    block, so ``request_in_flight`` stays true until the response body has been read and
    released, including when the server answered with an error status.
    """
    _require_owner_approval(payload, request.full_url)
    flow = active_flow.get()
    if flow is not None:
        flow.check()
    if flow is None or payload.get("method") != "tools/call":
        yield _open_wire(request, timeout=timeout)
        return
    with flow.dispatch():
        yield flow.enter_transport(lambda accept: _open_wire(request, timeout=timeout, accept=accept))


def _dispatch_owner_read(provider, endpoint, name, arguments, discover, invoke):
    flow = active_flow.get()
    if flow is None:
        return invoke()
    flow.check()
    descriptor = discover()
    proposed = ProposedRead.from_tool(provider, endpoint, descriptor, arguments)
    if proposed.tool != name:
        raise AdapterError("MCP 工具名称已变更", code="MCP_APPROVAL_MISMATCH")
    approved = flow.request(proposed)
    before = flow.dispatched_reads
    try:
        # Discover again on the actual calling session after the owner's wait.
        if ProposedRead.from_tool(provider, endpoint, discover(), arguments) != proposed:
            raise AdapterError("MCP 工具或参数已变更，请重新确认", code="MCP_APPROVAL_MISMATCH")
        flow.consume(approved)
        params = {"name": name, "arguments": json.loads(proposed.arguments)}
        with _owner_approved_call(endpoint, params):
            result = invoke()
    except Exception as exc:
        flow.audit("MCP_APPROVAL_CALL_FAILED", {
            **approved, "reason": getattr(exc, "code", "INTERNAL_ERROR"),
            "dispatched": flow.dispatched_reads > before,
        })
        raise
    meta = result[1]
    flow.audit("MCP_APPROVAL_CALL_FINISHED", {**approved, "http_status": meta.status,
                                             "dispatched": flow.dispatched_reads > before,
                                             "response_sha256": meta.raw_sha256})
    return result


def _wire_post(
    payload: dict,
    token: str | None,
    session_id: str | None,
    *,
    url: str,
    timeout: int = _DEFAULT_TIMEOUT_S,
) -> tuple[int, bytes, Mapping[str, str]]:
    """执行一次 HTTP POST，返回原始字节（解码在调用方的 mcp_post 里做）。"""
    proxy_url = network.coros_proxy_url() if url in _COROS_RESOURCES else None
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL_VERSION,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                     method="POST", headers=headers)

    def attempt() -> tuple[int, bytes, Mapping[str, str]]:
        try:
            with _open_mcp_post(payload, request, timeout=timeout) as (response, error):
                if error is not None:
                    with error:
                        if proxy_url and error.code == 407:
                            raise AdapterError(
                                f"COROS 代理认证失败：{network.proxy_display(proxy_url)}",
                                code="COROS_PROXY_UNAVAILABLE",
                                retryable=False,
                            ) from None
                        return error.code, error.read(), error.headers or {}
                with response:
                    if response.geturl() != url:
                        raise AdapterError("Unexpected MCP endpoint", code="MCP_ENDPOINT_MISMATCH")
                    return response.status, response.read(), response.headers
        except (AdapterError, ApprovalStopped):
            raise
        except Exception as exc:  # noqa: BLE001 - 传输层统一收敛
            if proxy_url:
                raise AdapterError(
                    f"COROS 代理不可用：{network.proxy_display(proxy_url)}"
                    f"（{network.network_error_name(exc)}）",
                    code="COROS_PROXY_UNAVAILABLE",
                    retryable=True,
                ) from None
            raise AdapterError(f"COROS MCP 传输失败：{type(exc).__name__}",
                               code="TRANSPORT_ERROR", retryable=True) from None

    def decision(exc: BaseException) -> retry.RetryDecision:
        if isinstance(exc, AdapterError):
            return retry.error_decision(exc.code, bool(getattr(exc, "retryable", False)))
        return retry.RetryDecision(False, "")

    def note(used: int, reason: str, delay: float) -> None:
        # 只记录"重试了几次、为什么"，不记录 URL 查询串或任何正文。
        logger.info("coros_transport_retry", extra={"extra_fields": {
            "attempt": used, "reason": reason, "delay_s": round(delay, 3)}})
        _transport_attempts.set(used + 1)

    status, raw, response_headers, used = retry.run_with_retry(
        attempt,
        attempts=retry.ATTEMPT_CAP if retry.retry_allowed() else 1,
        on_retry=note, is_retryable_error=decision)
    _transport_attempts.set(used)
    return status, raw, response_headers


def _fixed_coros_post(payload: dict, token: str | None, session_id: str | None, *, timeout=_DEFAULT_TIMEOUT_S):
    if timeout == _DEFAULT_TIMEOUT_S:
        return _wire_post(payload, token, session_id, url=DEFAULT_MCP_URL)
    return _wire_post(payload, token, session_id, url=DEFAULT_MCP_URL, timeout=timeout)


def _require_garmin_loopback(url: str) -> None:
    target = urlsplit(url)
    if (target.scheme not in {"http", "https"} or target.hostname not in {"127.0.0.1", "::1"}
            or target.username is not None or target.password is not None):
        raise AdapterError("Garmin MCP endpoint must be a loopback address", code="MCP_ENDPOINT_MISMATCH")


def _garmin_loopback_post(payload, token, session_id, *, url, timeout):
    _require_garmin_loopback(url)
    return _wire_post(payload, token, session_id, url=url, timeout=timeout)


def _discovery_only(method) -> None:
    if method not in ("initialize", "notifications/initialized", "tools/list"):
        raise AdapterError("Use the COROS tool policy", code="COROS_TOOL_POLICY_REQUIRED")


def raw_post(payload, token, session_id, *, timeout=_DEFAULT_TIMEOUT_S):
    _discovery_only(payload.get("method"))
    return _wire_post(payload, token, session_id, url=DEFAULT_MCP_URL, timeout=timeout)


def _decode_exchange(
    payload: dict,
    token: str | None,
    session_id: str | None,
    *,
    raw: RawTransport,
    parser: Callable[[str, str], dict] | None = None,
) -> tuple[int, dict, HttpMeta]:
    """一次完整往返：原始字节 → 哈希/长度 → 解码 → 解析。"""
    status, raw_bytes, headers = raw(payload, token, session_id)
    raw_sha256 = sha256_bytes(raw_bytes)
    raw_text, decode_mode = decode_http_body(raw_bytes)
    meta = HttpMeta(
        status=status,
        raw_sha256=raw_sha256,
        raw_bytes_len=len(raw_bytes),
        decoded_chars=len(raw_text),
        decode_mode=decode_mode,
        content_type=_header(headers, "Content-Type"),
        session_id=_header(headers, "Mcp-Session-Id"),
    )
    return status, (parser or parse_body)(raw_text, meta.content_type or ""), meta


def mcp_post(payload, token, session_id, *, raw=raw_post, parser=None):
    _discovery_only(payload.get("method"))
    return _decode_exchange(payload, token, session_id, raw=raw, parser=parser)


def rpc(
    token: str | None,
    method: str,
    params: dict | None = None,
    session_id: str | None = None,
    *,
    http: Callable[..., tuple[int, dict, HttpMeta]] = mcp_post,
    request_id: int | None = None,
) -> tuple[dict, HttpMeta]:
    _discovery_only(method)
    return _rpc(token, method, params, session_id, http=http, request_id=request_id)


def _rpc(token, method, params, session_id, *, http, request_id=None):
    payload: dict = {"jsonrpc": "2.0", "id": request_id if request_id is not None else 1, "method": method}
    if params is not None:
        payload["params"] = params
    status, body, meta = http(payload, token, session_id)
    return body, meta


def _header(headers: object, name: str) -> str | None:
    """读取 HTTP 响应头，兼容 dict / HTTPMessage / 其他 headers 对象。

    ``email.message.Message``（urllib 返回的 ``HTTPMessage``）不满足
    ``collections.abc.Mapping``，但提供大小写不敏感的 ``get()``；因此不能再用
    ``isinstance(headers, Mapping)`` 作为读取前置条件。
    """
    if headers is None:
        return None

    getter = getattr(headers, "get", None)
    if callable(getter):
        try:
            value = getter(name)
        except (KeyError, TypeError):
            value = None
        if value is not None:
            text = str(value).strip()
            if text:
                return text

    items = getattr(headers, "items", None)
    if callable(items):
        for key, value in items():
            if str(key).lower() == name.lower():
                text = str(value).strip()
                if text:
                    return text
    return None


def start_session(
    token: str | None,
    *,
    http: Callable[..., tuple[int, dict, HttpMeta]] = mcp_post,
    protocol_version: str = PROTOCOL_VERSION,
    client_name: str = "RunnerData",
    client_version: str = "0.5",
) -> tuple[str | None, None]:
    """MCP initialize + notifications/initialized。

    返回 ``(session_id | None, None)``；协议/HTTP 失败抛 ``AdapterError``。
    401 不在这里刷新 Token（刷新属于授权模块），交由调用方决定。
    """
    body, meta = rpc(token, "initialize", {
        "protocolVersion": protocol_version,
        "capabilities": {},
        "clientInfo": {"name": client_name, "version": client_version},
    }, None, http=http)
    if meta.status == 401:
        raise AdapterError("COROS MCP 需要重新授权（HTTP 401）", code="AUTH_EXPIRED", retryable=False)
    if meta.status != 200:
        raise AdapterError(f"COROS MCP initialize 失败（HTTP {meta.status}）",
                           code=f"INITIALIZE_HTTP_{meta.status}", retryable=meta.status >= 500)
    if body.get("error"):
        raise AdapterError("COROS MCP initialize 返回 JSON-RPC 错误", code="INITIALIZE_JSONRPC_ERROR")
    if not isinstance(body.get("result"), dict):
        raise AdapterError("COROS MCP initialize 缺少 result", code="INITIALIZE_MISSING_RESULT")

    session_id = meta.session_id
    notify_status, _, _ = http({"jsonrpc": "2.0", "method": "notifications/initialized"}, token, session_id)
    if notify_status not in (200, 202, 204):
        raise AdapterError(f"COROS MCP initialized 通知失败（HTTP {notify_status}）",
                           code=f"INITIALIZED_HTTP_{notify_status}", retryable=notify_status >= 500)
    return session_id, None


def check_oauth_connection(token: str, region: CorosRegion) -> None:
    """Bounded OAuth connection check using only the MCP handshake."""
    if not isinstance(region, CorosRegion):
        raise AdapterError("Unexpected MCP endpoint", code="MCP_ENDPOINT_MISMATCH")

    def raw(payload, bearer, session_id):
        _discovery_only(payload.get("method"))
        return _wire_post(payload, bearer, session_id, url=region.resource, timeout=8)

    def http(payload, bearer, session_id):
        return mcp_post(payload, bearer, session_id, raw=raw)

    start_session(token, http=http)


def _invoke_checked_tool(token, name, arguments, session_id, *, http, request_id=None):
    return _rpc(token, "tools/call", {"name": name, "arguments": arguments}, session_id,
                http=http, request_id=request_id)


def validate_records_arguments(arguments: dict) -> dict:
    """Validate and copy the supported records arguments."""
    try:
        if not isinstance(arguments, dict):
            raise ValueError("Expected an argument object")
        arguments = dict(arguments)
        allowed = {"startDate", "endDate", "limit", "sportTypeCodes"}
        required = {"startDate", "endDate", "limit"}
        if (not required <= set(arguments) or set(arguments) - allowed
                or type(arguments["limit"]) is not int or not 1 <= arguments["limit"] <= 500):
            raise ValueError("Unexpected argument shape")
        start, end = (arguments[key] for key in ("startDate", "endDate"))
        if (type(start) is not str or type(end) is not str or len(start) != 8 or len(end) != 8
                or not start.isascii() or not end.isascii()
                or not start.isdigit() or not end.isdigit() or date.fromisoformat(start) > date.fromisoformat(end)):
            raise ValueError("Invalid date window")
        codes = arguments.get("sportTypeCodes")
        if codes is not None:
            if (not isinstance(codes, list) or not 1 <= len(codes) <= 8
                    or any(type(code) is not int or not 1 <= code <= 65535 for code in codes)
                    or len(set(codes)) != len(codes)):
                raise ValueError("Invalid sport type codes")
            arguments["sportTypeCodes"] = list(codes)
    except (ValueError, TypeError, AttributeError):
        raise AdapterError("Invalid COROS records arguments", code="COROS_TOOL_ARGUMENTS_INVALID") from None
    return arguments


def call_readonly_records(token: str, arguments: dict, *, production: bool = False) -> tuple[dict, HttpMeta]:
    """Issue the existing read-only records operation after a fresh, complete inventory."""
    return _open_readonly_tool(token, "querySportRecords", production=production)(validate_records_arguments(arguments))


def call_activity_tool(token: str, tool: str, refs: list[tuple[str, int]], *,
                       production: bool = False) -> Iterator[tuple[dict, HttpMeta]]:
    """Read one bounded batch of verified activity details or laps in the same session."""
    from app.adapters import coros_contract as contract

    if tool not in contract.ACTIVITY_TOOL_SCHEMA_HASHES:
        raise AdapterError("Unknown COROS activity tool", code="COROS_TOOL_GATE_REJECTED")
    refs = tuple(refs)
    if (not 1 <= len(refs) <= contract.MAX_ENRICHMENT_ACTIVITIES
            or any(type(label) is not str or not label.strip() or type(sport) is not int
                   for label, sport in refs)):
        raise AdapterError("Invalid COROS activity identifiers", code="COROS_TOOL_ARGUMENTS_INVALID")
    invoke = _open_readonly_tool(token, tool, production=production)
    for label, sport in refs:
        yield invoke({"labelId": label, "sportType": sport})


def _fit_error_text(result: Any) -> str:
    """取出 FIT 工具的拒绝原因文本（厂商会把人话放在 content[0].text 里）。"""
    if not isinstance(result, dict):
        return ""
    content = result.get("content")
    if not isinstance(content, list):
        return ""
    for entry in content:
        if isinstance(entry, dict) and entry.get("type") == "text":
            value = entry.get("text")
            if isinstance(value, str) and value.strip():
                return " ".join(value.split())[:300]
    return ""


def call_activity_fit_file(token: str, label_id: str, sport_type: int, *,
                           production: bool = True) -> tuple[bytes, HttpMeta]:
    """下载一次活动的 FIT 二进制。

    响应形状与 detail/lap 不同（实测 2026-12-01）：
    ``content = [ {type:text, 提示自行解析}, {type:resource, resource.blob:<base64>} ]``。
    这里严格校验：必须正好两条、第二条是 octet-stream 资源、blob 可 base64 解码且非空。

    配额拒绝（实测 2026-12-01）：HTTP 200 + ``isError:true``，
    ``content=[{type:text,text:"You have reached the daily limit of 50 activity FIT files..."}]``。
    厂商原话必须原样上抛，否则调用方无法区分"配额用尽"和"这条活动没有 FIT"，
    会继续按条重刷，把剩余活动全部记成失败并继续消耗请求。
    """
    import base64

    from app.adapters import coros_contract as contract

    if type(label_id) is not str or not label_id.strip() or type(sport_type) is not int:
        raise AdapterError("Invalid COROS activity identifiers", code="COROS_TOOL_ARGUMENTS_INVALID")
    invoke = _open_readonly_tool(token, contract.FIT_TOOL, production=production)
    body, meta = invoke({"labelId": label_id, "sportType": sport_type})
    if meta.status != 200:
        raise AdapterError(f"COROS FIT download failed (HTTP {meta.status})",
                           code=f"COROS_FIT_HTTP_{meta.status}", retryable=meta.status >= 500)
    result = body.get("result") if isinstance(body, dict) else None
    if not isinstance(result, dict) or result.get("isError") is not False:
        detail = _fit_error_text(result)
        if detail and any(word in detail.lower() for word in FIT_QUOTA_WORDS):
            raise AdapterError(f"COROS FIT 下载配额已用尽：{detail}",
                               code="COROS_FIT_QUOTA_EXHAUSTED", retryable=False)
        if detail:
            raise AdapterError(f"COROS FIT 下载被拒绝：{detail}",
                               code="COROS_FIT_DOWNLOAD_REJECTED", retryable=False)
        raise AdapterError("Invalid COROS FIT envelope", code="GATE_TOOL_ERROR")
    content = result.get("content")
    if not isinstance(content, list) or len(content) != 2:
        raise AdapterError("Unexpected COROS FIT content", code="GATE_EXTRA_CONTENT")
    entry = content[1]
    if not isinstance(entry, dict) or entry.get("type") != "resource":
        raise AdapterError("COROS FIT payload is not a resource", code="GATE_NON_TEXT_CONTENT")
    resource = entry.get("resource")
    if not isinstance(resource, dict):
        raise AdapterError("COROS FIT resource malformed", code="GATE_NON_TEXT_CONTENT")
    if resource.get("mimeType") != "application/octet-stream":
        raise AdapterError("Unexpected COROS FIT mime type", code="GATE_NON_TEXT_CONTENT")
    blob = resource.get("blob")
    if not isinstance(blob, str) or not blob:
        raise AdapterError("COROS FIT blob missing", code="GATE_EMPTY_TEXT")
    try:
        data = base64.b64decode(blob, validate=True)
    except (ValueError, TypeError):
        raise AdapterError("COROS FIT blob is not base64", code="GATE_NOT_JSON") from None
    if len(data) < 32:
        raise AdapterError("COROS FIT blob too short", code="GATE_EMPTY_TEXT")
    return data, meta


def call_sleep_overview(token: str, since: date, until: date) -> tuple[dict, HttpMeta]:
    """Use the pinned read-only COROS sleep inventory and existing owner scope."""
    if not 0 <= (until - since).days <= 6:
        raise AdapterError("Invalid COROS sleep window", code="COROS_TOOL_ARGUMENTS_INVALID")
    invoke = _open_readonly_tool(token, "querySleepOverview", production=True)
    return invoke({"startDate": since.strftime("%Y%m%d"), "endDate": until.strftime("%Y%m%d")})


def call_sleep_hrv(token: str, since: date, until: date) -> tuple[dict, HttpMeta]:
    """Use the pinned COROS sleep-HRV tool with the same bounded window policy."""
    if not 0 <= (until - since).days <= 6:
        raise AdapterError("Invalid COROS sleep HRV window", code="COROS_TOOL_ARGUMENTS_INVALID")
    invoke = _open_readonly_tool(token, "querySleepHrv", production=True)
    return invoke({"startDate": since.strftime("%Y%m%d"), "endDate": until.strftime("%Y%m%d")})


def call_fitness_assessment(token: str) -> tuple[dict, HttpMeta]:
    """Use the pinned COROS fitness-assessment snapshot tool (takes no arguments)."""
    invoke = _open_readonly_tool(token, "queryFitnessAssessmentOverview", production=True)
    return invoke({})


def _open_readonly_tool(token: str, tool: str, *, production: bool) -> Callable[[dict], tuple[dict, HttpMeta]]:
    from app.adapters import coros_contract as contract, coros_gate as gate

    raw = _fixed_coros_post
    if tool == "querySportRecords" and tool in gate.ALLOWED_TOOLS:
        shape = contract.PRODUCTION_RECORDS_SHAPE if production else contract.SHAPES[tool]
        if not shape.verified:
            raise AdapterError("COROS records contract is unverified", code="GATE_SHAPE_UNVERIFIED")
        full_pin = (contract.PRODUCTION_RECORDS_FULL_SHA256 if production
                    else contract.SPORT_RECORDS_FULL_TOOL_SHA256)
        normalized_pin = contract.PINNED_SCHEMA_HASHES.get(tool)
    elif production and tool in _HEALTH_PINS:
        full_pin, normalized_pin = _HEALTH_PINS[tool]
    elif tool == contract.FIT_TOOL:
        # 二进制资源通道：只钉指纹，不走"行数据"契约（返回的是 base64 blob）。
        full_pin = contract.FIT_TOOL_FULL_SHA256
        normalized_pin = contract.FIT_TOOL_SCHEMA_HASHES.get(tool)
    else:
        spec = contract.verified_activity_tool(tool, production=production)
        if spec is None:
            raise AdapterError("COROS activity contract is unverified", code="GATE_SHAPE_UNVERIFIED")
        full_pin = spec.full_tool_sha256
        normalized_pin = contract.ACTIVITY_TOOL_SCHEMA_HASHES[tool]

        def raw(payload, token, session_id):
            return _fixed_coros_post(payload, token, session_id, timeout=10)

    if not full_pin or not normalized_pin:
        raise AdapterError("COROS tool schema is unverified", code="COROS_TOOL_GATE_REJECTED")

    def http(payload, token, session_id):
        parser = _parse_strict_body if payload["method"] == "tools/list" or production else None
        status, body, meta = _decode_exchange(payload, token, session_id, raw=raw, parser=parser)
        if production and payload["method"] == "tools/call" and status == 200:
            if (meta.decode_mode != "utf8" or body.get("jsonrpc") != "2.0"
                    or type(body.get("id")) is not int or body["id"] != payload["id"]
                    or "error" in body):
                raise AdapterError("Invalid COROS business response envelope", code="COROS_RPC_MISMATCH")
        return status, body, meta

    session_id, _ = start_session(token, http=http)

    def discover():
        return _verified_read_descriptor(token, session_id, http, tool, full_pin, normalized_pin)

    # Legacy and audited callers retain their existing discovery and wire gate.
    if active_flow.get() is None:
        discover()

    def invoke(arguments: dict) -> tuple[dict, HttpMeta]:
        return _dispatch_owner_read(
            "coros", DEFAULT_MCP_URL, tool, arguments, discover,
            lambda: _invoke_checked_tool(token, tool, arguments, session_id, http=http),
        )

    return invoke


def _verified_read_descriptor(token, session_id, http, tool, full_pin, normalized_pin) -> dict:
    from app.adapters import coros_gate as gate

    matches = []
    cursor = None
    seen = set()
    for _ in range(6):
        body, meta = rpc(token, "tools/list", {"cursor": cursor} if cursor else {}, session_id, http=http)
        result = body.get("result")
        tools = result.get("tools") if isinstance(result, dict) else None
        if (meta.status != 200 or meta.decode_mode != "utf8" or "error" in body
                or not isinstance(tools, list)
                or not all(isinstance(item, dict) for item in tools)):
            raise AdapterError("Invalid COROS inventory", code="COROS_TOOL_GATE_REJECTED")
        matches.extend(item for item in tools if item.get("name") == tool)
        cursor = result.get("nextCursor")
        if cursor in (None, ""):
            break
        if not isinstance(cursor, str) or cursor in seen:
            raise AdapterError("Invalid COROS inventory cursor", code="COROS_TOOL_GATE_REJECTED")
        seen.add(cursor)
    else:
        raise AdapterError("Incomplete COROS inventory", code="COROS_TOOL_GATE_REJECTED")
    try:
        schema = matches[0].get("inputSchema") if len(matches) == 1 else None
        if (not isinstance(schema, dict) or schema.get("type") != "object"
                or gate.full_tool_sha256(matches[0]) != full_pin
                or not gate.verify_tools(matches, required=(tool,), pinned={tool: normalized_pin}).ok):
            raise AdapterError("COROS inventory gate rejected the tool", code="COROS_TOOL_GATE_REJECTED")
    except (TypeError, ValueError, AttributeError, UnicodeError, RecursionError):
        raise AdapterError("Invalid COROS tool definition", code="COROS_TOOL_GATE_REJECTED") from None
    return matches[0]


__all__ = [
    "DEFAULT_MCP_URL",
    "PROTOCOL_VERSION",
    "HttpMeta",
    "RawTransport",
    "call_activity_tool",
    "call_readonly_records",
    "decode_http_body",
    "mcp_post",
    "parse_body",
    "raw_post",
    "rpc",
    "sha256_bytes",
    "start_session",
]
