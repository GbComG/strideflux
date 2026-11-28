"""ToolRegistry：注册 → 列举 → 执行 → 审计。"""

from __future__ import annotations

from datetime import datetime

from app.core.context import UserContext
from app.tools.registry import ToolRegistry, ToolSpec, get_tool_registry


def _seed_activity(db, user_id: int = 1):
    from app.models.activity import Activity

    activity = Activity(
        user_id=user_id,
        activity_type="running",
        started_at=datetime(2026, 11, 1, 7, 0, 0),
        duration_s=1800,
        distance_m=5000,
        avg_hr=150,
        title="tool-test-run",
        is_simulated=0,
        is_manual_edited=0,
    )
    db.add(activity)
    db.commit()
    return activity


def test_builtin_tool_registered_and_listed():
    registry = get_tool_registry()
    names = [tool["name"] for tool in registry.list_tools()]
    assert {"activities_query", "activity_detail", "stats_compute"} <= set(names)
    assert len(names) == len(set(names)), "工具名不得重复"
    spec = registry.get("activities_query")
    assert spec is not None
    assert spec.permission_scope == "user:read"
    assert spec.parameters["type"] == "object"

    stats = registry.get("stats_compute")
    assert stats is not None
    assert stats.permission_scope == "user:read"
    assert "summary" in stats.parameters["properties"]["metric"]["enum"]


def test_execute_returns_real_db_rows_and_writes_audit(db, seeded_user):
    _seed_activity(db, 1)
    registry = get_tool_registry()
    ctx = UserContext(user_id=1)

    result = registry.execute("activities_query", ctx, page_size=10)
    assert result.ok is True
    assert result.data["total"] == 1
    assert result.data["items"][0]["title"] == "tool-test-run"
    assert result.data["meta"]["data_source"] == "database"
    assert result.audit["tool"] == "activities_query"
    assert result.audit["status"] == "ok"
    assert registry.audit_entries()[-1]["tool"] == "activities_query"


def test_tool_respects_user_scope(db, seeded_user, second_user):
    _seed_activity(db, 1)
    result = get_tool_registry().execute("activities_query", UserContext(user_id=2))
    assert result.ok is True
    assert result.data["total"] == 0


def test_unknown_tool_returns_structured_error():
    result = get_tool_registry().execute("no_such_tool", UserContext(user_id=1))
    assert result.ok is False
    assert result.error_code == "NOT_FOUND"


def test_failing_handler_is_audited_not_raised():
    registry = ToolRegistry(allowed_tools=frozenset({"boom"}))

    def boom(**kwargs):
        raise RuntimeError("adapter exploded")

    registry.register(
        ToolSpec(name="boom", description="测试用", parameters={"type": "object"}, handler=boom)
    )
    result = registry.execute("boom", UserContext(user_id=1))
    assert result.ok is False
    assert result.error_code == "INTERNAL_ERROR"
    assert registry.audit_entries()[-1]["status"] == "error"


def test_duplicate_registration_rejected():
    registry = ToolRegistry()
    spec = ToolSpec(name="dup", description="x", parameters={"type": "object"}, handler=lambda **_: None)
    registry.register(spec)
    try:
        registry.register(spec)
    except ValueError as exc:
        assert "已注册" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("重复注册应被拒绝")
    registry.register(spec, replace=True)


def test_openai_tool_schema_shape():
    schemas = get_tool_registry().openai_tool_schemas()
    assert schemas[0]["type"] == "function"
    assert schemas[0]["function"]["name"] == "activities_query"


def test_builtin_query_runs_service_in_worker_owned_session(db, seeded_user, monkeypatch):
    import threading
    from app.services.activities import get_activity_service

    _seed_activity(db, 1)
    main_thread = threading.get_ident()
    observed = []
    service = get_activity_service()
    original = service.list

    def traced(user_id, worker_db, query):
        observed.append((threading.get_ident(), worker_db is db, user_id))
        return original(user_id, worker_db, query)

    monkeypatch.setattr(service, "list", traced)
    result = get_tool_registry().execute("activities_query", UserContext(1), include_simulated=False)
    assert result.ok and result.data["total"] == 1
    assert result.data["meta"]["includes_simulated"] is False
    assert observed == [(observed[0][0], False, 1)]
    assert observed[0][0] != main_thread


def test_builtin_string_false_and_bad_page_size_never_reach_service(monkeypatch):
    from app.services.activities import get_activity_service

    calls = []
    monkeypatch.setattr(get_activity_service(), "list", lambda *a: calls.append(a))
    registry = get_tool_registry()
    for params in ({"include_simulated": "false"}, {"page_size": 51}, {"user_id": 2}):
        result = registry.execute("activities_query", UserContext(1), **params)
        assert result.error_code == "VALIDATION_ERROR"
    assert not calls
