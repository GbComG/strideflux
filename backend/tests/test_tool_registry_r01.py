"""R-01 提交回滚，真实 Thread.start 边界及启动确认交错。"""
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from app.core.context import UserContext
from app.tools.registry import ToolRegistry, ToolSpec

CTX = UserContext(1)
ERRORS = [RuntimeError, MemoryError, SystemExit, KeyboardInterrupt]
SECRET = "synthetic-start-exception-detail"


@pytest.fixture
def make_registry(monkeypatch):
    registries = []

    def make(workers=1, handler=None):
        registry = ToolRegistry(allowed_tools=frozenset({"probe"}), max_workers=workers)
        calls, futures, releases = [], [], []

        def record(**kwargs):
            calls.append(kwargs.get("tag"))
            return handler(**kwargs) if handler else {}

        registry.register(ToolSpec("probe", "", {"type": "object", "properties": {
            "tag": {"type": "string"}}}, record, timeout_s=2))
        original_submit = registry._executor.submit
        original_release = registry._slots.release

        def capture(*args, **kwargs):
            futures.append(kwargs["future"])
            return original_submit(*args, **kwargs)

        def release():
            releases.append(1)
            original_release()

        monkeypatch.setattr(registry._executor, "submit", capture)
        monkeypatch.setattr(registry._slots, "release", release)
        registries.append(registry)
        return registry, calls, futures, releases

    yield make
    for registry in registries:
        registry.close()
        registry._executor.shutdown(wait=True, cancel_futures=True)


def invoke_failure(registry, error):
    if isinstance(error, Exception):
        result = registry.execute("probe", CTX, tag="failed")
        assert result.error_code == "TOOL_CLOSED" and result.status == "rejected"
        return result.audit
    with pytest.raises(type(error)) as raised:
        registry.execute("probe", CTX, tag="failed")
    assert raised.value is error
    audit = registry.audit_entries()[-1]
    assert audit["status"] == "interrupted" and audit["error_code"] == "TOOL_WAIT_INTERRUPTED"
    return audit


@pytest.mark.parametrize("error_type", ERRORS)
@pytest.mark.parametrize("phase", ["before_start", "after_start", "unconfirmed_start"])
def test_start_failure_is_terminal_and_never_executes(make_registry, monkeypatch, caplog, error_type, phase):
    registry, calls, futures, releases = make_registry()
    original_start = threading.Thread.start
    created = []
    error = error_type(SECRET)

    def fail(worker):
        if worker.name == "runnerdata-tool":
            created.append(worker)
            if phase == "after_start":
                original_start(worker)
            raise error
        return original_start(worker)

    monkeypatch.setattr(threading.Thread, "start", fail)
    audit = invoke_failure(registry, error)
    monkeypatch.setattr(threading.Thread, "start", original_start)
    if phase == "after_start":
        created[0].join(2)
        assert not created[0].is_alive()
    assert futures[0].cancelled()
    assert registry.audit_entries() == [audit]
    assert releases == [1] and registry._slots._value == 1
    assert not registry._executor._tasks
    assert not registry._executor._pending and not registry._executor._inflight
    assert not calls
    assert SECRET not in repr(audit) + caplog.text
    assert registry.execute("probe", CTX, tag="recovered").ok
    if phase == "unconfirmed_start":
        # start 抛出时没有启动证据，模拟迟到的真实线程入口。
        original_start(created[0])
        created[0].join(2)
        assert not created[0].is_alive()
    assert calls == ["recovered"]
    assert releases == [1, 1] and registry._slots._value == 1
    assert len(registry.audit_entries()) == 2
    assert not registry._executor._tasks


@pytest.mark.parametrize("error_type", ERRORS)
def test_start_failure_overlaps_close(make_registry, monkeypatch, error_type):
    registry, calls, futures, releases = make_registry()
    entering, release, closing = threading.Event(), threading.Event(), threading.Event()
    original_start = threading.Thread.start
    error = error_type(SECRET)

    def fail(worker):
        if worker.name == "runnerdata-tool":
            entering.set()
            assert release.wait(5)
            raise error
        return original_start(worker)

    def close():
        closing.set()
        registry.close()

    monkeypatch.setattr(threading.Thread, "start", fail)
    with ThreadPoolExecutor(max_workers=2) as callers:
        call = callers.submit(invoke_failure, registry, error)
        try:
            assert entering.wait(2)
            closed = callers.submit(close)
            assert closing.wait(2)
        finally:
            release.set()
        audit = call.result(3)
        closed.result(3)
    assert registry.audit_entries() == [audit]
    assert futures[0].cancelled() and releases == [1]
    assert not calls and not registry._executor._tasks
    assert not registry._executor._pending and not registry._executor._inflight
    monkeypatch.setattr(threading.Thread, "start", original_start)
    assert registry.execute("probe", CTX).error_code == "TOOL_CLOSED"
    assert releases == [1] and registry._slots._value == 1


@pytest.mark.parametrize("error_type", ERRORS)
def test_start_failure_preserves_other_running_handler(make_registry, monkeypatch, error_type):
    entered, release = threading.Event(), threading.Event()

    def handler(**kwargs):
        if kwargs.get("tag") == "running":
            entered.set()
            assert release.wait(5)
        return {}

    registry, calls, futures, releases = make_registry(workers=2, handler=handler)
    original_start = threading.Thread.start
    error = error_type(SECRET)
    aborted = []

    def fail_after_start(worker):
        if worker.name == "runnerdata-tool":
            aborted.append(worker)
            original_start(worker)
            raise error
        return original_start(worker)

    with ThreadPoolExecutor(max_workers=1) as callers:
        running = callers.submit(registry.execute, "probe", CTX, tag="running")
        try:
            assert entered.wait(2)
            monkeypatch.setattr(threading.Thread, "start", fail_after_start)
            invoke_failure(registry, error)
            monkeypatch.setattr(threading.Thread, "start", original_start)
            aborted[0].join(2)
            assert futures[0].running() and futures[1].cancelled()
            assert registry._slots._value == 1 and releases == [1]
            assert len(registry._executor._tasks) == 1
        finally:
            release.set()
        assert running.result(2).ok
    assert calls == ["running"] and releases == [1, 1]
    assert registry._slots._value == 2 and len(registry.audit_entries()) == 2


def test_failure_after_publication_removes_cancelled_indexes(make_registry, monkeypatch):
    registry, calls, futures, releases = make_registry()
    release = threading.Event()
    original_work = registry._executor._work
    original_submit = registry._executor.submit

    def paused():
        assert release.wait(5)
        original_work()

    def fail_after_submit(*args, **kwargs):
        original_submit(*args, **kwargs)
        raise MemoryError(SECRET)

    monkeypatch.setattr(registry._executor, "_work", paused)
    monkeypatch.setattr(registry._executor, "submit", fail_after_submit)
    try:
        invoke_failure(registry, MemoryError(SECRET))
        assert futures[0].cancelled() and releases == [1]
        assert not registry._executor._tasks
        assert not registry._executor._pending and not registry._executor._inflight
        assert not calls and len(registry.audit_entries()) == 1
    finally:
        release.set()


def test_constructor_failure_has_no_worker_or_task(make_registry, monkeypatch):
    registry, calls, futures, releases = make_registry()

    def fail_constructor(*args, **kwargs):
        raise MemoryError(SECRET)

    with monkeypatch.context() as scoped:
        scoped.setattr(threading, "Thread", fail_constructor)
        invoke_failure(registry, MemoryError(SECRET))
    assert futures[0].cancelled() and releases == [1] and not calls
    assert not registry._executor._threads and not registry._executor._starting
    assert not registry._executor._tasks and not registry._executor._pending
    assert registry.execute("probe", CTX).ok
