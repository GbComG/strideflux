"""A-R2 执行边界回归，线程故障发生在真实 Thread.start 边界。"""
from concurrent.futures import Future, ThreadPoolExecutor
import threading

import pytest

from app.core.context import UserContext
from app.tools.registry import ToolRegistry, ToolSpec


CTX = UserContext(1)
SECRET = "synthetic-thread-start-failure"


@pytest.fixture
def registry():
    instance = ToolRegistry(allowed_tools=frozenset({"probe"}), max_workers=1)
    yield instance
    instance.close()
    instance._executor.shutdown(wait=True, cancel_futures=True)


def available_slots(registry, limit=4):
    acquired = 0
    try:
        for _ in range(limit + 1):
            if not registry._slots.acquire(blocking=False):
                break
            acquired += 1
        return acquired
    finally:
        for _ in range(acquired):
            registry._slots.release()


def pause_worker(registry, monkeypatch):
    entered, release, submitted = threading.Event(), threading.Event(), threading.Event()
    futures = []
    original_work = registry._executor._work
    original_submit = registry._executor.submit

    def paused():
        entered.set()
        assert release.wait(5)
        original_work()

    def capture(*args, **kwargs):
        future = original_submit(*args, **kwargs)
        futures.append(future)
        submitted.set()
        return future

    monkeypatch.setattr(registry._executor, "_work", paused)
    monkeypatch.setattr(registry._executor, "submit", capture)
    return entered, release, submitted, futures


def test_start_failure_never_publishes_rejected_jobs(registry, monkeypatch, caplog):
    calls = []
    registry.register(ToolSpec("probe", "", {"type": "object", "properties": {
        "seq": {"type": "integer"}}}, lambda **kw: calls.append(kw["seq"]) or {}))
    original_start = threading.Thread.start
    failed = []

    def fail_start(worker):
        if worker.name == "runnerdata-tool":
            failed.append(worker)
            raise RuntimeError(SECRET)
        return original_start(worker)

    monkeypatch.setattr(threading.Thread, "start", fail_start)
    for seq in range(3):
        result = registry.execute("probe", CTX, seq=seq)
        assert result.error_code == "TOOL_CLOSED"
        assert result.status == "rejected"
        assert len(registry._executor._pending) == 0
        assert len(registry._executor._threads) == 0
        assert available_slots(registry) == 1
        assert calls == []
    assert len(failed) == 3
    assert len(registry.audit_entries()) == 3
    monkeypatch.setattr(threading.Thread, "start", original_start)
    assert registry.execute("probe", CTX, seq=3).ok
    assert calls == [3]
    assert len(registry.audit_entries()) == 4
    assert available_slots(registry) == 1
    assert SECRET not in repr(registry.audit_entries()) + caplog.text


def test_partial_pool_start_failure_preserves_running_job(monkeypatch):
    registry = ToolRegistry(allowed_tools=frozenset({"probe"}), max_workers=2)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def handler(**kwargs):
        calls.append(kwargs["seq"])
        if kwargs["seq"] == 0:
            entered.set()
            assert release.wait(5)
        return {}

    registry.register(ToolSpec("probe", "", {"type": "object", "properties": {
        "seq": {"type": "integer"}}}, handler))
    original_start = threading.Thread.start

    def fail_start(worker):
        if worker.name == "runnerdata-tool":
            raise RuntimeError(SECRET)
        return original_start(worker)

    try:
        with ThreadPoolExecutor(max_workers=1) as callers:
            pending = callers.submit(registry.execute, "probe", CTX, seq=0)
            try:
                assert entered.wait(2)
                monkeypatch.setattr(threading.Thread, "start", fail_start)
                for seq in (1, 2, 3):
                    assert registry.execute("probe", CTX, seq=seq).error_code == "TOOL_CLOSED"
                    assert len(registry._executor._pending) == 0
                    assert len(registry._executor._threads) == 1
                    assert available_slots(registry) == 1
                assert calls == [0]
                monkeypatch.setattr(threading.Thread, "start", original_start)
                assert registry.execute("probe", CTX, seq=4).ok
            finally:
                release.set()
            assert pending.result(2).ok
        assert calls == [0, 4]
        assert len(registry.audit_entries()) == 5
        assert available_slots(registry) == 2
    finally:
        registry.close()
        registry._executor.shutdown(wait=True)


def test_running_and_pending_jobs_stay_bounded():
    maximum = 3
    registry = ToolRegistry(allowed_tools=frozenset({"probe"}), max_workers=maximum)
    release, full, rejections_finished = threading.Event(), threading.Event(), threading.Event()
    lock = threading.Lock()
    active = peak = rejected = 0
    barrier = threading.Barrier(9)

    def handler(**kwargs):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            if active == maximum:
                full.set()
        try:
            assert release.wait(5)
            return {}
        finally:
            with lock:
                active -= 1

    def call():
        nonlocal rejected
        barrier.wait(5)
        result = registry.execute("probe", CTX)
        if result.error_code == "RATE_LIMITED":
            with lock:
                rejected += 1
                if rejected == 5:
                    rejections_finished.set()
        return result

    registry.register(ToolSpec("probe", "", {"type": "object"}, handler))
    try:
        with ThreadPoolExecutor(max_workers=8) as callers:
            futures = [callers.submit(call) for _ in range(8)]
            try:
                barrier.wait(5)
                assert full.wait(2)
                assert rejections_finished.wait(2)
                assert available_slots(registry) == 0
                assert len(registry._executor._threads) == maximum
                assert len(registry._executor._pending) <= maximum
            finally:
                release.set()
            results = [future.result(2) for future in futures]
        assert sum(result.ok for result in results) == maximum
        assert sum(result.error_code == "RATE_LIMITED" for result in results) == 5
        assert active == 0 and peak == maximum
        assert available_slots(registry) == maximum
        assert len(registry.audit_entries()) == 8
    finally:
        registry.close()
        registry._executor.shutdown(wait=True)


def test_idle_worker_retires_and_next_call_restarts_it(registry):
    registry.register(ToolSpec("probe", "", {"type": "object"}, lambda **kw: {}))
    assert registry.execute("probe", CTX).ok
    workers = list(registry._executor._threads)
    for worker in workers:
        worker.join(3)
        assert not worker.is_alive()
    assert not registry._executor._threads
    assert registry.execute("probe", CTX).ok
    assert available_slots(registry) == 1


def test_idle_retirement_unpublishes_worker_before_unlock(registry, monkeypatch):
    condition = registry._executor._condition
    original_wait = condition.wait
    original_exit = type(condition).__exit__
    retiring, unlocked, release = threading.Event(), threading.Event(), threading.Event()
    retiring_workers = []

    def retire_now(timeout=None):
        if not retiring.is_set():
            retiring_workers.append(threading.current_thread())
            retiring.set()
            return False
        return original_wait(timeout)

    def pause_after_unlock(self, *args):
        result = original_exit(self, *args)
        if self is condition and retiring_workers and threading.current_thread() is retiring_workers[0]:
            if not unlocked.is_set():
                unlocked.set()
                assert release.wait(5)
        return result

    monkeypatch.setattr(condition, "wait", retire_now)
    monkeypatch.setattr(type(condition), "__exit__", pause_after_unlock)
    registry.register(ToolSpec("probe", "", {"type": "object"}, lambda **kw: {}, timeout_s=0.5))
    try:
        assert registry.execute("probe", CTX).ok
        assert unlocked.wait(2)
        assert retiring_workers[0] not in registry._executor._threads
        assert registry.execute("probe", CTX).ok
        assert available_slots(registry) == 1
        assert len(registry.audit_entries()) == 2
    finally:
        release.set()
        for worker in retiring_workers:
            worker.join(2)


def test_caller_interrupt_during_thread_start_releases_unpublished_slot(registry, monkeypatch):
    calls = []
    registry.register(ToolSpec("probe", "", {"type": "object"}, lambda **kw: calls.append(kw) or {}))
    original_start = threading.Thread.start

    def interrupted(worker):
        if worker.name == "runnerdata-tool":
            raise KeyboardInterrupt(SECRET)
        return original_start(worker)

    monkeypatch.setattr(threading.Thread, "start", interrupted)
    with pytest.raises(KeyboardInterrupt):
        registry.execute("probe", CTX)
    assert not calls and not registry._executor._pending
    assert not registry._executor._threads
    assert available_slots(registry) == 1
    assert len(registry.audit_entries()) == 1
    assert registry.audit_entries()[0]["status"] == "interrupted"
    assert SECRET not in repr(registry.audit_entries())
    monkeypatch.setattr(threading.Thread, "start", original_start)
    assert registry.execute("probe", CTX).ok


def test_interrupt_after_submission_retains_running_job_slot(registry, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    futures = []

    def handler(**kwargs):
        entered.set()
        assert release.wait(5)
        return {}

    original_submit = registry._executor.submit

    def interrupt_after_submit(*args, **kwargs):
        future = original_submit(*args, **kwargs)
        futures.append(future)
        assert entered.wait(2)
        raise KeyboardInterrupt(SECRET)

    registry.register(ToolSpec("probe", "", {"type": "object"}, handler))
    monkeypatch.setattr(registry._executor, "submit", interrupt_after_submit)
    try:
        with pytest.raises(KeyboardInterrupt):
            registry.execute("probe", CTX)
        assert futures[0].running()
        assert available_slots(registry) == 0
        assert len(registry.audit_entries()) == 1
        assert registry.audit_entries()[0]["status"] == "interrupted"
    finally:
        release.set()
        assert futures[0].result(2) == (None, None, {})
    assert available_slots(registry) == 1
    assert len(registry.audit_entries()) == 1


def test_close_cancels_pending_future_with_one_terminal_audit(registry, monkeypatch):
    calls = []
    registry.register(ToolSpec("probe", "", {"type": "object"}, lambda **kw: calls.append(kw) or {}))
    entered, release, submitted, futures = pause_worker(registry, monkeypatch)
    with ThreadPoolExecutor(max_workers=1) as callers:
        pending = callers.submit(registry.execute, "probe", CTX)
        try:
            assert entered.wait(2) and submitted.wait(2)
            assert len(registry._executor._pending) == 1
            registry.close()
            registry.close()
            result = pending.result(2)
            assert result.error_code == "TOOL_CANCELLED" and result.status == "cancelled"
            assert futures[0].cancelled()
            assert calls == []
            assert registry.audit_entries() == [result.audit]
            assert len(registry._executor._pending) == 0
            assert available_slots(registry) == 1
        finally:
            release.set()


def test_close_cancels_all_bounded_pending_jobs(monkeypatch):
    registry = ToolRegistry(allowed_tools=frozenset({"probe"}), max_workers=3)
    release, submitted_all = threading.Event(), threading.Event()
    original_work = registry._executor._work
    original_submit = registry._executor.submit
    futures, calls = [], []

    def paused():
        assert release.wait(5)
        original_work()

    def capture(*args, **kwargs):
        future = original_submit(*args, **kwargs)
        futures.append(future)
        if len(futures) == 3:
            submitted_all.set()
        return future

    monkeypatch.setattr(registry._executor, "_work", paused)
    monkeypatch.setattr(registry._executor, "submit", capture)
    registry.register(ToolSpec("probe", "", {"type": "object"}, lambda **kw: calls.append(kw) or {}))
    try:
        with ThreadPoolExecutor(max_workers=3) as callers:
            waiting = [callers.submit(registry.execute, "probe", CTX) for _ in range(3)]
            try:
                assert submitted_all.wait(2)
                assert len(registry._executor._pending) == 3
                assert len(registry._executor._threads) == 3
                assert available_slots(registry) == 0
                assert registry.execute("probe", CTX).error_code == "RATE_LIMITED"
                registry.close()
                results = [future.result(2) for future in waiting]
                assert all(result.status == "cancelled" for result in results)
                assert all(future.cancelled() for future in futures)
                assert not calls and not registry._executor._pending
                assert available_slots(registry) == 3
                entries = registry.audit_entries()
                assert len(entries) == len({entry["call_id"] for entry in entries}) == 4
            finally:
                release.set()
    finally:
        release.set()
        registry.close()
        registry._executor.shutdown(wait=True)


@pytest.mark.parametrize("order", ["close_first", "finish_first", "simultaneous"])
def test_close_and_running_completion_keep_success_terminal(registry, order):
    entered, release = threading.Event(), threading.Event()
    barrier = threading.Barrier(2)

    def handler(**kw):
        entered.set()
        assert release.wait(5)
        if order == "simultaneous":
            barrier.wait(5)
        return {"done": True}

    def close_together():
        barrier.wait(5)
        registry.close()

    registry.register(ToolSpec("probe", "", {"type": "object"}, handler))
    with ThreadPoolExecutor(max_workers=2) as callers:
        pending = callers.submit(registry.execute, "probe", CTX)
        try:
            assert entered.wait(2)
            if order == "close_first":
                registry.close()
            if order == "simultaneous":
                closing = callers.submit(close_together)
            release.set()
            result = pending.result(2)
            if order == "finish_first":
                registry.close()
            if order == "simultaneous":
                closing.result(2)
        finally:
            release.set()
    assert result.ok and result.data == {"done": True}
    assert registry.audit_entries() == [result.audit]
    assert available_slots(registry) == 1


def test_close_at_result_wait_boundary_returns_cancellation(registry, monkeypatch):
    registry.register(ToolSpec("probe", "", {"type": "object"}, lambda **kw: {}))
    entered, release, submitted, futures = pause_worker(registry, monkeypatch)
    waiting, resume_wait = threading.Event(), threading.Event()
    original_result = Future.result

    def paused_result(self, timeout=None):
        if futures and self is futures[0]:
            waiting.set()
            assert resume_wait.wait(5)
        return original_result(self, timeout)

    monkeypatch.setattr(Future, "result", paused_result)
    with ThreadPoolExecutor(max_workers=1) as callers:
        pending = callers.submit(registry.execute, "probe", CTX)
        try:
            assert entered.wait(2) and submitted.wait(2) and waiting.wait(2)
            registry.close()
            resume_wait.set()
            result = pending.result(2)
            assert result.status == "cancelled"
            assert registry.audit_entries() == [result.audit]
            assert available_slots(registry) == 1
        finally:
            resume_wait.set()
            release.set()


def test_timeout_terminal_survives_later_pending_cancellation(registry, monkeypatch):
    registry.register(ToolSpec("probe", "", {"type": "object"}, lambda **kw: {}, timeout_s=0.01))
    entered, release, submitted, futures = pause_worker(registry, monkeypatch)
    try:
        result = registry.execute("probe", CTX)
        assert entered.is_set() and submitted.is_set()
        assert result.status == "timeout"
        assert available_slots(registry) == 0
        registry.close()
        assert futures[0].cancelled()
        assert registry.audit_entries() == [result.audit]
        assert available_slots(registry) == 1
    finally:
        release.set()


def test_interrupted_terminal_survives_later_pending_cancellation(registry, monkeypatch):
    registry.register(ToolSpec("probe", "", {"type": "object"}, lambda **kw: {}))
    entered, release, submitted, futures = pause_worker(registry, monkeypatch)
    original_result = Future.result

    def interrupted(self, timeout=None):
        if futures and self is futures[0]:
            raise KeyboardInterrupt(SECRET)
        return original_result(self, timeout)

    monkeypatch.setattr(Future, "result", interrupted)
    try:
        with pytest.raises(KeyboardInterrupt):
            registry.execute("probe", CTX)
        assert submitted.is_set()
        assert available_slots(registry) == 0
        registry.close()
        assert futures[0].cancelled()
        assert len(registry.audit_entries()) == 1
        assert registry.audit_entries()[0]["status"] == "interrupted"
        assert SECRET not in repr(registry.audit_entries())
        assert available_slots(registry) == 1
    finally:
        release.set()


@pytest.mark.parametrize("value,accepted", [
    ("2026-11-17T24:00:00Z", False), ("2026-11-17T24:00:00+08:00", False),
    ("2026-11-17T23:59:59Z", True), ("2026-11-17T23:59:59.123456Z", True),
    ("2026-11-17t00:00:00z", True), ("2026-11-17T00:00:00+08:30", True),
    ("2026-11-17T00:00:00-08:30", True), ("2026-11-17T00:00:00+23:59", True),
    ("2026-11-17T00:00:00-23:59", True), ("2026-11-17T00:00:00-00:00", True),
    ("2026-11-17T00:60:00Z", False), ("2026-11-17T00:00:61Z", False),
    ("2016-12-31T23:59:60Z", False),  # 当前合同明确不支持闰秒。
    ("2026-11-17T00:00:00+24:00", False), ("2026-11-17T00:00:00-24:00", False),
    ("2026-11-17T00:00:00+00:60", False), ("2026-11-17T00:00:00-00:60", False),
    ("2026-11-17T00:00:00+08:99", False), ("2026-02-30T00:00:00Z", False),
    ("2026-02-29T00:00:00Z", False), ("2024-02-29T00:00:00Z", True),
    ("1900-02-29T00:00:00Z", False), ("2000-02-29T00:00:00Z", True),
    ("0000-01-01T00:00:00Z", False), ("2026-11-17T00:00:00", False),
    ("2026-11-17 00:00:00Z", False), ("2026-11-17T00:00Z", False),
    ("2026-11-17T00:00:00+0800", False), ("２０２６-11-17T00:00:00Z", False),
    (None, False), (1, False), (False, False), ({}, False), ([], False),
])
def test_strict_date_time_before_handler(registry, value, accepted):
    calls = []
    schema = {"type": "object", "properties": {"date": {"type": "string", "format": "date-time"}},
              "required": ["date"]}
    registry.register(ToolSpec("probe", "", schema, lambda **kw: calls.append(kw) or {}))
    result = registry.execute("probe", CTX, date=value)
    assert result.ok is accepted
    assert len(calls) == int(accepted)
    assert registry.audit_entries() == [result.audit]
    assert available_slots(registry) == 1
    if not accepted:
        assert result.error_code == "VALIDATION_ERROR"
        assert result.status == "rejected"
        assert not registry._executor._pending
        assert not registry._executor._threads
