"""K-027/K-028 联合生命周期回归，事件控制真实线程交错。"""
import inspect
import sys
import threading
from concurrent.futures import Future, ThreadPoolExecutor

import pytest

from app.core.context import UserContext
from app.tools.registry import ToolRegistry, ToolSpec

CTX = UserContext(1)
pytestmark = pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")


@pytest.fixture
def make_registry():
    instances = []

    def make(workers=1, handler=None, timeout=0.2):
        registry = ToolRegistry(allowed_tools=frozenset({"probe"}), max_workers=workers)
        calls, futures = [], []

        def record(**kwargs):
            calls.append(1)
            return {}

        registry.register(ToolSpec("probe", "", {"type": "object"}, handler or record, timeout_s=timeout))
        original = registry._executor.submit

        def capture(*args, **kwargs):
            futures.append(kwargs["future"])
            return original(*args, **kwargs)

        registry._executor.submit = capture
        instances.append(registry)
        return registry, calls, futures

    yield make
    for registry in instances:
        registry.close()
        registry._executor.shutdown(wait=True, cancel_futures=True)


@pytest.mark.parametrize("fragment,code,calls_expected", [
    ("task = self._pending[0]", "TOOL_EXECUTOR_LOST", 0),
    ("task.worker = worker", "TOOL_EXECUTOR_LOST", 0),
    ("self._inflight[task.future] = task", "TOOL_EXECUTOR_LOST", 0),
    ("self._pending.popleft()", "TOOL_EXECUTOR_LOST", 0),
    ("self._run(task)", "TOOL_EXECUTOR_LOST", 0),
    ("task.started = True", "TOOL_EXECUTOR_LOST", 0),
    ("result = task.fn(", "TOOL_OUTCOME_UNKNOWN", 0),
    ("future.set_result(result)", "TOOL_OUTCOME_UNKNOWN", 1),
])
def test_claim_and_execution_boundaries(make_registry, monkeypatch, fragment, code, calls_expected):
    registry, calls, futures = make_registry()
    executor = registry._executor
    method = type(executor)._run if fragment in ("task.started = True", "result = task.fn(", "future.set_result(result)") else type(executor)._work
    source, start = inspect.getsourcelines(method)
    line = next(start + index for index, text in enumerate(source) if fragment in text)
    reached, workers = threading.Event(), []
    original_start = threading.Thread.start

    def trace(frame, event, arg):
        if event == "line" and frame.f_code is method.__code__ and frame.f_lineno == line:
            reached.set()
            raise SystemExit("synthetic-boundary-exit")
        return trace

    def start_worker(worker):
        if worker.name == "runnerdata-tool":
            workers.append(worker)
            original_run = worker.run

            def traced():
                sys.settrace(trace)
                try:
                    original_run()
                finally:
                    sys.settrace(None)

            worker.run = traced
        return original_start(worker)

    monkeypatch.setattr(threading.Thread, "start", start_worker)
    result = registry.execute("probe", CTX)
    assert reached.is_set()
    for worker in workers:
        worker.join(2)
        assert not worker.is_alive()
    assert result.error_code == code
    assert len(calls) == calls_expected
    assert futures[0].done()
    assert registry._slots._value == 1
    assert not executor._tasks and not executor._pending and not executor._inflight
    assert registry.executor_health()["state"] == "degraded"
    assert registry.executor_health()["workers_lost"] == 1
    assert registry.audit_entries() == [result.audit]
    monkeypatch.setattr(threading.Thread, "start", original_start)
    assert registry.execute("probe", CTX).ok
    assert len(calls) == calls_expected + 1


def test_new_submission_while_old_worker_is_settling(make_registry, monkeypatch):
    registry, calls, futures = make_registry()
    settled, release = threading.Event(), threading.Event()
    original = registry._executor._settle
    original_running = Future.set_running_or_notify_cancel
    old_workers = []

    def die_first(future):
        if future is futures[0]:
            raise SystemExit("synthetic-first-worker-loss")
        return original_running(future)

    def pause(task):
        result = original(task)
        if task.future is futures[0]:
            old_workers.append(threading.current_thread())
            settled.set()
            assert release.wait(5)
        return result

    monkeypatch.setattr(Future, "set_running_or_notify_cancel", die_first)
    monkeypatch.setattr(registry._executor, "_settle", pause)
    try:
        first = registry.execute("probe", CTX)
        assert settled.wait(2)
        health = registry.executor_health()
        assert health["exiting_workers"] == 1 and health["effective_workers"] == 0
        second = registry.execute("probe", CTX)
        assert first.error_code == "TOOL_EXECUTOR_LOST" and second.ok
        assert calls == [1] and len(registry.audit_entries()) == 2
        assert registry._slots._value == 1
    finally:
        release.set()
        for worker in old_workers:
            worker.join(2)


def test_future_terminal_before_capacity_callback_is_recovered(make_registry, monkeypatch):
    registry, calls, futures = make_registry()
    original = Future._invoke_callbacks
    exited = threading.Event()
    workers = []

    def fail_callbacks(future):
        if futures and future is futures[0] and threading.current_thread().name == "runnerdata-tool":
            workers.append(threading.current_thread())
            exited.set()
            raise SystemExit("synthetic-before-capacity-callback")
        return original(future)

    monkeypatch.setattr(Future, "_invoke_callbacks", fail_callbacks)
    result = registry.execute("probe", CTX)
    assert exited.wait(2)
    for worker in workers:
        worker.join(2)
    assert result.ok and calls == [1]
    assert registry._slots._value == 1
    assert not registry._executor._tasks
    assert registry.audit_entries() == [result.audit]


def test_multiple_losses_with_reap_and_callbacks(make_registry, monkeypatch):
    registry, calls, futures = make_registry(workers=3, timeout=2)
    barrier = threading.Barrier(4)
    original = Future.set_running_or_notify_cancel
    released = []
    original_release = registry._slots.release

    def release_once():
        released.append(1)
        original_release()

    def die(future):
        if future in futures:
            barrier.wait(5)
            raise SystemExit("synthetic-simultaneous-loss")
        return original(future)

    monkeypatch.setattr(registry._slots, "release", release_once)
    monkeypatch.setattr(Future, "set_running_or_notify_cancel", die)
    with ThreadPoolExecutor(max_workers=4) as callers:
        pending = [callers.submit(registry.execute, "probe", CTX) for _ in range(3)]
        barrier.wait(5)
        reaping = callers.submit(registry._executor.reap_orphans)
        results = [future.result(3) for future in pending]
        reaping.result(3)
    registry._executor.shutdown(wait=True)
    assert all(result.error_code == "TOOL_EXECUTOR_LOST" for result in results)
    assert not calls and all(future.done() for future in futures)
    assert len(released) == 3 and registry._slots._value == 3
    assert len(registry.audit_entries()) == 3


def test_worker_dies_before_main_loop_can_be_reaped(make_registry, monkeypatch):
    registry, calls, futures = make_registry(timeout=0.02)
    original_work = registry._executor._work
    workers = []

    def die():
        workers.append(threading.current_thread())
        raise SystemExit("synthetic-before-worker-loop")

    monkeypatch.setattr(registry._executor, "_work", die)
    first = registry.execute("probe", CTX)
    workers[0].join(2)
    assert first.error_code == "TOOL_TIMEOUT"
    assert registry.executor_health()["state"] == "degraded"
    assert futures[0].done() and registry._slots._value == 1
    assert not registry._executor._pending
    monkeypatch.setattr(registry._executor, "_work", original_work)
    assert registry.execute("probe", CTX).ok
    assert calls == [1] and futures[0].done()
    assert registry._slots._value == 1


def test_reap_and_completion_callback_share_one_release(make_registry, monkeypatch):
    registry, calls, futures = make_registry(timeout=2)
    dead, submitted, at_callback, release = (threading.Event() for _ in range(4))
    workers, releases = [], []
    original_submit = registry._executor.submit
    original_callbacks = Future._invoke_callbacks
    original_release = registry._slots.release

    def die():
        workers.append(threading.current_thread())
        dead.set()
        raise SystemExit("synthetic-before-loop")

    def capture(*args, **kwargs):
        future = original_submit(*args, **kwargs)
        submitted.set()
        return future

    def pause_callbacks(future):
        if futures and future is futures[0]:
            at_callback.set()
            assert release.wait(5)
        return original_callbacks(future)

    def count_release():
        releases.append(1)
        original_release()

    monkeypatch.setattr(registry._executor, "_work", die)
    monkeypatch.setattr(registry._executor, "submit", capture)
    monkeypatch.setattr(Future, "_invoke_callbacks", pause_callbacks)
    monkeypatch.setattr(registry._slots, "release", count_release)
    with ThreadPoolExecutor(max_workers=2) as callers:
        pending = callers.submit(registry.execute, "probe", CTX)
        try:
            assert dead.wait(2) and submitted.wait(2)
            workers[0].join(2)
            cancelling = callers.submit(futures[0].cancel)
            assert at_callback.wait(2)
            assert futures[0].done() and registry._slots._value == 0
            registry._executor.reap_orphans()
            assert releases == [1] and registry._slots._value == 1
            release.set()
            assert cancelling.result(2)
            result = pending.result(2)
            assert result.error_code == "TOOL_CANCELLED"
            assert releases == [1] and not calls
            assert registry.audit_entries() == [result.audit]
        finally:
            release.set()


def test_close_serializes_with_replacement_start(make_registry, monkeypatch):
    registry, calls, futures = make_registry(timeout=2)
    original_running = Future.set_running_or_notify_cancel

    def die_first(future):
        if future is futures[0]:
            raise SystemExit("synthetic-before-replacement")
        return original_running(future)

    monkeypatch.setattr(Future, "set_running_or_notify_cancel", die_first)
    assert registry.execute("probe", CTX).error_code == "TOOL_EXECUTOR_LOST"
    entering, release, close_called = threading.Event(), threading.Event(), threading.Event()
    original = threading.Thread.start
    worker_starts = []

    def pause_start(worker):
        if worker.name == "runnerdata-tool":
            worker_starts.append(worker)
            entering.set()
            assert release.wait(5)
        return original(worker)

    monkeypatch.setattr(threading.Thread, "start", pause_start)
    with ThreadPoolExecutor(max_workers=2) as callers:
        pending = callers.submit(registry.execute, "probe", CTX)
        assert entering.wait(2)

        def close():
            close_called.set()
            registry.close()

        closing = callers.submit(close)
        try:
            assert close_called.wait(2)
        finally:
            release.set()
        result = pending.result(3)
        closing.result(3)
    assert result.ok or result.error_code == "TOOL_CANCELLED"
    assert registry.execute("probe", CTX).error_code == "TOOL_CLOSED"
    assert len(worker_starts) == 1
    assert registry._slots._value == 1


def test_exit_cleanup_cannot_create_unbounded_threads(make_registry, monkeypatch):
    registry, calls, futures = make_registry(timeout=2)
    settled, release = threading.Event(), threading.Event()
    original_settle = registry._executor._settle

    def pause(task):
        result = original_settle(task)
        if len(registry._executor._retiring) == 2:
            settled.set()
        assert release.wait(5)
        return result

    def die(future):
        raise SystemExit("synthetic-retiring-worker")

    monkeypatch.setattr(Future, "set_running_or_notify_cancel", die)
    monkeypatch.setattr(registry._executor, "_settle", pause)
    try:
        assert registry.execute("probe", CTX).error_code == "TOOL_EXECUTOR_LOST"
        assert registry.execute("probe", CTX).error_code == "TOOL_EXECUTOR_LOST"
        assert settled.wait(2)
        assert len(registry._executor._retiring) == registry.executor_health()["thread_limit"] == 2
        assert registry.execute("probe", CTX).error_code == "TOOL_CLOSED"
        assert len(registry._executor._retiring) == 2
        assert registry._slots._value == 1 and not calls
    finally:
        release.set()


def test_close_bounded_join_does_not_finish_running_handler(make_registry):
    entered, release = threading.Event(), threading.Event()

    def blocked(**kwargs):
        entered.set()
        assert release.wait(5)
        return {}

    registry, _, futures = make_registry(handler=blocked, timeout=2)
    with ThreadPoolExecutor(max_workers=1) as callers:
        pending = callers.submit(registry.execute, "probe", CTX)
        try:
            assert entered.wait(2)
            registry.close()
            registry.close()
            registry._executor.shutdown(wait=True, join_timeout=0.01)
            assert registry.executor_health()["state"] == "closing"
            assert not registry.executor_health()["quiescent"]
            assert futures[0].running() and registry._slots._value == 0
            assert all(not worker.daemon for worker in registry._executor._threads)
        finally:
            release.set()
        assert pending.result(2).ok
    registry._executor.shutdown(wait=True)
    assert registry.executor_health()["quiescent"]
    assert registry._slots._value == 1


def test_starting_worker_is_not_quiescent(make_registry, monkeypatch):
    registry, _, _ = make_registry()
    original = threading.Thread.start
    snapshots = []

    def inspect_start(worker):
        if worker.name == "runnerdata-tool":
            snapshots.append(registry.executor_health())
        return original(worker)

    monkeypatch.setattr(threading.Thread, "start", inspect_start)
    assert registry.execute("probe", CTX).ok
    assert snapshots[0]["starting_workers"] == 1
    assert snapshots[0]["live_workers"] == 0
    assert not snapshots[0]["quiescent"]
