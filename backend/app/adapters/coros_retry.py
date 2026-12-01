"""Transport retry policy for the COROS MCP client.

Real evidence (2026-11-30/12-01 history import): four of 22 monthly windows hit a
transient ``COROS_PROXY_UNAVAILABLE`` and succeeded on a later attempt.  A single
socket hiccup must not fail a whole window, but retrying must stay bounded and must
never re-send a request whose failure was authentication or content related.

Rules:
* only *transport* failures are retried (connection reset, timeout, TLS handshake,
  5xx, 429);
* authentication (401/403), client errors (4xx except 429), shape/parse errors and
  owner-approval rejections are never retried;
* attempts are capped, with exponential backoff and jitter;
* every attempt is reported through ``on_retry`` so the sync job can record it.
"""
from __future__ import annotations

import random
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable, Iterator

#: 可重试的 HTTP 状态：服务端暂时不可用或限流。
RETRY_STATUSES = frozenset({429, 502, 503, 504})
ATTEMPT_CAP = 3
BASE_DELAY_S = 0.6
BACKOFF_FACTOR = 2.0
JITTER_RATIO = 0.3

#: 证据采集（审计）期间必须关闭重试：一次审计请求只能对应一次真实往返，
#: 否则会凭空多出若干条 exchange，让"证据"变成重放次数。
_retry_disabled: ContextVar[bool] = ContextVar("coros_retry_disabled", default=False)


@contextmanager
def no_retry() -> Iterator[None]:
    token = _retry_disabled.set(True)
    try:
        yield
    finally:
        _retry_disabled.reset(token)


def retry_allowed() -> bool:
    return not _retry_disabled.get()


@dataclass(frozen=True, slots=True)
class RetryDecision:
    retry: bool
    reason: str


def status_decision(status: int) -> RetryDecision:
    if status in RETRY_STATUSES:
        return RetryDecision(True, f"HTTP_{status}")
    return RetryDecision(False, "")


def error_decision(code: str | None, retryable: bool) -> RetryDecision:
    """``code``/``retryable`` 来自 ``AdapterError``；鉴权类一律不重试。"""
    if code in {"AUTH_EXPIRED", "AUTH_REQUIRED", "OWNER_APPROVAL_REQUIRED",
                "MCP_ENDPOINT_MISMATCH", "COROS_TOOL_GATE_REJECTED"}:
        return RetryDecision(False, "")
    if retryable:
        return RetryDecision(True, code or "TRANSPORT")
    return RetryDecision(False, "")


def backoff_delay(attempt: int, *, base: float = BASE_DELAY_S,
                  factor: float = BACKOFF_FACTOR, jitter: float = JITTER_RATIO,
                  rand: Callable[[], float] = random.random) -> float:
    """第 ``attempt`` 次失败后应等待的秒数（attempt 从 1 开始）。"""
    raw = base * (factor ** (attempt - 1))
    spread = raw * jitter
    return max(0.0, raw - spread + 2 * spread * rand())


def run_with_retry(call: Callable[[], tuple[int, bytes, object]],
                   *,
                   attempts: int = ATTEMPT_CAP,
                   sleeper: Callable[[float], None] = time.sleep,
                   rand: Callable[[], float] = random.random,
                   on_retry: Callable[[int, str, float], None] | None = None,
                   is_retryable_error: Callable[[BaseException], RetryDecision] | None = None,
                   ) -> tuple[int, bytes, object, int]:
    """执行 ``call``，对**瞬时**失败做有限重试；返回 ``(status, body, headers, attempts)``。

    ``call`` 抛出的异常只有在 ``is_retryable_error`` 判定可重试时才会重试；
    其它异常原样抛出（鉴权、审批、格式错误都必须立即失败）。
    """
    attempt = 0
    while True:
        attempt += 1
        try:
            status, body, headers = call()
        except BaseException as exc:  # noqa: BLE001 - 由判定函数决定是否重试
            decision = (is_retryable_error(exc) if is_retryable_error is not None
                        else RetryDecision(False, ""))
            if decision.retry and attempt < attempts:
                delay = backoff_delay(attempt, rand=rand)
                if on_retry is not None:
                    on_retry(attempt, decision.reason, delay)
                sleeper(delay)
                continue
            raise
        decision = status_decision(status)
        if decision.retry and attempt < attempts:
            delay = backoff_delay(attempt, rand=rand)
            if on_retry is not None:
                on_retry(attempt, decision.reason, delay)
            sleeper(delay)
            continue
        return status, body, headers, attempt


__all__ = [
    "ATTEMPT_CAP",
    "BACKOFF_FACTOR",
    "BASE_DELAY_S",
    "JITTER_RATIO",
    "RETRY_STATUSES",
    "RetryDecision",
    "backoff_delay",
    "error_decision",
    "run_with_retry",
    "status_decision",
]
