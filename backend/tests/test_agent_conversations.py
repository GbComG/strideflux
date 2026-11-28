import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from time import monotonic, sleep
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.agent.llm import LlmConfig, LlmResponse, LlmToolCall, LlmUpstreamError
from app.agent.orchestrator import AgentChatResult, AgentOrchestrator
from app.core.context import UserContext, get_user_context
from app.core.db import SessionLocal, engine
from app.core.errors import ConflictError
from app.models.agent import AgentConversation, AgentMessage, AgentToolCall
from app.services import agent_conversations as service
from app.tools.registry import ToolRegistry, ToolSpec


def test_turn_is_committed_before_execution_and_same_id_replays(seeded_user):
    user = UserContext(seeded_user.id)
    conversation = service.create_conversation(user.user_id, None)
    key = str(uuid4())

    class Orchestrator:
        calls = 0

        def chat(self, **kwargs):
            self.calls += 1
            with SessionLocal() as db:
                rows = list(db.scalars(select(AgentMessage).order_by(AgentMessage.id)))
                assert [(row.role, row.state, row.request_key) for row in rows] == [
                    ("user", "completed", key), ("assistant", "running", key),
                ]
            return AgentChatResult(answer="已完成")

    agent = Orchestrator()
    turn, answer = service.send_message(user, conversation.id, key, "问题", agent)
    replay, stored = service.send_message(user, conversation.id, key, "问题", agent)
    assert turn == replay
    assert (answer.id, stored.id, stored.state, stored.content) == (
        turn.assistant_message_id, turn.assistant_message_id, "completed", "已完成",
    )
    with pytest.raises(ConflictError, match="已用于其他消息"):
        service.send_message(user, conversation.id, key, "另一问题", agent)
    assert agent.calls == 1


def test_model_failure_is_durable(seeded_user):
    user = UserContext(seeded_user.id)
    conversation = service.create_conversation(user.user_id, None)

    class Orchestrator:
        def chat(self, **kwargs):
            raise LlmUpstreamError("synthetic upstream failure")

    key = str(uuid4())
    turn, message = service.send_message(user, conversation.id, key, "问题", Orchestrator())
    assert message.state == "failed"
    assert message.meta_json["error_code"] == "LLM_UPSTREAM_ERROR"
    with SessionLocal() as db:
        assert db.get(AgentMessage, turn.user_message_id).content == "问题"
        assert db.get(AgentMessage, turn.assistant_message_id).state == "failed"


def _model_reply(content="", calls=None):
    return LlmResponse(content, calls or [], "stop", {}, "test-model")


def _tool_request(name="activities_query", arguments="{}"):
    return _model_reply(calls=[LlmToolCall("synthetic-call", name, arguments, {
        "id": "synthetic-call", "type": "function", "function": {"name": name, "arguments": arguments},
    })])


def _text_reply(text):
    return _model_reply(json.dumps({"segments": [{"type": "text", "text": text}], "figures": []}))


@pytest.fixture
def fake_model_config(monkeypatch):
    monkeypatch.setattr("app.agent.orchestrator.load_llm_config", lambda *_: LlmConfig("unused", "test-model"))


def test_tool_commit_survives_model_failure_and_stores_only_summary(seeded_user, fake_model_config):
    user = UserContext(seeded_user.id)
    conversation = service.create_conversation(user.user_id, None)
    observed = []

    def handler(**_):
        with SessionLocal() as db:
            row = db.scalar(select(AgentToolCall))
            observed.append((row.execution_state, row.started_at is not None))
        return {"items": [{"title": "synthetic-private-marker"}]}

    class Gateway:
        def chat(self, *, messages, **_):
            if messages[-1]["role"] == "user":
                return _tool_request()
            with SessionLocal() as db:
                assert db.scalar(select(AgentToolCall)).execution_state == "ok"
            raise LlmUpstreamError("synthetic-upstream-secret")

    registry = ToolRegistry()
    try:
        registry.register(ToolSpec("activities_query", "test", {"type": "object"}, handler))
        agent = AgentOrchestrator(registry=registry, gateway=Gateway())
        turn, reply = service.send_message(user, conversation.id, str(uuid4()), "问题", agent)
        assert observed == [("running", True)]
        assert reply.state == "failed"
        assert reply.meta_json == {"error_code": "LLM_UPSTREAM_ERROR"}
        with SessionLocal() as db:
            row = db.scalar(select(AgentToolCall))
            assert row.message_id == turn.assistant_message_id
            assert row.execution_state == "ok"
            assert row.result_summary == {"items_shown": 1, "truncated": False}
            assert set(row.args_json) == {"logical_key"}
            assert len(row.args_json["logical_key"]) == 64 and row.result_refs is None
    finally:
        registry.close()


def test_timeout_records_unknown_and_late_worker_does_not_overwrite(seeded_user, fake_model_config):
    user = UserContext(seeded_user.id)
    conversation = service.create_conversation(user.user_id, None)
    entered = Event()
    release = Event()
    finished = Event()

    def handler(**_):
        entered.set()
        release.wait(5)
        finished.set()
        return {"items": []}

    class Gateway:
        def chat(self, *, messages, **_):
            return _tool_request() if messages[-1]["role"] == "user" else _text_reply("工具结果暂不可用")

    registry = ToolRegistry()
    try:
        registry.register(ToolSpec("activities_query", "test", {"type": "object"}, handler, timeout_s=0.5))
        agent = AgentOrchestrator(registry=registry, gateway=Gateway())
        turn, reply = service.send_message(user, conversation.id, str(uuid4()), "问题", agent)
        assert reply.state == "completed"
        assert entered.is_set() and not finished.is_set()
        with SessionLocal() as db:
            audit = db.scalar(select(AgentToolCall))
            assert (audit.status, audit.execution_state, audit.error_code) == ("timeout", "unknown", "TOOL_TIMEOUT")
        release.set()
        assert finished.wait(5)
        registry.close()
        with SessionLocal() as db:
            assert db.get(AgentToolCall, audit.id).execution_state == "unknown"
            assert db.get(AgentMessage, turn.assistant_message_id).content == "工具结果暂不可用"
    finally:
        release.set()
        registry.close()


def test_history_pages_are_ordered_and_reads_do_not_execute(client, seeded_user, monkeypatch):
    from app.agent.orchestrator import get_agent_orchestrator

    class Orchestrator:
        calls = 0

        def chat(self, **kwargs):
            self.calls += 1
            return AgentChatResult(answer="已保存")

    agent = Orchestrator()
    monkeypatch.setitem(client.app.dependency_overrides, get_agent_orchestrator, lambda: agent)
    root = "/api/v1/agent"
    created = client.post(f"{root}/conversations", json={"title": "本轮"})
    assert created.status_code == 201
    conversation_id = created.json()["id"]
    assert client.get(f"{root}/conversations").json()["items"][0]["id"] == conversation_id
    path = f"{root}/conversations/{conversation_id}/messages"
    keys = [str(uuid4()) for _ in range(3)]
    for key in keys:
        assert client.post(path, json={"content": "问题", "request_key": key}).status_code == 200
    latest = client.get(path, params={"limit": 2}).json()
    middle = client.get(path, params={"limit": 2, "before_id": latest["next_before_id"]}).json()
    first = client.get(path, params={"limit": 2, "before_id": middle["next_before_id"]}).json()
    assert first["next_before_id"] is None
    messages = first["items"] + middle["items"] + latest["items"]
    assert [item["request_key"] for item in messages] == [key for key in keys for _ in range(2)]
    assert [item["role"] for item in messages] == ["user", "assistant"] * 3
    assert [item["id"] for item in messages] == sorted(item["id"] for item in messages)
    replay = client.post(path, json={"content": " 问题 ", "request_key": keys[0]})
    assert replay.json()["assistant"]["id"] == messages[1]["id"]
    assert client.get(path, params={"request_key": keys[0]}).json()["items"] == first["items"]
    assert client.get(path, params={"limit": 51}).status_code == 422
    assert agent.calls == 3


def test_model_history_keeps_recent_complete_pairs_within_character_budget(seeded_user, monkeypatch):
    user = UserContext(seeded_user.id)
    first = service.create_conversation(user.user_id, None)
    other = service.create_conversation(user.user_id, None)

    class Orchestrator:
        def chat(self, *, message, history, **kwargs):
            self.history = history
            if message == "failed":
                raise LlmUpstreamError("synthetic")
            return AgentChatResult(answer="回复 " + message)

    agent = Orchestrator()
    send = lambda session, question: service.send_message(user, session.id, str(uuid4()), question, agent)
    send(other, "另一个会话")
    for i in range(8):
        send(first, str(i))
    send(first, "failed")
    send(first, "追问")
    assert [row["content"] for row in agent.history if row["role"] == "user"] == list("234567")
    assert [row["role"] for row in agent.history] == ["user", "assistant"] * 6
    monkeypatch.setattr(service, "HISTORY_CHARS", len("追问回复 追问"))
    send(first, "再次追问")
    assert agent.history == [
        {"role": "user", "content": "追问"}, {"role": "assistant", "content": "回复 追问"},
    ]


def test_old_tool_value_is_not_current_evidence(seeded_user, fake_model_config):
    user = UserContext(seeded_user.id)
    conversation = service.create_conversation(user.user_id, None)
    figure = {
        "id": "distance", "label": "本次活动距离", "value": 1000, "unit": "m",
        "source_tool": "activities_query", "source_path": "data.items[0].distance_m",
        "source_unit": "m", "source_metric": "activity_distance",
    }
    structured = json.dumps({"segments": [{"type": "figure", "figure_id": "distance"}], "figures": [figure]})
    previous = []

    class Gateway:
        def chat(self, *, messages, **_):
            current = messages[-1]
            if current["content"] == "上轮问题":
                return _tool_request()
            if current["content"] == "本轮追问":
                previous.extend(messages[1:-1])
            return _model_reply(structured)

    registry = ToolRegistry()
    try:
        registry.register(ToolSpec("activities_query", "test", {"type": "object"}, lambda **_: {
            "items": [{"distance_m": 1000}],
        }))
        agent = AgentOrchestrator(registry=registry, gateway=Gateway())
        _, first = service.send_message(user, conversation.id, str(uuid4()), "上轮问题", agent)
        _, second = service.send_message(user, conversation.id, str(uuid4()), "本轮追问", agent)
        assert first.meta_json["verification_status"] == "verified"
        assert [row["role"] for row in previous] == ["user", "assistant"]
        assert "1000" in previous[1]["content"]
        assert second.meta_json["verification_status"] == "failed"
        assert "1000" not in second.content
    finally:
        registry.close()


def test_owner_checks_hide_foreign_conversation_message_audit_and_replay(client, seeded_user, second_user, monkeypatch):
    from app.agent.orchestrator import get_agent_orchestrator

    class Orchestrator:
        calls = 0

        def chat(self, *, hooks, **kwargs):
            self.calls += 1
            hooks.prepare_tool("synthetic-secret-in-tool-name")
            raise LlmUpstreamError("synthetic-secret-in-error")

    agent = Orchestrator()
    monkeypatch.setitem(client.app.dependency_overrides, get_agent_orchestrator, lambda: agent)
    root = "/api/v1/agent"
    assert client.get(f"{root}/conversations", headers={"X-User-Id": str(second_user.id)}).status_code == 401
    acting = UserContext(seeded_user.id)
    monkeypatch.setitem(client.app.dependency_overrides, get_user_context, lambda: acting)
    session_a = client.post(f"{root}/conversations").json()["id"]
    other_a = client.post(f"{root}/conversations").json()["id"]
    request = {"content": "私人问题", "request_key": str(uuid4())}
    path_a = f"{root}/conversations/{session_a}/messages"
    original = client.post(path_a, json=request).json()
    assert original["assistant"]["state"] == "failed"
    audit_path = f"{root}/messages/{original['assistant']['id']}/tool-calls"
    audit = client.get(audit_path, params={"conversation_id": session_a}).json()["items"][0]
    assert (audit["tool_name"], audit["state"], audit["started_at"]) == ("unknown", "unknown", None)
    assert "synthetic-secret" not in json.dumps([audit, original])
    assert client.get(audit_path, params={"conversation_id": other_a}).status_code == 404
    assert client.get(f"{root}/messages/{original['user_message_id']}/tool-calls").status_code == 404

    acting = UserContext(second_user.id)
    assert client.get(f"{root}/conversations").json()["items"] == []
    missing_path = f"{root}/conversations/999999/messages"
    foreign_history = client.get(path_a, params={"request_key": request["request_key"]})
    assert foreign_history.status_code == 404
    assert foreign_history.json()["message"] == client.get(missing_path).json()["message"]
    foreign_audit = client.get(audit_path, params={"conversation_id": session_a})
    assert foreign_audit.status_code == 404
    assert foreign_audit.json()["message"] == client.get(f"{root}/messages/999999/tool-calls").json()["message"]
    assert client.post(path_a, json=request).status_code == 404
    assert agent.calls == 1
    session_b = client.post(f"{root}/conversations").json()["id"]
    result_b = client.post(f"{root}/conversations/{session_b}/messages", json=request).json()
    assert result_b["assistant"]["id"] != original["assistant"]["id"]
    assert agent.calls == 2


def test_concurrent_same_key_replays_pending_and_different_key_conflicts(client, seeded_user, monkeypatch):
    from app.agent.orchestrator import get_agent_orchestrator

    conversation = service.create_conversation(seeded_user.id, None)
    pending = Event()
    release = Event()

    class Orchestrator:
        calls = 0

        def chat(self, **kwargs):
            self.calls += 1
            pending.set()
            assert release.wait(10)
            return AgentChatResult(answer="完成")

    agent = Orchestrator()
    monkeypatch.setitem(client.app.dependency_overrides, get_agent_orchestrator, lambda: agent)
    path = f"/api/v1/agent/conversations/{conversation.id}/messages"
    payload = {"content": "同时提交", "request_key": str(uuid4())}
    with ThreadPoolExecutor(max_workers=2) as executor:
        initial = executor.submit(client.post, path, json=payload)
        try:
            assert pending.wait(5)
            replay = client.post(path, json=payload)
            assert replay.status_code == 202
            assert replay.json()["assistant"]["state"] == "running"
            conflict = client.post(path, json={**payload, "content": "不同内容"})
            assert (conflict.status_code, conflict.json()["code"]) == (409, "AGENT_REQUEST_CONFLICT")
            busy = client.post(path, json={**payload, "request_key": str(uuid4())})
            assert (busy.status_code, busy.json()["code"]) == (409, "AGENT_CONVERSATION_BUSY")
        finally:
            release.set()
        completed = initial.result(timeout=10)
    assert completed.status_code == 200
    assert completed.json()["assistant"]["id"] == replay.json()["assistant"]["id"]
    assert len(client.get(path).json()["items"]) == 2
    assert agent.calls == 1


def test_expired_turn_recovers_audit_and_stale_write_cannot_replace_new_answer(seeded_user, monkeypatch):
    user = UserContext(seeded_user.id)
    conversation = service.create_conversation(user.user_id, None)
    clock = service.utc_now()
    monkeypatch.setattr(service, "utc_now", lambda: clock)
    turn, existing = service._admit(user.user_id, conversation.id, str(uuid4()), "旧问题")
    assert existing is None
    service._start(turn)
    hooks = service.AuditHooks(turn)
    audit_id = hooks.prepare_tool("activities_query").id
    assert hooks.enter_tool(audit_id)
    clock += service.LEASE + timedelta(seconds=1)

    class Orchestrator:
        def chat(self, **kwargs):
            return AgentChatResult(answer="新回答")

    key = str(uuid4())
    _, newer = service.send_message(user, conversation.id, key, "新问题", Orchestrator())
    with pytest.raises(ConflictError):
        service._finish(turn, AgentChatResult(answer="迟到旧回答"))
    assert not hooks.enter_tool(audit_id)
    _, old = service.send_message(user, conversation.id, turn.request_key, "旧问题", object())
    assert old.state == "unknown"
    with SessionLocal() as db:
        assert db.get(AgentToolCall, audit_id).execution_state == "unknown"
        assert db.get(AgentMessage, newer.id).content == "新回答"


def test_additive_migration_preserves_legacy_rows_on_sqlite(tmp_path):
    if engine.dialect.name != "sqlite":
        pytest.skip("SQLite 迁移专项")
    import os
    import sqlite3

    path = tmp_path / "legacy.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{path.as_posix()}"}

    def migrate(revision):
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", revision], env=env, check=True)

    migrate("0003_phase1_core_schema")
    names = ("agent_conversations", "agent_messages", "agent_tool_calls")
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO users (id, username) VALUES (42, 'legacy')")
        db.execute("INSERT INTO agent_conversations (id, user_id) VALUES (43, 42)")
        db.execute("INSERT INTO agent_messages (id, conversation_id, role, content) VALUES (44, 43, 'assistant', 'legacy')")
        db.execute("INSERT INTO agent_tool_calls (id, message_id, tool_name, status) VALUES (45, 44, 'stats_compute', 'ok')")
        prior = dict(db.execute("SELECT name, rootpage FROM sqlite_master WHERE type='table'"))
        assert all(name in prior for name in names)
    migrate("0004_agent_conversations")
    with sqlite3.connect(path) as db:
        latest = dict(db.execute("SELECT name, rootpage FROM sqlite_master WHERE type='table'"))
        assert latest == prior
        assert db.execute("SELECT content, state, request_key FROM agent_messages WHERE id=44").fetchone() == (
            "legacy", None, None,
        )
        assert db.execute("SELECT message_id, status, execution_state FROM agent_tool_calls WHERE id=45").fetchone() == (
            44, "ok", None,
        )
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_concurrent_logical_tool_reservation_has_one_winner(seeded_user):
    user = UserContext(seeded_user.id)
    conversation = service.create_conversation(user.user_id, None)
    turn, _ = service._admit(user.user_id, conversation.id, str(uuid4()), "并发工具")
    service._start(turn)
    hooks = service.AuditHooks(turn)
    barrier = Barrier(2)
    fingerprint = "a" * 64

    def reserve():
        barrier.wait(timeout=5)
        attempt = hooks.prepare_tool("activities_query", fingerprint)
        return attempt, attempt.existing_state is None and hooks.enter_tool(attempt.id)

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(reserve) for _ in range(2)]
        results = [future.result(timeout=10) for future in futures]
    assert len({pair[0].id for pair in results}) == 1
    assert sum(pair[1] for pair in results) == 1
    assert {pair[0].existing_state for pair in results} in ({None, "pending"}, {None, "running"})
    with SessionLocal() as db:
        rows = list(db.scalars(select(AgentToolCall).where(AgentToolCall.message_id == turn.assistant_message_id)))
        assert len(rows) == 1 and rows[0].execution_state == "running"


def test_repeated_tool_after_timeout_reuses_audit_without_reexecuting(seeded_user, fake_model_config):
    user = UserContext(seeded_user.id)
    conversation = service.create_conversation(user.user_id, None)
    release = Event()
    returned = Event()
    entered = []
    last_payload = []

    def handler(**_):
        entered.append(True)
        if len(entered) == 1:
            release.wait(10)
            returned.set()
        return {"items": []}

    class Gateway:
        def chat(self, *, messages, **_):
            current = messages[-1]
            if current["role"] == "user":
                return _tool_request(arguments='{"page":1}')
            payload = json.loads(current["content"])
            if payload.get("error_code") == "TOOL_TIMEOUT":
                return _tool_request(arguments='{"page":1.0,"page_size":20}')
            last_payload.append(payload)
            return _text_reply("工具状态已记录")

    registry = ToolRegistry()
    registry.register(ToolSpec("activities_query", "test", {
        "type": "object",
        "properties": {"page": {"type": "integer", "default": 1}, "page_size": {"type": "integer", "default": 20}},
        "additionalProperties": False,
    }, handler, timeout_s=0.7))
    agent = AgentOrchestrator(registry=registry, gateway=Gateway())
    try:
        turn, reply = service.send_message(user, conversation.id, str(uuid4()), "超时工具", agent)
        assert reply.state == "completed" and entered == [True] and not returned.is_set()
        assert last_payload[0]["error_code"] == "DUPLICATE_TOOL_CALL"
        assert last_payload[0]["original_state"] == "unknown"
        release.set()
        assert returned.wait(5)
        second, _ = service.send_message(user, conversation.id, str(uuid4()), "新轮次", agent)
        assert entered == [True, True]
        with SessionLocal() as db:
            rows = list(db.scalars(select(AgentToolCall).order_by(AgentToolCall.id)))
            assert [(a.message_id, a.execution_state) for a in rows] == [
                (turn.assistant_message_id, "unknown"), (second.assistant_message_id, "ok"),
            ]
            assert rows[0].args_json == rows[1].args_json
    finally:
        release.set()
        registry.close()


@pytest.mark.parametrize("roles", [("user",), ("assistant",), ("assistant", "user")])
def test_incomplete_or_out_of_order_turn_replays_as_conflict_without_new_rows(client, seeded_user, roles):
    conversation = service.create_conversation(seeded_user.id, None)
    key = str(uuid4())
    with SessionLocal.begin() as db:
        for role in roles:
            db.add(AgentMessage(
                conversation_id=conversation.id, role=role, request_key=key,
                state="completed" if role == "user" else "pending", content="原始问题" if role == "user" else None,
            ))
            db.flush()
        if role == "assistant":
            assistant = db.scalar(select(AgentMessage).where(
                AgentMessage.conversation_id == conversation.id, AgentMessage.role == "assistant",
            ))
            db.add(AgentToolCall(message_id=assistant.id, tool_name="activities_query", status="ok", execution_state="ok"))

    path = f"/api/v1/agent/conversations/{conversation.id}/messages"
    first = client.post(path, json={"content": "原始问题", "request_key": key})
    assert first.status_code == 409 and first.json()["code"] == "AGENT_TURN_INCOMPLETE"
    assert len(client.get(path, params={"request_key": key}).json()["items"]) == len(roles)
    if "user" in roles:
        result = client.post(path, json={"content": "不同问题", "request_key": key})
        assert result.status_code == 409 and result.json()["code"] == "AGENT_REQUEST_CONFLICT"


def test_claimed_empty_answer_downgrades_to_unknown_without_reexecution(client, seeded_user):
    conversation = service.create_conversation(seeded_user.id, None)
    key = str(uuid4())
    turn, _ = service._admit(seeded_user.id, conversation.id, key, "原始问题")
    service._start(turn)
    service._finish(turn, AgentChatResult(answer=" "))
    path = f"/api/v1/agent/conversations/{conversation.id}/messages"
    result = client.post(path, json={"content": "原始问题", "request_key": key})
    assert result.status_code == 200 and result.json()["assistant"]["state"] == "unknown"
    assert result.json()["assistant"]["error_code"] == "AGENT_OUTCOME_UNKNOWN"
    with SessionLocal() as db:
        assert db.get(AgentMessage, turn.assistant_message_id).state == "unknown"


@pytest.mark.parametrize("endpoint", ["history", "audits", "list"])
def test_owner_reads_persist_expired_turn_and_audit_without_post(client, seeded_user, second_user, monkeypatch, endpoint):
    conversation = service.create_conversation(seeded_user.id, None)
    turn, _ = service._admit(seeded_user.id, conversation.id, str(uuid4()), "异常退出")
    service._start(turn)
    hooks = service.AuditHooks(turn)
    audit = hooks.prepare_tool("activities_query", "a" * 64)
    assert hooks.enter_tool(audit.id)
    url = {
        "history": f"/api/v1/agent/conversations/{conversation.id}/messages",
        "audits": f"/api/v1/agent/messages/{turn.assistant_message_id}/tool-calls",
        "list": "/api/v1/agent/conversations",
    }[endpoint]
    live = client.get(url)
    assert live.status_code == 200
    with SessionLocal() as db:
        row = db.get(AgentConversation, conversation.id)
        initial_update = row.updated_at
        assert db.get(AgentToolCall, audit.id).execution_state == "running"
        expired = row.lease_until + timedelta(seconds=1)
    monkeypatch.setattr(service, "utc_now", lambda: expired)
    actor = UserContext(second_user.id)
    monkeypatch.setitem(client.app.dependency_overrides, get_user_context, lambda: actor)
    denied = client.get(url)
    assert denied.status_code == (200 if endpoint == "list" else 404)
    with SessionLocal() as db:
        assert db.get(AgentToolCall, audit.id).execution_state == "running"

    actor = UserContext(seeded_user.id)
    assert client.get(url).status_code == 200
    assert client.get(url).status_code == 200
    with SessionLocal() as db:
        row = db.get(AgentConversation, conversation.id)
        assert row.active_request_key is None and row.lease_until is None and row.updated_at == initial_update
        assert db.get(AgentMessage, turn.assistant_message_id).state == "unknown"
        tool = db.get(AgentToolCall, audit.id)
        assert (tool.execution_state, tool.error_code) == ("unknown", "TOOL_OUTCOME_UNKNOWN")
    assert not hooks.enter_tool(audit.id)


def test_waiting_live_turn_renews_past_original_lease(client, seeded_user, monkeypatch):
    from app.agent.orchestrator import get_agent_orchestrator

    conversation = service.create_conversation(seeded_user.id, None)
    initial_time = service.utc_now()
    now = initial_time
    monkeypatch.setattr(service, "utc_now", lambda: now)
    monkeypatch.setattr(service, "LEASE_RENEWAL_SECONDS", 0.03)
    started, release = Event(), Event()

    class Orchestrator:
        def chat(self, **kwargs):
            started.set()
            assert release.wait(10)
            return AgentChatResult(answer="已完成查询")

    monkeypatch.setitem(client.app.dependency_overrides, get_agent_orchestrator, Orchestrator)
    url = f"/api/v1/agent/conversations/{conversation.id}/messages"
    request_key = str(uuid4())
    original_expiry = initial_time + service.LEASE
    with ThreadPoolExecutor(1) as pool:
        post = pool.submit(client.post, url, json={"content": "仍在处理", "request_key": request_key})
        try:
            assert started.wait(5)
            now = original_expiry - timedelta(seconds=1)
            deadline = monotonic() + 5
            while True:
                with SessionLocal() as db:
                    renewed_expiry = db.get(AgentConversation, conversation.id).lease_until
                if renewed_expiry > original_expiry:
                    break
                assert monotonic() < deadline, "lease was not renewed while the model was blocked"
                sleep(0.03)
            now = original_expiry + timedelta(seconds=1)
            history = client.get(url, params={"request_key": request_key})
            assert history.status_code == 200
            assert history.json()["items"][-1]["state"] == "running"
        finally:
            release.set()
        response = post.result(timeout=10)
    assert response.status_code == 200
    assert response.json()["assistant"]["state"] == "completed"
    with SessionLocal() as db:
        row = db.get(AgentConversation, conversation.id)
        assert row.active_request_key is None and row.lease_until is None
