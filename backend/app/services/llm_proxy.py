"""本地模型网关：让 DSH 的每一轮模型调用都经过 StrideFlux 的预算台账。

为什么需要它
------------
DSH 自己发模型请求，如果没有网关，预算台账就形同虚设（任务书 §8.1 明确禁止）。
做法：DSH 的 ``baseURL`` 指向本机回环端口，网关持有真实上游地址与 Key；
请求先**预扣**预算，再转发；拿到 usage 后**结算**。预算不足时在发出上游请求之前就拒绝。

安全
----
- 只监听 ``127.0.0.1``，端口由系统分配；
- 每次进程启动生成一次性 token，DSH 用它当 api key；不带/带错 token 直接 401；
- 真实上游 Key 只在网关内存里，不写 patch、不写日志。

限制（如实记录）
----------------
- 只代理 ``POST /v1/chat/completions``（含 streaming 透传）；
- streaming 请求会向上游注入 ``stream_options.include_usage``，以便拿到真实用量；
  拿不到 usage 时按"未知"结算（保留预扣，fail-closed），不放行成"零成本"。
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from uuid import uuid4

import httpx

from app.core.logging import get_logger
from app.services import agent_budget
from app.services.agent_budget_policy import load_budget_policy

logger = get_logger("runnerdata.llm_proxy")

PROXY_PATH = "/v1/chat/completions"
UPSTREAM_TIMEOUT_S = 300.0


@dataclass(slots=True)
class ProxyTarget:
    """上游真实配置 + 预算归属。"""

    base_url: str
    api_key: str
    model: str
    provider_key: str | None
    user_id: int
    run_id: str
    agent_key: str | None = None
    task_key: str | None = None
    route_scope: str | None = None
    model_profile_id: int | None = None


class LlmGatewayProxy:
    """一个进程一个实例；``start()`` 返回可直接给 DSH 用的 base_url + token。"""

    def __init__(self, *, client_factory: Callable[[], httpx.Client] | None = None) -> None:
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._targets: dict[str, ProxyTarget] = {}
        self._lock = threading.Lock()
        self._attempt_seq: dict[str, int] = {}
        self.token = secrets.token_urlsafe(32)
        self._client_factory = client_factory or (lambda: httpx.Client(timeout=UPSTREAM_TIMEOUT_S))
        #: 最近请求的诊断记录（不含密钥；供排障与验收取证）。
        self.history: list[dict[str, Any]] = []

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> tuple[str, str]:
        if self._server is not None:
            return (f"http://127.0.0.1:{self._server.server_address[1]}/v1", self.token)
        handler = _make_handler(self)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, name="llm-gateway", daemon=True)
        self._thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}/v1"
        logger.info("llm_gateway_started", extra={"base_url": base})
        return base, self.token

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        self._targets.clear()
        self._attempt_seq.clear()

    # ---------------------------------------------------------------- registry
    def register(self, target: ProxyTarget) -> str:
        """登记一条 run 的预算归属，返回该 run 在网关里的 api key。"""
        with self._lock:
            self._targets[target.run_id] = target
            self._attempt_seq.setdefault(target.run_id, 0)
        return self.token

    def target(self, token: str, run_id: str | None = None) -> ProxyTarget:
        if not secrets.compare_digest(token, self.token):
            raise PermissionError("网关 token 无效")
        with self._lock:
            if run_id is not None:
                found = self._targets.get(run_id)
                if found is not None:
                    return found
            if len(self._targets) == 1:
                return next(iter(self._targets.values()))
        raise KeyError("未登记的 run")

    def set_default(self, target: ProxyTarget) -> None:
        """桌面单用户：同一时刻只有一个 Agent run，直接把它设为当前预算归属。"""
        with self._lock:
            self._targets.clear()
            self._targets[target.run_id] = target
            self._attempt_seq[target.run_id] = 0

    def next_attempt(self, run_id: str) -> int:
        with self._lock:
            self._attempt_seq[run_id] = self._attempt_seq.get(run_id, 0) + 1
            return self._attempt_seq[run_id]

    # ---------------------------------------------------------------- core
    def forward(self, *, target: ProxyTarget, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, Any]]:
        """非流式转发：预扣 → 上游 → 结算。返回 (状态码, 响应体, 元信息)。"""
        attempt = self._attempt(target)
        model = str(body.get("model") or target.model)
        completion_bound = int(body.get("max_tokens") or body.get("max_completion_tokens") or 4096)
        try:
            policy = load_budget_policy(target.base_url, model, target.provider_key, target.user_id)
            record = agent_budget.reserve(attempt, model, completion_bound, policy)
        except agent_budget.BudgetExceeded:
            return 429, _error_body("LLM_BUDGET_EXCEEDED", "日预算或月预算不足，模型调用已阻止"), {"blocked": True}
        except agent_budget.BudgetUnavailable:
            return 503, _error_body("LLM_BUDGET_UNAVAILABLE", "模型计价或预算台账暂不可用"), {"blocked": True}

        started = time.monotonic()
        try:
            with self._client_factory() as client:
                response = client.post(
                    upstream_endpoint(target.base_url),
                    headers={"Authorization": f"Bearer {target.api_key}", "Content-Type": "application/json"},
                    json=body,
                )
            payload = response.json() if response.content else {}
            latency = int((time.monotonic() - started) * 1000)
            self._note({"mode": "sync", "path": "/chat/completions", "model": model,
                        "status": response.status_code, "latency_ms": latency})
            usage = payload.get("usage") if isinstance(payload, dict) else None
            # 4xx 表示请求被上游拒绝、没有消耗 token：按 0 结算，不把"保守上限"记成真实花费。
            if response.status_code >= 400:
                usage = {"prompt_tokens": 0, "completion_tokens": 0} if response.status_code < 500 else usage
            agent_budget.finish(
                attempt, record, status="success" if response.status_code < 400 else "failed",
                usage=usage if isinstance(usage, dict) else None,
                response_model=(payload.get("model") if isinstance(payload, dict) else None),
                error_code=None if response.status_code < 400 else f"HTTP_{response.status_code}",
                latency_ms=latency,
            )
            return response.status_code, payload, {"usage": usage, "latency_ms": latency}
        except Exception as exc:  # noqa: BLE001 - 上游异常必须结算成 failed，不能留悬空预扣
            latency = int((time.monotonic() - started) * 1000)
            agent_budget.finish(attempt, record, status="failed", error_code="LLM_UPSTREAM_ERROR",
                                latency_ms=latency)
            logger.warning("llm_gateway_upstream_failed", extra={"error": str(exc)[:200]})
            return 502, _error_body("LLM_UPSTREAM_ERROR", "模型服务暂未返回可用回答"), {"error": str(exc)[:200]}

    def _note(self, entry: dict[str, Any]) -> None:
        with self._lock:
            self.history.append(entry)
            del self.history[:-200]

    def _attempt(self, target: ProxyTarget) -> agent_budget.ModelAttempt:
        return agent_budget.ModelAttempt(
            target.user_id, target.run_id, self.next_attempt(target.run_id),
            model_profile_id=target.model_profile_id, provider_key=target.provider_key,
            agent_key=target.agent_key, task_key=target.task_key, route_scope=target.route_scope,
        )

    # ---------------------------------------------------------------- streaming
    def forward_stream(
        self,
        *,
        target: ProxyTarget,
        body: dict[str, Any],
        start_response: Callable[[int, dict[str, str]], None],
        write_chunk: Callable[[bytes], None],
    ) -> dict[str, Any]:
        """流式转发：SSE 原样透传，同时抓取 usage 做结算。"""
        attempt = self._attempt(target)
        model = str(body.get("model") or target.model)
        completion_bound = int(body.get("max_tokens") or 4096)
        try:
            policy = load_budget_policy(target.base_url, model, target.provider_key, target.user_id)
            record = agent_budget.reserve(attempt, model, completion_bound, policy)
        except agent_budget.BudgetExceeded:
            payload = _error_body("LLM_BUDGET_EXCEEDED", "日预算或月预算不足，模型调用已阻止")
            start_response(429, {"Content-Type": "application/json; charset=utf-8"})
            write_chunk(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            return {"blocked": True}
        except agent_budget.BudgetUnavailable:
            payload = _error_body("LLM_BUDGET_UNAVAILABLE", "模型计价或预算台账暂不可用")
            start_response(503, {"Content-Type": "application/json; charset=utf-8"})
            write_chunk(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            return {"blocked": True}

        upstream_body = dict(body)
        upstream_body["stream_options"] = {"include_usage": True}
        usage: dict[str, Any] | None = None
        started = time.monotonic()
        try:
            with self._client_factory() as client:
                with client.stream(
                    "POST", upstream_endpoint(target.base_url),
                    headers={"Authorization": f"Bearer {target.api_key}",
                             "Content-Type": "application/json"},
                    json=upstream_body,
                ) as response:
                    if response.status_code >= 400:
                        raw = b"".join(response.iter_bytes())
                        self._note({"mode": "stream", "model": model, "status": response.status_code,
                                    "upstream_status": response.status_code, "body": raw[:300].decode("utf-8", "replace")})
                        # 4xx：请求被拒、未消耗 token → 0 结算；5xx/网络异常保留保守预扣。
                        zero = {"prompt_tokens": 0, "completion_tokens": 0} if response.status_code < 500 else None
                        agent_budget.finish(attempt, record, status="failed", usage=zero,
                                            error_code=f"HTTP_{response.status_code}",
                                            latency_ms=int((time.monotonic() - started) * 1000))
                        start_response(response.status_code, {"Content-Type": "application/json"})
                        write_chunk(raw)
                        return {"status": response.status_code}
                    self._note({"mode": "stream", "model": model, "status": response.status_code,
                                "latency_ms": int((time.monotonic() - started) * 1000)})
                    start_response(200, {"Content-Type": "text/event-stream; charset=utf-8"})
                    for line in response.iter_lines():
                        if not line:
                            write_chunk(b"\n")
                            continue
                        write_chunk(line.encode("utf-8") + b"\n\n")
                        if line.startswith("data:"):
                            payload = line[5:].strip()
                            if payload and payload != "[DONE]":
                                try:
                                    chunk = json.loads(payload)
                                except json.JSONDecodeError:
                                    continue
                                if isinstance(chunk.get("usage"), dict):
                                    usage = chunk["usage"]
            agent_budget.finish(attempt, record, status="success",
                                usage=usage, latency_ms=int((time.monotonic() - started) * 1000))
            return {"usage": usage}
        except Exception as exc:  # noqa: BLE001 - 中途断流也要结算，避免悬空预扣
            agent_budget.finish(attempt, record, status="failed", error_code="LLM_UPSTREAM_ERROR",
                                latency_ms=int((time.monotonic() - started) * 1000))
            logger.warning("llm_gateway_stream_failed", extra={"error": str(exc)[:200]})
            return {"error": str(exc)[:200]}


def upstream_endpoint(base_url: str) -> str:
    """归一化上游地址：模型档案里可能存的是完整端点（.../chat/completions）或只到域名。"""
    base = (base_url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/completions"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    return base.rstrip("/") + "/chat/completions"


def _error_body(code: str, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "type": "strideflux_gateway"}}


def _make_handler(proxy: LlmGatewayProxy):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003 - 保持安静
            return

        def do_POST(self) -> None:  # noqa: N802
            if self.path.split("?")[0] not in (PROXY_PATH, "/chat/completions"):
                proxy._note({"mode": "http", "path": self.path, "status": 404, "reason": "path_mismatch"})
                self._send(404, _error_body("NOT_FOUND", f"不支持的路径：{self.path}"))
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                self._send(400, _error_body("INVALID_JSON", "请求体不是合法 JSON"))
                return
            auth = self.headers.get("Authorization") or ""
            token = auth.removeprefix("Bearer ").strip()
            try:
                target = proxy.target(token, run_id=body.get("user") if isinstance(body.get("user"), str) else None)
            except (PermissionError, KeyError) as exc:
                self._send(401, _error_body("UNAUTHORIZED", str(exc)))
                return
            if body.get("stream"):
                def start_response(status: int, headers: dict[str, str]) -> None:
                    self.send_response(status)
                    for key, value in headers.items():
                        self.send_header(key, value)
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True

                proxy.forward_stream(target=target, body=body, start_response=start_response,
                                     write_chunk=self.wfile.write)
                return
            status, payload, _meta = proxy.forward(target=target, body=body)
            self._send(status, payload)

        def _send(self, status: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


_proxy: LlmGatewayProxy | None = None


def get_llm_gateway() -> LlmGatewayProxy:
    global _proxy
    if _proxy is None:
        _proxy = LlmGatewayProxy()
    return _proxy


def reset_llm_gateway() -> None:
    """测试用：停掉并清空单例。"""
    global _proxy
    if _proxy is not None:
        _proxy.stop()
    _proxy = None


__all__ = [
    "LlmGatewayProxy",
    "PROXY_PATH",
    "PricingUnavailable",
    "ProxyTarget",
    "get_llm_gateway",
    "reset_llm_gateway",
]
