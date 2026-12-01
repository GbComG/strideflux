"""COROS 传输层重试策略。

真机证据（2026-11-30~12-01 历史导入）：22 个月窗口里有 4 个遇到瞬时
``COROS_PROXY_UNAVAILABLE``，重试后成功。重试必须有界、可解释，且绝不能把
鉴权失败或格式错误当成网络故障反复重发。
"""
from __future__ import annotations

import pytest

from app.adapters import coros_retry as retry
from app.adapters.base import AdapterError


def _seq(*results):
    """按顺序返回结果；元素是异常则抛出。"""
    items = list(results)

    def call():
        item = items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    return call


def _calls_remaining(call) -> int:
    return len(call.__closure__[0].cell_contents)


def test_transient_5xx_is_retried_until_success() -> None:
    sleeps: list[float] = []
    notes: list[tuple[int, str]] = []
    call = _seq((503, b"", {}), (502, b"", {}), (200, b"payload", {"h": "1"}))
    status, body, headers, attempts = retry.run_with_retry(
        call, sleeper=sleeps.append, rand=lambda: 0.0,
        on_retry=lambda used, reason, delay: notes.append((used, reason)))
    assert (status, body, headers) == (200, b"payload", {"h": "1"})
    assert attempts == 3
    assert len(sleeps) == 2
    assert [reason for _, reason in notes] == ["HTTP_503", "HTTP_502"]


def test_retry_attempts_are_capped() -> None:
    sleeps: list[float] = []
    call = _seq((503, b"", {}), (503, b"", {}), (503, b"", {}), (503, b"", {}))
    status, _, _, attempts = retry.run_with_retry(
        call, sleeper=sleeps.append, rand=lambda: 0.0)
    assert status == 503
    assert attempts == retry.ATTEMPT_CAP


@pytest.mark.parametrize("status", [400, 401, 403, 404, 409, 422])
def test_client_and_auth_statuses_are_not_retried(status: int) -> None:
    sleeps: list[float] = []
    call = _seq((status, b"", {}), (200, b"", {}))
    out_status, _, _, attempts = retry.run_with_retry(call, sleeper=sleeps.append)
    assert out_status == status
    assert attempts == 1
    assert sleeps == []


def test_auth_error_raised_by_transport_is_not_retried() -> None:
    sleeps: list[float] = []
    error = AdapterError("expired", code="AUTH_EXPIRED", retryable=True)
    call = _seq(error, (200, b"", {}))

    def decision(exc: BaseException) -> retry.RetryDecision:
        assert isinstance(exc, AdapterError)
        return retry.error_decision(exc.code, bool(exc.retryable))

    with pytest.raises(AdapterError) as info:
        retry.run_with_retry(call, sleeper=sleeps.append, is_retryable_error=decision)
    assert info.value.code == "AUTH_EXPIRED"
    assert sleeps == []


def test_transport_error_is_retried() -> None:
    sleeps: list[float] = []
    error = AdapterError("proxy down", code="COROS_PROXY_UNAVAILABLE", retryable=True)
    call = _seq(error, (200, b"ok", {}))

    def decision(exc: BaseException) -> retry.RetryDecision:
        return retry.error_decision(exc.code, bool(exc.retryable))

    status, body, _, attempts = retry.run_with_retry(
        call, sleeper=sleeps.append, rand=lambda: 0.0, is_retryable_error=decision)
    assert (status, body, attempts) == (200, b"ok", 2)
    assert len(sleeps) == 1


def test_non_retryable_adapter_error_propagates_immediately() -> None:
    error = AdapterError("bad endpoint", code="MCP_ENDPOINT_MISMATCH", retryable=False)

    def decision(exc: BaseException) -> retry.RetryDecision:
        return retry.error_decision(exc.code, bool(exc.retryable))

    with pytest.raises(AdapterError):
        retry.run_with_retry(_seq(error), sleeper=lambda _s: None,
                             is_retryable_error=decision)


def test_unclassified_exception_is_not_retried_by_default() -> None:
    with pytest.raises(ValueError):
        retry.run_with_retry(_seq(ValueError("boom")), sleeper=lambda _s: None)


def test_backoff_grows_exponentially_and_stays_within_jitter_bounds() -> None:
    low = [retry.backoff_delay(i, rand=lambda: 0.0) for i in (1, 2, 3)]
    high = [retry.backoff_delay(i, rand=lambda: 1.0) for i in (1, 2, 3)]
    assert low == pytest.approx([0.42, 0.84, 1.68])
    assert high == pytest.approx([0.78, 1.56, 3.12])
    assert low[0] < low[1] < low[2]


def test_note_receives_attempt_index_before_each_retry() -> None:
    seen: list[int] = []
    call = _seq((503, b"", {}), (503, b"", {}), (200, b"", {}))
    retry.run_with_retry(call, sleeper=lambda _s: None, rand=lambda: 0.0,
                         on_retry=lambda used, reason, delay: seen.append(used))
    assert seen == [1, 2]


def test_429_is_retried_but_401_is_not() -> None:
    assert retry.status_decision(429).retry is True
    assert retry.status_decision(401).retry is False
    assert retry.status_decision(200).retry is False
    assert retry.error_decision("AUTH_REQUIRED", True).retry is False
    assert retry.error_decision("OWNER_APPROVAL_REQUIRED", True).retry is False
    assert retry.error_decision("TRANSPORT_ERROR", True).retry is True


def test_retry_can_be_disabled_for_evidence_capture() -> None:
    """审计/证据采集期间必须一次请求只算一次往返。"""
    assert retry.retry_allowed() is True
    with retry.no_retry():
        assert retry.retry_allowed() is False
    assert retry.retry_allowed() is True


def test_single_attempt_scope_does_not_sleep() -> None:
    sleeps: list[float] = []
    call = _seq((503, b"", {}), (200, b"", {}))
    status, _, _, attempts = retry.run_with_retry(call, attempts=1, sleeper=sleeps.append)
    assert status == 503
    assert attempts == 1
    assert sleeps == []
