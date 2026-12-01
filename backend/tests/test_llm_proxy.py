"""预算网关测试：预扣 → 转发 → 结算；预算不足在发上游之前就被拦下。

全部使用 httpx.MockTransport 假上游 + 真实回环 HTTP（不打真实模型、不产生费用）。
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from app.services import llm_proxy
from app.services.llm_proxy import LlmGatewayProxy, ProxyTarget


def _target(**kwargs) -> ProxyTarget:
    base = dict(base_url="https://upstream.example", api_key="REAL", model="deepseek-flash",
                provider_key="deepseek", user_id=1, run_id="run-1")
    base.update(kwargs)
    return ProxyTarget(**base)


class _Spy:
    def __init__(self, *, exceed: bool = False, unavailable: bool = False) -> None:
        self.reserved: list[tuple] = []
        self.finished: list[dict] = []
        self.exceed = exceed
        self.unavailable = unavailable

    def reserve(self, attempt, model, completion_bound, policy):  # noqa: ANN001
        if self.exceed:
            raise llm_proxy.agent_budget.BudgetExceeded("超预算")
        if self.unavailable:
            raise llm_proxy.agent_budget.BudgetUnavailable("无价目")
        self.reserved.append((attempt.run_id, model, completion_bound))
        return 42

    def finish(self, attempt, record_id, **kwargs):  # noqa: ANN001
        self.finished.append({"record": record_id, **kwargs})


def _install(monkeypatch, spy: _Spy, transport: httpx.MockTransport) -> None:
    monkeypatch.setattr(llm_proxy.agent_budget, "reserve", spy.reserve)
    monkeypatch.setattr(llm_proxy.agent_budget, "finish", spy.finish)
    monkeypatch.setattr(llm_proxy, "load_budget_policy", lambda *a, **k: object())


def _proxy_with(transport: httpx.MockTransport) -> LlmGatewayProxy:
    return LlmGatewayProxy(client_factory=lambda: httpx.Client(transport=transport, timeout=5))


def test_forward_reserves_then_settles_usage(monkeypatch):
    spy = _Spy()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["model"] == "deepseek-flash"
        return httpx.Response(200, json={
            "id": "x", "model": "deepseek-flash",
            "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
            "choices": [{"message": {"role": "assistant", "content": "ok"}}],
        })

    _install(monkeypatch, spy, httpx.MockTransport(handler))
    proxy = _proxy_with(httpx.MockTransport(handler))
    status, payload, meta = proxy.forward(target=_target(), body={"model": "deepseek-flash", "max_tokens": 256})

    assert status == 200
    assert spy.reserved == [("run-1", "deepseek-flash", 256)]
    assert spy.finished[0]["status"] == "success"
    assert spy.finished[0]["usage"]["completion_tokens"] == 30
    assert meta["usage"]["prompt_tokens"] == 120


def test_budget_exceeded_blocks_before_upstream(monkeypatch):
    spy = _Spy(exceed=True)
    called = {"upstream": False}

    def handler(request: httpx.Request) -> httpx.Response:
        called["upstream"] = True
        return httpx.Response(200, json={})

    _install(monkeypatch, spy, httpx.MockTransport(handler))
    proxy = _proxy_with(httpx.MockTransport(handler))
    status, payload, meta = proxy.forward(target=_target(), body={"model": "deepseek-flash"})

    assert status == 429
    assert payload["error"]["code"] == "LLM_BUDGET_EXCEEDED"
    assert meta["blocked"] is True
    assert called["upstream"] is False, "预算不足时绝不能发出上游请求"


def test_unpriced_model_fails_closed(monkeypatch):
    spy = _Spy(unavailable=True)
    _install(monkeypatch, spy, httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    proxy = _proxy_with(httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    status, payload, _ = proxy.forward(target=_target(), body={"model": "unknown-model"})
    assert status == 503
    assert payload["error"]["code"] == "LLM_BUDGET_UNAVAILABLE"


def test_stream_forward_captures_usage(monkeypatch):
    spy = _Spy()
    sse = (
        'data: {"choices":[{"delta":{"content":"你"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"好"}}],"usage":{"prompt_tokens":10,"completion_tokens":2}}\n\n'
        "data: [DONE]\n\n"
    ).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["stream_options"] == {"include_usage": True}
        return httpx.Response(200, content=sse, headers={"Content-Type": "text/event-stream"})

    _install(monkeypatch, spy, httpx.MockTransport(handler))
    proxy = _proxy_with(httpx.MockTransport(handler))

    chunks: list[bytes] = []
    status_holder: list[int] = []
    proxy.forward_stream(
        target=_target(), body={"model": "deepseek-flash", "stream": True},
        start_response=lambda status, headers: status_holder.append(status),
        write_chunk=chunks.append,
    )

    assert status_holder == [200]
    assert b"[DONE]" in b"".join(chunks)
    assert spy.finished[0]["usage"]["completion_tokens"] == 2


def test_loopback_rejects_bad_token_and_serves_valid_one(monkeypatch):
    spy = _Spy()
    upstream_hits: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        upstream_hits.append(json.loads(request.content))
        return httpx.Response(200, json={"usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    _install(monkeypatch, spy, httpx.MockTransport(handler))
    proxy = _proxy_with(httpx.MockTransport(handler))
    base, token = proxy.start()
    try:
        proxy.set_default(_target())
        unauthorized = httpx.post(f"{base}/chat/completions",
                                  headers={"Authorization": "Bearer wrong"},
                                  json={"model": "deepseek-flash"}, timeout=5)
        assert unauthorized.status_code == 401

        ok = httpx.post(f"{base}/chat/completions",
                        headers={"Authorization": f"Bearer {token}"},
                        json={"model": "deepseek-flash", "max_tokens": 64}, timeout=5)
        assert ok.status_code == 200, ok.text
        assert upstream_hits and spy.finished[0]["status"] == "success"
    finally:
        proxy.stop()


def test_stop_releases_port():
    proxy = _proxy_with(httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    base, _ = proxy.start()
    port = int(base.split(":")[2].split("/")[0])
    proxy.stop()
    server = ThreadingHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    server.server_close()


def test_upstream_endpoint_normalizes_full_and_base_urls():
    from app.services.llm_proxy import upstream_endpoint

    assert upstream_endpoint("https://api.deepseek.com") == "https://api.deepseek.com/chat/completions"
    assert upstream_endpoint("https://api.deepseek.com/") == "https://api.deepseek.com/chat/completions"
    assert upstream_endpoint("https://api.deepseek.com/v1") == "https://api.deepseek.com/v1/chat/completions"
    assert upstream_endpoint("https://api.deepseek.com/chat/completions") == "https://api.deepseek.com/chat/completions"


def test_upstream_4xx_settles_with_zero_usage(monkeypatch):
    """上游 4xx 表示没有消耗 token：不能把"保守预扣上限"记成真实花费。"""
    spy = _Spy()
    _install(monkeypatch, spy, httpx.MockTransport(lambda r: httpx.Response(404, json={"error": "not found"})))
    proxy = _proxy_with(httpx.MockTransport(lambda r: httpx.Response(404, json={"error": "not found"})))
    status, _payload, _ = proxy.forward(target=_target(), body={"model": "deepseek-flash"})
    assert status == 404
    settled = spy.finished[0]
    assert settled["status"] == "failed"
    assert settled["usage"] == {"prompt_tokens": 0, "completion_tokens": 0}
