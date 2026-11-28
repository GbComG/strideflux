"""A 阶段真实执行门测试，数据库用显式隔离 SQLite 模式。"""
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import threading

import pytest

from app.core.context import UserContext
from app.core.errors import NotFoundError
from app.tools.registry import ToolRegistry, ToolSpec

CTX = UserContext(user_id=1)
SCHEMA = {"type": "object", "properties": {
    "flag": {"type": "boolean"}, "n": {"type": "integer", "minimum": 1, "maximum": 5},
    "mode": {"enum": ["list", "detail"]},
    "date": {"type": "string", "format": "date-time"}}, "required": ["flag"]}


@pytest.fixture
def setup_tool():
    registries = []
    def make(handler=None, schema=None, **options):
        registry_options = options.pop("registry_options", {})
        registry = ToolRegistry(allowed_tools=frozenset({"probe"}), **registry_options)
        calls = []
        def record(**kwargs):
            calls.append(kwargs)
            return {"value": kwargs.get("flag")}
        spec = ToolSpec("probe", "test", schema or SCHEMA, handler or record, **options)
        registry.register(spec)
        registries.append(registry)
        return registry, calls
    yield make
    for registry in registries:
        registry.close()


def test_valid_object_and_keyword_inputs(setup_tool):
    registry, calls = setup_tool()
    assert registry.execute("probe", CTX, {"flag": False}).data == {"value": False}
    assert registry.execute("probe", CTX, flag=True).ok
    assert calls[0]["user_ctx"] is CTX
    assert registry.audit_entries()[-1]["persisted"] is False


@pytest.mark.parametrize("params", [[], None, "x", {}, {"flag": "false"}, {"flag": 1},
    {"flag": True, "extra": 1}, {"flag": True, "n": 0}, {"flag": True, "n": 6},
    {"flag": True, "n": False}, {"flag": True, "mode": "write"},
    {"flag": True, "date": "bad"}, {"flag": True, "user_id": 2},
    {"flag": True, "user_ctx": 2}, {"flag": True, "max_items": 900},
    {"flag": True, "n": float("nan")}])
def test_invalid_input_never_calls_handler(setup_tool, params):
    registry, calls = setup_tool()
    result = registry.execute("probe", CTX, params)
    assert result.error_code == "VALIDATION_ERROR"
    assert result.status == "rejected"
    assert calls == []
    assert result.audit["call_id"]


def test_reserved_keyword_and_mixed_inputs(setup_tool):
    registry, calls = setup_tool()
    for result in [registry.execute("probe", CTX, flag=True, user_ctx=UserContext(2)),
                   registry.execute("probe", CTX, {"flag": True}, flag=True)]:
        assert result.error_code == "VALIDATION_ERROR"
    assert not calls


@pytest.mark.parametrize("ctx", [None, {}, UserContext(1, False), UserContext(True), UserContext(0)])
def test_context_is_mandatory_and_authenticated(setup_tool, ctx):
    registry, calls = setup_tool()
    result = registry.execute("probe", ctx, flag=True)
    assert result.error_code == "UNAUTHORIZED"
    assert result.status == "denied"
    assert not calls


@pytest.mark.parametrize("scope", ["user:write", "admin", "", "unknown"])
def test_scope_denied_before_handler(setup_tool, scope):
    registry, calls = setup_tool(permission_scope=scope)
    assert registry.execute("probe", CTX, flag=True).error_code == "FORBIDDEN"
    assert not registry.list_tools()
    assert not registry.openai_tool_schemas()
    assert not calls


def test_disabled_and_unknown(setup_tool):
    registry, calls = setup_tool(enabled=False)
    assert registry.execute("probe", CTX, flag=True).error_code == "FORBIDDEN"
    assert registry.execute("absent", CTX).error_code == "NOT_FOUND"
    assert not calls


def test_default_allowlist_does_not_trust_registration():
    registry = ToolRegistry()
    calls = []
    registry.register(ToolSpec("probe", "", {"type": "object"}, lambda **kw: calls.append(kw)))
    try:
        assert registry.execute("probe", CTX).error_code == "FORBIDDEN"
        assert not registry.list_tools()
        assert not calls
    finally:
        registry.close()


@pytest.mark.parametrize("exc", [RuntimeError("api_key=secret TOKEN=private run-title"),
                                NotFoundError("private run-title")])
def test_no_sensitive_text_in_result_audit_or_logs(setup_tool, exc):
    def fail(**kwargs):
        raise exc
    registry, _ = setup_tool(fail, {"type": "object", "properties": {"note": {"type": "string"}}})
    records = []

    class _Collect(logging.Handler):
        def emit(self, record):
            records.append(record)

    logger = logging.getLogger("runnerdata.tools")
    handler = _Collect()
    handler.setLevel(logging.DEBUG)
    previous_level = logger.level
    previous_disable = logging.root.manager.disable
    previous_disabled = logger.disabled
    logger.addHandler(handler)
    logger.disabled = False
    logger.setLevel(logging.DEBUG)
    logging.disable(logging.NOTSET)
    try:
        result = registry.execute("probe", CTX, note="private run-title")
    finally:
        logging.disable(previous_disable)
        logger.removeHandler(handler)
        logger.setLevel(previous_level)
        logger.disabled = previous_disabled
    rendered = repr(result) + repr(registry.audit_entries())
    rendered += "\n".join(record.getMessage() for record in records)
    rendered += repr([getattr(record, "extra_fields", {}) for record in records])
    assert "private run-title" not in rendered
    assert "api_key=secret" not in rendered
    assert result.error_code in ("INTERNAL_ERROR", "NOT_FOUND")
    if isinstance(exc, RuntimeError):
        error = next(r for r in records if r.message == "tool_handler_error")
        assert error.extra_fields["exception_type"] == "RuntimeError"
        assert error.extra_fields["call_id"] == result.audit["call_id"]


def test_timeout_retains_slot_until_worker_finishes(setup_tool):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    def blocked(**kwargs):
        entered.set()
        try:
            assert release.wait(5)
            return []
        finally:
            finished.set()
    registry, _ = setup_tool(blocked, timeout_s=0.03, registry_options={"max_workers": 1})
    try:
        result = registry.execute("probe", CTX, flag=True)
        assert entered.is_set()
        assert result.status == "timeout" and result.error_code == "TOOL_TIMEOUT"
        assert not finished.is_set()
        assert registry.execute("probe", CTX, flag=True).error_code == "RATE_LIMITED"
    finally:
        release.set()
        assert finished.wait(2)
    # close(wait=False) also rejects new work, without pretending to terminate workers.
    registry.close()
    assert registry.execute("probe", CTX, flag=True).error_code == "TOOL_CLOSED"


def test_simultaneous_admission_is_bounded(setup_tool):
    entered, release = threading.Event(), threading.Event()
    def blocked(**kwargs):
        entered.set()
        assert release.wait(5)
        return []
    registry, _ = setup_tool(blocked, timeout_s=2, registry_options={"max_workers": 1})
    with ThreadPoolExecutor(max_workers=1) as caller:
        first = caller.submit(registry.execute, "probe", CTX, flag=True)
        try:
            assert entered.wait(2)
            for _ in range(12):
                assert registry.execute("probe", CTX, flag=True).error_code == "RATE_LIMITED"
        finally:
            release.set()
        assert first.result(2).ok
    assert registry.execute("probe", CTX, flag=True).ok


@pytest.mark.parametrize("params,options", [({"flag": True, "s": "x" * 9}, {"max_string_chars": 8}),
    ({"flag": True, "xs": [0] * 4}, {"max_input_items": 3}),
    ({"flag": True}, {"max_input_bytes": 4})])
def test_input_limits(setup_tool, params, options):
    registry, calls = setup_tool(registry_options=options)
    assert registry.execute("probe", CTX, params).error_code == "INPUT_LIMIT_EXCEEDED"
    assert not calls


@pytest.mark.parametrize("data,options", [([0] * 3, {"max_items": 2}),
    ({"items": [0] * 3}, {"max_items": 2}),
    ({"text": "中文" * 10}, {"registry_options": {"max_output_bytes": 30}})])
def test_output_limits_are_explicit_not_truncated(setup_tool, data, options):
    registry, _ = setup_tool(lambda **kw: data, **options)
    result = registry.execute("probe", CTX, flag=True)
    assert result.error_code == "OUTPUT_LIMIT_EXCEEDED"
    assert result.data is None


def test_exact_output_byte_boundary(setup_tool):
    data = {"text": "中文"}
    size = len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())
    registry, _ = setup_tool(lambda **kw: data, registry_options={"max_output_bytes": size})
    assert registry.execute("probe", CTX, flag=True).data == data


def test_no_session_or_python_object_can_cross_worker_boundary(setup_tool):
    registry, calls = setup_tool()
    assert registry.execute("probe", CTX, flag=True, session=object()).error_code == "VALIDATION_ERROR"
    assert not calls


def test_schema_mutations_do_not_bypass_validation(setup_tool):
    schema = {"type": "object", "properties": {"flag": {"type": "boolean"}}, "required": ["flag"]}
    registry, calls = setup_tool(schema=schema)
    schema["required"] = []
    registry.get("probe").parameters["required"] = []
    registry.list_tools()[0]["parameters"]["required"] = []
    assert registry.execute("probe", CTX).error_code == "VALIDATION_ERROR"
    assert not calls


def test_audit_is_bounded_and_copied(setup_tool):
    registry, _ = setup_tool(registry_options={"audit_capacity": 2})
    for _ in range(3):
        result = registry.execute("probe", CTX, flag=True)
    assert len(registry.audit_entries()) == 2
    result.audit["status"] = "changed"
    registry.audit_entries()[0]["status"] = "changed"
    assert all(a["status"] == "ok" for a in registry.audit_entries())


def test_refs_rejected_without_remote_resolution(setup_tool):
    with pytest.raises(ValueError, match="内联"):
        setup_tool(schema={"type": "object", "properties": {"x": {"$ref": "https://invalid.test"}}})


@pytest.mark.parametrize("date", ["2026-11-17T08:00:00Z", "2026-11-17T08:00:00+08:00"])
def test_valid_date_time(setup_tool, date):
    registry, calls = setup_tool()
    assert registry.execute("probe", CTX, flag=True, date=date).ok
    assert len(calls) == 1


@pytest.mark.parametrize("date", ["2026-02-30T08:00:00Z", "2026-11-17", "2026-11-17T08:00:00"])
def test_invalid_date_time(setup_tool, date):
    registry, calls = setup_tool()
    assert registry.execute("probe", CTX, flag=True, date=date).error_code == "VALIDATION_ERROR"
    assert not calls


def test_nested_input_limit_and_non_json_output(setup_tool):
    registry, calls = setup_tool()
    params = {"flag": True}
    for _ in range(20):
        params = {"child": params}
    assert registry.execute("probe", CTX, params).error_code == "INPUT_LIMIT_EXCEEDED"
    assert not calls
    registry, _ = setup_tool(lambda **kw: object())
    assert registry.execute("probe", CTX, flag=True).error_code == "INTERNAL_ERROR"


def test_handler_timeout_exception_is_not_wait_timeout(setup_tool):
    def fail(**kw):
        raise TimeoutError("sensitive internal timeout")
    registry, _ = setup_tool(fail)
    result = registry.execute("probe", CTX, flag=True)
    assert result.error_code == "INTERNAL_ERROR" and result.status == "error"


def test_portable_fixture_preserves_runtime_metadata():
    from app.models.user import User
    assert "ON UPDATE" in str(User.__table__.c.updated_at.server_default.arg)
