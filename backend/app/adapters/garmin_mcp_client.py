"""Garmin MCP 只读客户端（HTTP / streamable-http）。

复用经过校验的 JSON-RPC 和响应解析。Garmin 请求使用独立的回环传输，
COROS 公开接口保持其固定端点和工具策略。

安全边界（与 COROS 客户端一致）：
- 不读写 Token、不打印响应正文；
- 只保留字节长度与 SHA-256 作为审计元数据；
- Garmin 官方 HTTP 传输在 loopback 上不做鉴权，因此默认 token=None，
  绝不把任何凭据拼进请求头。

**本轮不发起真实请求**：真实 `urlopen` 只在产品运行、用户在界面上主动
"测试连接 / 同步"时才会发生；测试一律注入 fake 传输。
"""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from app.adapters import coros_mcp_client as transport
from app.adapters.base import AdapterError
from app.services.mcp_owner_approval import ApprovalStopped

#: 本机既有部署的默认地址（历史环境记录）。实际端口须与运行的 MCP 服务一致，
#: 因此该值只作为默认值，生产一律来自数据源配置。
DEFAULT_ENDPOINT = "http://127.0.0.1:8771/mcp"
DEFAULT_TIMEOUT_S = 60
CLIENT_NAME = "RunnerData"
CLIENT_VERSION = "1.5"

#: SSE 事件读取上限，防止异常服务端无限推流。
MAX_SSE_EVENT_BYTES = 4 * 1024 * 1024

#: 兼容 coros_mcp_client 的 http 注入签名：``(payload, token, session_id) -> (status, dict, HttpMeta)``。
HttpCall = Callable[..., tuple[int, dict, transport.HttpMeta]]


def _read_response(response, content_type: str, *, complete_event: bool = False) -> bytes:
    """Read one JSON body, or exactly one SSE data event.

    The local Garmin MCP (FastMCP streamable-http) keeps the SSE connection open
    after the JSON-RPC event; ``response.read()`` therefore blocks until timeout.
    Reading until the first ``data:`` line is sufficient for one request and
    avoids changing the shared COROS transport.
    """
    if "text/event-stream" not in (content_type or ""):
        return response.read()
    chunks: list[bytes] = []
    total = 0
    data_seen = False
    while True:
        line = response.readline(MAX_SSE_EVENT_BYTES - total + 1)
        if not line:
            break
        chunks.append(line)
        total += len(line)
        if total > MAX_SSE_EVENT_BYTES:
            raise AdapterError(
                "Garmin MCP SSE 事件超过读取上限",
                code="TRANSPORT_EVENT_TOO_LARGE",
            )
        if line.startswith(b"data:"):
            data_seen = True
            if not complete_event:
                break
        if complete_event and data_seen and not line.rstrip(b"\r\n"):
            break
    return b"".join(chunks)


def t10_raw_post(
    payload: dict,
    token: str | None,
    session_id: str | None,
    *,
    url: str = DEFAULT_ENDPOINT,
    timeout: int = DEFAULT_TIMEOUT_S,
    complete_event: bool = False,
) -> tuple[int, bytes, Mapping[str, str]]:
    """Garmin 回环 POST：JSON 读完整响应，SSE 读首个 data 事件。"""
    transport._require_garmin_loopback(url)
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": transport.PROTOCOL_VERSION,
        "Connection": "close",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        method="POST", headers=headers,
    )
    try:
        with transport._open_mcp_post(payload, request, timeout=timeout) as (response, error):
            if error is not None:
                # HTTPError is a file-like response: read and close it inside the lease.
                with error:
                    return error.code, error.read(), error.headers or {}
            with response:
                if response.geturl() != url:
                    raise AdapterError("Unexpected Garmin MCP endpoint", code="MCP_ENDPOINT_MISMATCH")
                return (
                    response.status,
                    _read_response(response, response.headers.get("Content-Type") or "",
                                   complete_event=complete_event),
                    response.headers,
                )
    except (AdapterError, ApprovalStopped):
        raise
    except Exception as exc:  # noqa: BLE001 - 传输层统一收敛
        raise AdapterError(f"Garmin MCP 传输失败：{type(exc).__name__}",
                           code="TRANSPORT_ERROR", retryable=True) from None


def make_http(
    endpoint: str, *,
    timeout: int = DEFAULT_TIMEOUT_S,
    token: str | None = None,
    raw: transport.RawTransport | None = None,
) -> HttpCall:
    """绑定支持 JSON 和 SSE 的 Garmin 回环传输。

    ``token`` 只在调用方已经拿到凭据时传入；本模块不读取、不缓存、不落盘。

    ``raw`` 严格保持 ``RawTransport`` 声明的三参数契约
    ``(payload, token, session_id) -> (status, bytes, headers)``。
    端点与超时由本函数绑定在闭包里，注入的 Fake 传输不需要感知 URL 参数；
    默认使用 Garmin 回环传输，并保留现有属主业务请求审批。
    """
    if raw is None:
        def _raw(payload: dict, caller_token: str | None,
                 session_id: str | None) -> tuple[int, bytes, Mapping[str, str]]:
            return t10_raw_post(payload, caller_token, session_id, url=endpoint, timeout=timeout)
        raw = _raw

    def http(payload: dict, caller_token: str | None,
             session_id: str | None) -> tuple[int, dict, transport.HttpMeta]:
        # 以调用方传入的 token 为准（GarminSession 会把自身 token 传进来）；
        # 闭包 token 只作为未显式传入时的兜底。
        return transport._decode_exchange(payload, caller_token or token, session_id, raw=raw)

    return http


def make_t10_http(
    endpoint: str, *,
    timeout: int = DEFAULT_TIMEOUT_S,
    token: str | None = None,
    raw: transport.RawTransport | None = None,
) -> HttpCall:
    """T10 装配入口，与活动同步共用 Garmin 回环传输。"""
    return make_http(endpoint, timeout=timeout, token=token, raw=raw)


@dataclass
class GarminSession:
    """一次数据源会话：initialize 一次，后续调用复用 ``Mcp-Session-Id``。"""

    http: HttpCall
    endpoint: str = DEFAULT_ENDPOINT
    protocol_version: str = transport.PROTOCOL_VERSION
    #: 由调用方提供（授权模块接线后的 Bearer Token）；None 表示未授权。
    token: str | None = field(default=None, repr=False)
    session_id: str | None = field(default=None, init=False)
    initialized: bool = field(default=False, init=False)
    initialize_count: int = field(default=0, init=False)

    # ---------------------------------------------------------------- 会话
    def ensure(self) -> str | None:
        if self.initialized and self.session_id:
            return self.session_id
        body, meta = transport.rpc(
            self.token, "initialize",
            {
                "protocolVersion": self.protocol_version,
                "capabilities": {},
                "clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
            },
            None, http=self.http,
        )
        if meta.status == 401:
            raise AdapterError("Garmin MCP 需要鉴权（HTTP 401）", code="AUTH_REQUIRED")
        if meta.status != 200:
            raise AdapterError(f"Garmin MCP initialize 失败（HTTP {meta.status}）",
                               code=f"INITIALIZE_HTTP_{meta.status}", retryable=meta.status >= 500)
        if body.get("error"):
            raise AdapterError("Garmin MCP initialize 返回 JSON-RPC 错误", code="INITIALIZE_JSONRPC_ERROR")
        if not isinstance(body.get("result"), dict):
            raise AdapterError("Garmin MCP initialize 缺少 result", code="INITIALIZE_MISSING_RESULT")
        if not meta.session_id:
            raise AdapterError(
                "Garmin MCP initialize 未返回 Mcp-Session-Id；"
                "非 Stateless 会话无法在后续请求中复用",
                code="SESSION_ID_MISSING",
            )

        notify_status, _, _ = self.http(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}, self.token, meta.session_id
        )
        if notify_status >= 400:
            raise AdapterError(f"Garmin MCP initialized 通知失败（HTTP {notify_status}）",
                               code=f"INITIALIZED_HTTP_{notify_status}", retryable=notify_status >= 500)
        self.session_id = meta.session_id
        self.initialized = True
        self.initialize_count += 1
        return self.session_id

    def reset(self) -> None:
        self.session_id = None
        self.initialized = False

    # ------------------------------------------------------------ 协议动作
    def rpc(self, method: str, params: dict | None = None,
            session_id: str | None = None) -> tuple[dict, transport.HttpMeta]:
        return transport.rpc(self.token, method, params, session_id, http=self.http)

    def tools_list(self) -> tuple[list[dict], list[str]]:
        """``tools/list``（支持 nextCursor 翻页，最多 6 页）。"""
        session_id = self.ensure()
        tools: list[dict] = []
        cursor: str | None = None
        for _ in range(6):
            params = {"cursor": cursor} if cursor else {}
            body, meta = self.rpc("tools/list", params, session_id)
            if meta.status != 200:
                raise AdapterError(f"Garmin MCP tools/list 失败（HTTP {meta.status}）",
                                   code=f"TOOLS_LIST_HTTP_{meta.status}", retryable=meta.status >= 500)
            if body.get("error"):
                raise AdapterError("Garmin MCP tools/list 返回 JSON-RPC 错误", code="TOOLS_LIST_JSONRPC_ERROR")
            result = body.get("result") or {}
            for tool in result.get("tools") or []:
                tools.append(tool)
            cursor = result.get("nextCursor")
            if not cursor:
                return tools, []
        return tools, ["TOOLS_LIST_TOO_MANY_PAGES"]

    def call_tool(self, name: str, arguments: dict | None = None, *,
                  guard: Callable[[], None] | None = None) -> tuple[dict, transport.HttpMeta]:
        """调用白名单工具；会话失效（400/404）时重新 initialize 并重试一次。

        R4-C1-R1：``guard`` 是 Adapter 注入的门禁回调。首次 tools/call 前、
        会话恢复前、以及重新 initialize + initialized 通知完成后都必须执行
        门禁。第二次 guard 必须紧邻第二次 tools/call，期间不得有其他操作。

        guard 缺失时 fail-closed：不允许底层客户端绕过 Adapter 的安全要求。
        400/404 仍然最多恢复重试一次；其他 HTTP 错误原样返回，不额外重试。
        """
        if guard is None:
            raise AdapterError(
                "GarminSession.call_tool 缺少安全门禁；拒绝发送 tools/call",
                code="GUARD_MISSING",
            )

        # 首次实际发送 tools/call 之前必须先过门禁；guard 失败时不建立会话、
        # 不发送任何 tools/call。
        guard()
        session_id = self.ensure()
        args = arguments or {}

        def invoke():
            guard()
            return transport._rpc(self.token, "tools/call", {"name": name, "arguments": args},
                                  session_id, http=self.http)

        def dispatch():
            return transport._dispatch_owner_read(
                "garmin", self.endpoint, name, args, lambda: self._approval_descriptor(name), invoke,
            )

        # initialize 与 initialized 通知均已完成；再次检查安全状态，
        # 且该 guard 必须紧邻首次 tools/call，中间不得有其他操作。
        body, meta = dispatch()
        if meta.status in (400, 404):
            # 恢复前门禁：确认当前安全验证状态仍然有效。
            guard()
            self.reset()
            session_id = self.ensure()
            # initialize 与 initialized 通知均已完成；紧接着再次门禁。
            # 这里到第二次 tools/call 之间不得插入其他操作。
            body, meta = dispatch()
        return body, meta

    def _approval_descriptor(self, name: str) -> dict:
        from app.adapters import coros_gate, garmin_health
        from app.adapters.garmin_contract import FIT_TOOL, FIT_TOOL_FINGERPRINT, PINNED_FINGERPRINTS, fingerprint_tool

        tools, warnings = self.tools_list()
        matches = [tool for tool in tools if isinstance(tool, dict) and tool.get("name") == name]
        pin = (PINNED_FINGERPRINTS.get(name) or garmin_health.TOOL_PINS.get(name)
               or (FIT_TOOL_FINGERPRINT if name == FIT_TOOL else None))
        if (warnings or len(matches) != 1 or not pin
                or not coros_gate.verify_tools(matches, required=(name,)).ok
                or fingerprint_tool(matches[0]) != pin):
            raise AdapterError("Garmin 工具契约未通过校验", code="TOOL_NOT_VERIFIED")
        return matches[0]


__all__ = [
    "CLIENT_NAME",
    "CLIENT_VERSION",
    "DEFAULT_ENDPOINT",
    "DEFAULT_TIMEOUT_S",
    "GarminSession",
    "HttpCall",
    "make_http",
    "make_t10_http",
    "t10_raw_post",
]
