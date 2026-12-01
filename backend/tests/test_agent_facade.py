"""Agent 门面与事件归一化测试（不启动子进程、不调用模型）。"""

from __future__ import annotations

import pytest

from app.services.agent_facade import AgentFacade, AgentRun, normalize_event
from app.services.dsh_runtime import DshRuntimeError


class FakeRuntime:
    """只实现门面用到的最小接口。"""

    def __init__(self) -> None:
        self.on_event = None
        self.on_approval = None
        self.prompts: list[dict] = []
        self.running = True
        self.stopped = 0

    def new_session_id(self) -> str:
        return "sess-fake"

    def prompt(self, text: str, *, session_id: str, time_zone: str | None = None) -> dict:
        self.prompts.append({"text": text, "session_id": session_id, "time_zone": time_zone})
        return {"messageId": "m1"}

    def stop(self) -> int:
        self.stopped += 1
        self.running = False
        return 0


def _events(run: AgentRun) -> list[str]:
    return [event["type"] for event in run.snapshot()["events"]]


def test_normalize_tool_and_turn_events():
    run = AgentRun(run_id="r", session_id="s")
    out = normalize_event("session.event", {"event": {"type": "tool/call", "data": {
        "name": "mcp__strideflux__activities_query", "callId": "c1", "arguments": "{}", "step": 1}}}, run)
    assert out[0]["type"] == "tool_call_started"
    assert out[0]["tool"].endswith("activities_query")

    out = normalize_event("session.event", {"event": {"type": "tool/result", "data": {
        "message": {"toolCallId": "c1", "content": [{"type": "text", "text": "{\"ok\": true}"}]}}}}, run)
    assert out[0]["type"] == "tool_call_completed" and out[0]["ok"] is True

    out = normalize_event("session.event", {"event": {"type": "tool/result", "data": {
        "message": {"toolCallId": "c2", "content": [{"type": "text", "text": "{\"ok\": false}"}]}}}}, run)
    assert out[0]["type"] == "tool_call_failed"

    out = normalize_event("session.event", {"event": {"type": "turn/end", "data": {
        "reason": {"kind": "completed"}}}}, run)
    assert out[0] == {"type": "run_completed", "finish_reason": "completed", "error": None}
    assert run.status == "completed"


def test_facade_pumps_events_and_final_text():
    runtime = FakeRuntime()
    facade = AgentFacade()
    facade.attach_runtime(runtime)  # type: ignore[arg-type]
    run = facade.start_run(prompt="总结这周训练", session_id="s1")

    runtime.on_event(type("E", (), {"method": "session.status", "params": {"status": "running"}})())
    runtime.on_event(type("E", (), {"method": "session.event", "params": {"event": {
        "type": "tool/call", "data": {"name": "mcp__strideflux__training_load", "callId": "c1"}}}})())
    runtime.on_event(type("E", (), {"method": "session.event", "params": {"event": {
        "type": "assistant/message",
        "data": {"message": {"content": [{"type": "text", "text": "本周跑量 43.34 km。"}]}}}}})())
    runtime.on_event(type("E", (), {"method": "session.event", "params": {"event": {
        "type": "turn/end", "data": {"reason": {"kind": "completed"}}}}})())

    assert _events(run) == ["run_started", "tool_call_started", "answer", "run_completed"]
    assert run.snapshot()["final_text"] == "本周跑量 43.34 km。"
    assert run.status == "completed"
    assert runtime.prompts[0]["session_id"] == "s1"
    assert runtime.prompts[0]["time_zone"] == "Asia/Shanghai"


def test_approval_requests_fail_closed_and_are_visible():
    runtime = FakeRuntime()
    facade = AgentFacade()
    facade.attach_runtime(runtime)  # type: ignore[arg-type]
    run = facade.start_run(prompt="x", session_id="s2")
    outcome = runtime.on_approval({"toolName": "bash", "reason": "run a command", "requestId": "r1"})
    assert outcome == "rejected"
    assert "approval_required" in _events(run)


def test_start_run_requires_running_runtime():
    facade = AgentFacade()
    with pytest.raises(DshRuntimeError) as exc:
        facade.start_run(prompt="x")
    assert exc.value.code == "DSH_RUNTIME_NOT_STARTED"


def test_iter_events_terminates_after_completion():
    runtime = FakeRuntime()
    facade = AgentFacade()
    facade.attach_runtime(runtime)  # type: ignore[arg-type]
    run = facade.start_run(prompt="x", session_id="s3")
    runtime.on_event(type("E", (), {"method": "session.event", "params": {"event": {
        "type": "turn/end", "data": {"reason": {"kind": "completed"}}}}})())

    collected = list(facade.iter_events(run.run_id, poll=0.01))
    assert collected[-1]["type"] == "run_completed"
    assert run.snapshot()["status"] == "completed"


def test_training_patch_replaces_coding_agent_persona(tmp_path):
    from pathlib import Path

    import yaml

    from app.services.dsh_profile import build_training_patch, internal_server, write_patch

    backend = Path(r"E:\RunnerDataDev\runs\strideflux_mcp_ux_20261128\backend")
    server = internal_server(backend_dir=backend, data_root=tmp_path, python="C:/py.exe")
    rows = build_training_patch(backend_dir=backend, data_root=tmp_path, provider="deepseek",
                                model="deepseek-flash", servers=[server])
    path = write_patch(tmp_path / "patch.yml", rows)
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    by_id = {row["id"]: row for row in loaded if isinstance(row, dict) and "id" in row}

    persona = by_id["system-prompt"]["config"]
    assert "长风赴遥" in persona["personaPrefix"]
    assert "coding agent" not in persona["personaPrefix"]
    assert "R1 周结构" in persona["personaSuffix"]
    assert "红线" in persona["personaSuffix"]


def test_tool_result_inherits_tool_name_from_call():
    """tool/result 不带工具名：必须从同 callId 的 tool/call 回填，否则时间线只剩 '—'。"""
    from app.services.agent_facade import AgentRun, normalize_event

    run = AgentRun(run_id="r", session_id="s")
    normalize_event("session.event", {"event": {
        "type": "tool/call", "data": {"name": "write", "callId": "call-1", "step": 1}}}, run)
    events = normalize_event("session.event", {"event": {
        "type": "tool/result",
        "data": {"step": 1, "message": {"toolCallId": "call-1", "content": [
            {"type": "text", "text": "<path>E:\ws\a.md</path>"}]}}}}, run)
    assert events and events[0]["type"] == "tool_call_completed"
    assert events[0]["tool"] == "write"
