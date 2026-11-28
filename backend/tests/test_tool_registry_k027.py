"""K-027 专项：worker 意外退出后的终态、名额与关闭语义。

全部使用 Event / Barrier / Future 方法注入构造确定性竞态，不使用 sleep 制造时序。
注入点只改内存中的 `Future` 方法或执行器私有引用，测试结束即恢复。
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor

import pytest

from app.core.context import UserContext
from app.tools.registry import (
    ToolRegistry,
    ToolSpec,
    WorkerLostBeforeStart,
    WorkerLostDuringExecution,
)

pytestmark = pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")

CTX = UserContext(1)


@pytest.fixture()
def registry():
    instance = ToolRegistry(allowed_tools=frozenset({"probe"}), max_workers=1)
    yield instance
    instance.close()
    instance._executor.shutdown(wait=True, cancel_futures=True)


def available_slots(registry, limit=6):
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


def register_probe(registry, handler, *, timeout_s=5.0, schema=None):
    registry.register(ToolSpec("probe", "", schema or {"type": "object"}, handler,
                               timeout_s=timeout_s))


def capture_future(registry, monkeypatch):
    """记录 execute 内部创建的 Future，用于断言其终态。"""
    sink: list[Future] = []
    original = registry._executor.submit

    def capture(*args, **kwargs):
        future = original(*args, **kwargs)
        sink.append(future)
        return future

    monkeypatch.setattr(registry._executor, "submit", capture)
    return sink


def inject_future_failure(monkeypatch, method: str, sink: list[Future]):
    """把指定目标 Future 的某个方法替换为抛 SystemExit（模拟 worker 退出）。"""
    original = getattr(Future, method)
    reached = threading.Event()
    fired = {"done": False}

    def dying(future_self, *args, **kwargs):
        if sink and future_self is sink[0] and not fired["done"]:
            fired["done"] = True
            reached.set()
            raise SystemExit(f"worker-exit:{method}")
        return original(future_self, *args, **kwargs)

    monkeypatch.setattr(Future, method, dying)
    return reached


def execute_in_thread(registry, result_sink: dict, done: threading.Event, **kwargs):
    def run():
        try:
            result_sink["result"] = registry.execute("probe", CTX, **kwargs)
        finally:
            done.set()

    thread = threading.Thread(target=run, name="caller")
    thread.start()
    return thread


# 1 -------------------------------------------------------------------------
def test_worker_dies_before_handler_is_terminal_and_frees_slot(registry, monkeypatch):
    calls = []
    register_probe(registry, lambda **kw: calls.append(kw) or {"ok": True})
    sink = capture_future(registry, monkeypatch)
    reached = inject_future_failure(monkeypatch, "set_running_or_notify_cancel", sink)

    result = {}
    done = threading.Event()
    thread = execute_in_thread(registry, result, done)
    assert reached.wait(5)
    assert done.wait(10)
    thread.join(5)

    outcome = result["result"]
    assert outcome.error_code == "TOOL_EXECUTOR_LOST" and outcome.status == "error"
    assert calls == []                      # handler 从未运行
    assert sink[0].done() and not sink[0].cancelled()
    assert isinstance(sink[0].exception(), WorkerLostBeforeStart)
    assert available_slots(registry) == 1   # 名额已回收
    assert registry._executor.health()["workers_lost"] == 1
    assert registry._executor.health()["inflight"] == 0


# 2 -------------------------------------------------------------------------
def test_worker_dies_after_handler_marks_outcome_unknown_without_replay(registry, monkeypatch):
    calls = []
    ran = threading.Event()

    def handler(**kw):
        calls.append(kw)
        ran.set()
        return {"side_effect": True}

    register_probe(registry, handler)
    sink = capture_future(registry, monkeypatch)
    reached = inject_future_failure(monkeypatch, "set_result", sink)

    result = {}
    done = threading.Event()
    thread = execute_in_thread(registry, result, done)
    assert reached.wait(5)
    assert ran.wait(5)
    assert done.wait(10)
    thread.join(5)

    outcome = result["result"]
    assert outcome.error_code == "TOOL_OUTCOME_UNKNOWN" and outcome.status == "unknown"
    assert len(calls) == 1                  # handler 确实执行过一次
    assert isinstance(sink[0].exception(), WorkerLostDuringExecution)
    assert available_slots(registry) == 1

    # 系统不会自动重放：没有新调用前，副作用计数不变
    assert len(calls) == 1
    assert registry.execute("probe", CTX).ok
    assert len(calls) == 2                  # 只有新的显式调用增加一次


# 3 -------------------------------------------------------------------------
def test_capacity_is_usable_after_loss(registry, monkeypatch):
    register_probe(registry, lambda **kw: {"ok": True})
    sink = capture_future(registry, monkeypatch)
    reached = inject_future_failure(monkeypatch, "set_running_or_notify_cancel", sink)
    result, done = {}, threading.Event()
    thread = execute_in_thread(registry, result, done)
    assert reached.wait(5) and done.wait(10)
    thread.join(5)

    assert result["result"].error_code == "TOOL_EXECUTOR_LOST"
    assert available_slots(registry) == 1
    assert registry.execute("probe", CTX).ok     # 恢复后仍可执行（新任务，不是重放）


# 4 -------------------------------------------------------------------------
def test_consecutive_worker_losses_each_reach_terminal_state(registry, monkeypatch):
    register_probe(registry, lambda **kw: {"ok": True})
    codes = []
    for _ in range(3):
        sink = capture_future(registry, monkeypatch)
        reached = inject_future_failure(monkeypatch, "set_running_or_notify_cancel", sink)
        result, done = {}, threading.Event()
        thread = execute_in_thread(registry, result, done)
        assert reached.wait(5) and done.wait(10)
        thread.join(5)
        monkeypatch.setattr(Future, "set_running_or_notify_cancel",
                            Future.__dict__["set_running_or_notify_cancel"].__get__(None, Future))
        codes.append(result["result"].error_code)
        assert sink[0].done()
        assert available_slots(registry) == 1
    assert codes == ["TOOL_EXECUTOR_LOST"] * 3
    assert registry.execute("probe", CTX).ok
    assert registry._executor.health()["workers_lost"] == 3


# 5 -------------------------------------------------------------------------
def test_single_worker_loss_does_not_block_other_worker(monkeypatch):
    registry = ToolRegistry(allowed_tools=frozenset({"probe"}), max_workers=2)
    calls: list[str] = []
    register_probe(registry, lambda **kw: calls.append(kw.get("tag", "")) or {"ok": True},
                   schema={"type": "object", "properties": {"tag": {"type": "string"}}})
    sink = capture_future(registry, monkeypatch)
    reached = inject_future_failure(monkeypatch, "set_running_or_notify_cancel", sink)
    try:
        first, done = {}, threading.Event()
        thread = execute_in_thread(registry, first, done, tag="first")
        assert reached.wait(5) and done.wait(10)
        thread.join(5)
        assert first["result"].error_code == "TOOL_EXECUTOR_LOST"

        second = registry.execute("probe", CTX, tag="second")
        assert second.ok
        assert calls == ["second"]              # 只有健康 worker 执行了业务逻辑
        assert available_slots(registry) == 2   # 两个名额都可用
        assert registry._executor.health()["live_workers"] >= 1
    finally:
        registry.close()
        registry._executor.shutdown(wait=True, cancel_futures=True)


# 6 -------------------------------------------------------------------------
def test_worker_loss_concurrent_with_close_returns_promptly(registry, monkeypatch):
    """确定性并发：worker 在领取后死，close() 同时进入；两者都必须收敛且不阻塞。"""
    register_probe(registry, lambda **kw: {"ok": True})
    sink = capture_future(registry, monkeypatch)
    original = Future.set_running_or_notify_cancel
    claimed = threading.Event()
    close_entered = threading.Event()
    fired = {"done": False}

    def dying(future_self):
        if sink and future_self is sink[0] and not fired["done"]:
            fired["done"] = True
            claimed.set()
            # 等 close() 真正进入后再退出：保证"worker 退出"与 close 重叠
            assert close_entered.wait(5)
            raise SystemExit("worker-exit:concurrent-close")
        return original(future_self)

    monkeypatch.setattr(Future, "set_running_or_notify_cancel", dying)
    result, done = {}, threading.Event()
    thread = execute_in_thread(registry, result, done)
    assert claimed.wait(5)

    close_done = threading.Event()

    def closer():
        close_entered.set()
        registry.close()
        close_done.set()

    closer_thread = threading.Thread(target=closer, name="closer")
    closer_thread.start()
    assert done.wait(10), "调用线程必须收敛"
    assert close_done.wait(5), "close() 不得被悬挂 Future 阻塞"
    thread.join(5)
    closer_thread.join(5)

    assert result["result"].error_code == "TOOL_EXECUTOR_LOST"
    assert sink[0].done()
    assert registry.executor_health()["state"] == "closed"


# 7 -------------------------------------------------------------------------
def test_worker_loss_concurrent_with_new_submission(registry, monkeypatch):
    register_probe(registry, lambda **kw: {"ok": True})
    sink = capture_future(registry, monkeypatch)
    reached = inject_future_failure(monkeypatch, "set_running_or_notify_cancel", sink)
    result, done = {}, threading.Event()
    thread = execute_in_thread(registry, result, done)
    assert reached.wait(5) and done.wait(10)
    thread.join(5)

    second = registry.execute("probe", CTX)
    assert second.ok
    assert len(sink) == 2 and sink[1].done() and sink[1].result(2) == (None, None, {"ok": True})


# 8 -------------------------------------------------------------------------
def test_repeated_close_is_idempotent(registry):
    register_probe(registry, lambda **kw: {"ok": True})
    registry.close()
    registry.close()
    registry.close()
    health = registry.executor_health()
    assert health["state"] == "closed" and health["pending"] == 0
    assert registry.execute("probe", CTX).error_code == "TOOL_CLOSED"


# 9 -------------------------------------------------------------------------
def test_future_terminal_and_no_inflight_residue(registry, monkeypatch):
    register_probe(registry, lambda **kw: {"ok": True})
    sink = capture_future(registry, monkeypatch)
    reached = inject_future_failure(monkeypatch, "set_running_or_notify_cancel", sink)
    result, done = {}, threading.Event()
    thread = execute_in_thread(registry, result, done)
    assert reached.wait(5) and done.wait(10)
    thread.join(5)

    assert sink[0].done()
    health = registry.executor_health()
    assert health["inflight"] == 0 and health["pending"] == 0


# 10 ------------------------------------------------------------------------
def test_exactly_one_terminal_audit_per_call(registry, monkeypatch):
    register_probe(registry, lambda **kw: {"ok": True})
    sink = capture_future(registry, monkeypatch)
    reached = inject_future_failure(monkeypatch, "set_running_or_notify_cancel", sink)
    result, done = {}, threading.Event()
    thread = execute_in_thread(registry, result, done)
    assert reached.wait(5) and done.wait(10)
    thread.join(5)

    entries = registry.audit_entries()
    assert len(entries) == 1
    assert entries[0]["status"] == "error"
    assert entries[0]["error_code"] == "TOOL_EXECUTOR_LOST"
    assert entries[0] == result["result"].audit


# 11 ------------------------------------------------------------------------
def test_slot_released_exactly_once_per_task(registry, monkeypatch):
    register_probe(registry, lambda **kw: {"ok": True})
    releases = {"count": 0}
    original_release = registry._slots.release

    def counting_release():
        releases["count"] += 1
        return original_release()

    monkeypatch.setattr(registry._slots, "release", counting_release)
    sink = capture_future(registry, monkeypatch)
    reached = inject_future_failure(monkeypatch, "set_running_or_notify_cancel", sink)
    result, done = {}, threading.Event()
    thread = execute_in_thread(registry, result, done)
    assert reached.wait(5) and done.wait(10)
    thread.join(5)

    assert releases["count"] == 1
    assert registry._slots._value == 1          # 只读检查容量，不触发 release
    assert registry.execute("probe", CTX).ok
    assert releases["count"] == 2               # 第二个任务各释放一次，没有重复释放
    assert registry._slots._value == 1


# 12 ------------------------------------------------------------------------
def test_outcome_unknown_is_never_replayed_automatically(registry, monkeypatch):
    calls = []

    def handler(**kw):
        calls.append(kw)
        return {"side_effect": True}

    register_probe(registry, handler)
    sink = capture_future(registry, monkeypatch)
    reached = inject_future_failure(monkeypatch, "set_result", sink)
    result, done = {}, threading.Event()
    thread = execute_in_thread(registry, result, done)
    assert reached.wait(5) and done.wait(10)
    thread.join(5)

    assert result["result"].error_code == "TOOL_OUTCOME_UNKNOWN"
    assert len(calls) == 1
    # 关闭执行器也不会触发任何重放
    registry.close()
    assert len(calls) == 1


# 13 ------------------------------------------------------------------------
def test_health_state_transitions(registry, monkeypatch):
    register_probe(registry, lambda **kw: {"ok": True})
    assert registry.executor_health()["state"] == "ok"
    sink = capture_future(registry, monkeypatch)
    reached = inject_future_failure(monkeypatch, "set_running_or_notify_cancel", sink)
    result, done = {}, threading.Event()
    thread = execute_in_thread(registry, result, done)
    assert reached.wait(5) and done.wait(10)
    thread.join(5)
    assert registry.executor_health()["state"] == "degraded"
    registry.close()
    assert registry.executor_health()["state"] == "closed"


# 14 ------------------------------------------------------------------------
def test_close_and_shutdown_join_timeout_with_hung_handler(registry):
    release = threading.Event()
    entered = threading.Event()

    def handler(**kw):
        entered.set()
        assert release.wait(10)
        return {"ok": True}

    register_probe(registry, handler, timeout_s=0.5)
    with ThreadPoolExecutor(max_workers=1) as callers:
        pending = callers.submit(registry.execute, "probe", CTX)
        try:
            assert entered.wait(5)
            started = time.monotonic()
            registry.close()
            registry._executor.shutdown(wait=True, join_timeout=0.2)
            assert time.monotonic() - started < 5, "关闭不得无限等待悬挂任务"
        finally:
            release.set()
        # 关闭未被悬挂任务阻塞；调用线程要么拿到结果，要么按 timeout_s 返回超时
        final = pending.result(5)
        assert final.error_code in {None, "TOOL_TIMEOUT"}
