"""A-R1 三项缺陷专项回归，使用 Event 固定并发交错。"""
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
import logging
import threading

import pytest

from app.core.context import UserContext
from app.tools.registry import ToolRegistry, ToolSpec


CTX = UserContext(1)
SECRET = "synthetic-sensitive-exception-text"


@pytest.fixture
def registry():
    instance = ToolRegistry(allowed_tools=frozenset({"probe"}), max_workers=1)
    yield instance
    instance.close()


@pytest.mark.parametrize("offset,accepted", [
    ("+00:60", False), ("+08:99", False), ("+24:00", False),
    ("-00:60", False), ("-24:00", False),
    ("+00:00", True), ("+08:30", True), ("-08:30", True),
    ("Z", True), ("z", True), ("", False),
])
def test_r1_strict_offset_before_handler(registry, offset, accepted):
    calls = []
    schema = {"type": "object", "properties": {"date": {"type": "string", "format": "date-time"}},
              "required": ["date"]}
    registry.register(ToolSpec("probe", "", schema, lambda **kw: calls.append(kw) or {}))
    result = registry.execute("probe", CTX, date="2026-11-17T08:00:00" + offset)
    assert result.ok is accepted
    assert len(calls) == int(accepted)
    if not accepted:
        assert result.error_code == "VALIDATION_ERROR"


@pytest.mark.parametrize("mutation,code", [
    ("disable", "FORBIDDEN"), ("replace", "TOOL_CONFIGURATION_CHANGED"),
    ("unregister", "NOT_FOUND"), ("scope", "FORBIDDEN"),
    ("reregister", "TOOL_CONFIGURATION_CHANGED"),
])
def test_r2_mutation_during_validation_rejects_old_call(registry, monkeypatch, mutation, code):
    entered, release = threading.Event(), threading.Event()
    old_calls, new_calls = [], []
    original_spec = ToolSpec("probe", "", {"type": "object"},
                             lambda **kw: old_calls.append(kw) or {})
    registry.register(original_spec)
    validator = registry._validators["probe"]
    original_validate = type(validator).is_valid

    def paused(self, instance):
        if self is validator:
            entered.set()
            assert release.wait(5)
        return original_validate(self, instance)

    monkeypatch.setattr(type(validator), "is_valid", paused)
    with ThreadPoolExecutor(max_workers=1) as callers:
        pending = callers.submit(registry.execute, "probe", CTX)
        try:
            assert entered.wait(2)
            if mutation == "unregister":
                registry.unregister("probe")
            elif mutation == "reregister":
                registry.unregister("probe")
                registry.register(original_spec)
            else:
                replacement = replace(original_spec, handler=lambda **kw: new_calls.append(kw) or {})
                if mutation == "disable":
                    replacement = replace(replacement, enabled=False)
                elif mutation == "scope":
                    replacement = replace(replacement, permission_scope="user:write")
                elif mutation == "replace":
                    replacement = replace(replacement, parameters={"type": "object", "required": ["new"]})
                registry.register(replacement, replace=True)
        finally:
            release.set()
        result = pending.result(2)
    assert result.error_code == code
    assert old_calls == new_calls == []
    assert len(registry.audit_entries()) == 1
    # 拒绝发生于 semaphore 准入之前，恢复配置后立即可用。
    registry.register(original_spec, replace=True)
    assert registry.execute("probe", CTX).ok


def test_r2_submitted_task_survives_disable(registry):
    entered, release = threading.Event(), threading.Event()

    def handler(**kw):
        entered.set()
        assert release.wait(5)
        return {"finished": True}

    spec = ToolSpec("probe", "", {"type": "object"}, handler)
    registry.register(spec)
    with ThreadPoolExecutor(max_workers=1) as callers:
        pending = callers.submit(registry.execute, "probe", CTX)
        try:
            assert entered.wait(2)
            registry.register(replace(spec, enabled=False), replace=True)
            assert registry.execute("probe", CTX).error_code == "FORBIDDEN"
        finally:
            release.set()
        result = pending.result(2)
    assert result.ok and result.data == {"finished": True}


def test_r2_submission_failure_returns_slot(registry, monkeypatch):
    registry.register(ToolSpec("probe", "", {"type": "object"}, lambda **kw: {}))
    original = registry._executor.submit

    def fail(*args, **kwargs):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(registry._executor, "submit", fail)
    assert registry.execute("probe", CTX).error_code == "TOOL_CLOSED"
    monkeypatch.setattr(registry._executor, "submit", original)
    assert registry.execute("probe", CTX).ok


@pytest.mark.parametrize("exception_type", [SystemExit, GeneratorExit, KeyboardInterrupt])
def test_r3_handler_control_exception_is_sanitized_and_audited(registry, caplog, exception_type):
    def fail(**kw):
        try:
            raise ValueError(SECRET)
        except ValueError as cause:
            raise exception_type(SECRET) from cause

    registry.register(ToolSpec("probe", "", {"type": "object"}, fail))
    with caplog.at_level(logging.INFO, logger="runnerdata.tools"):
        result = registry.execute("probe", CTX)
    assert not result.ok and result.status == "error"
    assert result.error_code == "INTERNAL_ERROR"
    assert len(registry.audit_entries()) == 1
    assert registry.audit_entries()[0] == result.audit
    assert SECRET not in repr(result) + repr(registry.audit_entries()) + caplog.text
    assert SECRET not in repr([getattr(record, "extra_fields", None) for record in caplog.records])
    # 后续任务证明异常结束释放了名额，旧调用没有补写第二条审计。
    registry.register(ToolSpec("probe", "", {"type": "object"}, lambda **kw: {}), replace=True)
    assert registry.execute("probe", CTX).ok
    assert len(registry.audit_entries()) == 2


def test_r3_caller_keyboard_interrupt_propagates_without_cancelling_worker(registry, monkeypatch):
    entered, release, completed = threading.Event(), threading.Event(), threading.Event()
    futures = []
    original_submit = registry._executor.submit
    original_result = Future.result
    caller_id = threading.get_ident()
    injected = False

    def handler(**kw):
        entered.set()
        assert release.wait(5)
        return {}

    def capture(*args, **kwargs):
        future = original_submit(*args, **kwargs)
        futures.append(future)
        return future

    def interrupted(self, timeout=None):
        nonlocal injected
        if threading.get_ident() == caller_id and not injected:
            injected = True
            assert entered.wait(2)
            raise KeyboardInterrupt(SECRET)
        return original_result(self, timeout)

    monkeypatch.setattr(registry._executor, "submit", capture)
    monkeypatch.setattr(Future, "result", interrupted)
    registry.register(ToolSpec("probe", "", {"type": "object"}, handler))
    try:
        with pytest.raises(KeyboardInterrupt):
            registry.execute("probe", CTX)
        assert len(registry.audit_entries()) == 1
        assert registry.audit_entries()[0]["status"] == "interrupted"
        assert SECRET not in repr(registry.audit_entries())
        assert not futures[0].done()
        assert registry.execute("probe", CTX).error_code == "RATE_LIMITED"
    finally:
        futures[0].add_done_callback(lambda _: completed.set())
        release.set()
        assert completed.wait(2)
    assert sum(a["status"] == "interrupted" for a in registry.audit_entries()) == 1
    assert registry.execute("probe", CTX).ok


def test_r3_late_control_exception_after_timeout_has_one_terminal_audit(registry):
    release, completed = threading.Event(), threading.Event()

    def fail_late(**kw):
        assert release.wait(5)
        raise SystemExit(SECRET)

    registry.register(ToolSpec("probe", "", {"type": "object"}, fail_late, timeout_s=0.01))
    # 完成回调只观察生命周期，保持原有 release callback。
    original_submit = registry._executor.submit
    futures = []

    def capture(*args, **kwargs):
        future = original_submit(*args, **kwargs)
        futures.append(future)
        return future

    registry._executor.submit = capture
    try:
        result = registry.execute("probe", CTX)
        assert result.status == "timeout"
        futures[0].add_done_callback(lambda _: completed.set())
    finally:
        release.set()
        assert completed.wait(2)
    assert len(registry.audit_entries()) == 1
    assert registry.audit_entries()[0]["status"] == "timeout"
    assert SECRET not in repr(result) + repr(registry.audit_entries())
