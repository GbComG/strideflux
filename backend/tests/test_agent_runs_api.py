"""`/agent/runs` 门面端点测试：真实 HTTP 路由 + 假运行时（不启动子进程、不产生费用）。"""

from __future__ import annotations

import pytest

from app.services import agent_facade as facade_module


class FakeRuntime:
    def __init__(self) -> None:
        self.on_event = None
        self.on_approval = None
        self.running = True
        self.prompts: list[dict] = []

    def new_session_id(self) -> str:
        return "sess-api"

    def prompt(self, text: str, *, session_id: str, time_zone: str | None = None) -> dict:
        self.prompts.append({"text": text, "session_id": session_id})
        return {"messageId": "m1"}

    def stop(self) -> int:
        self.running = False
        return 0


@pytest.fixture()
def fake_runtime(monkeypatch):
    runtime = FakeRuntime()
    facade = facade_module.AgentFacade()
    facade.attach_runtime(runtime)  # type: ignore[arg-type]
    monkeypatch.setattr(facade_module, "_facade", facade)
    import app.services.agent_runtime as runtime_module

    monkeypatch.setattr(runtime_module, "ensure_runtime", lambda **_: runtime)
    yield runtime
    facade_module._facade = None


def test_start_run_returns_accepted_run(client, seeded_user, fake_runtime):
    response = client.post("/api/v1/agent/runs", json={"prompt": "总结这周训练"})
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["session_id"] == "sess-api"
    assert body["status"] in {"running", "completed"}
    assert fake_runtime.prompts[0]["text"] == "总结这周训练"

    run_id = body["run_id"]
    fetched = client.get(f"/api/v1/agent/runs/{run_id}")
    assert fetched.status_code == 200
    assert fetched.json()["run_id"] == run_id


def test_run_events_reach_terminal_state(client, seeded_user, fake_runtime):
    started = client.post("/api/v1/agent/runs", json={"prompt": "点评周日长距离"}).json()
    run = facade_module._facade.get(started["run_id"])
    assert run is not None
    fake_runtime.on_event(type("E", (), {"method": "session.event", "params": {"event": {
        "type": "tool/call", "data": {"name": "mcp__strideflux__activity_detail", "callId": "c1"}}}})())
    fake_runtime.on_event(type("E", (), {"method": "session.event", "params": {"event": {
        "type": "assistant/message",
        "data": {"message": {"content": [{"type": "text", "text": "配速 4:28/km。"}]}}}}})())
    fake_runtime.on_event(type("E", (), {"method": "session.event", "params": {"event": {
        "type": "turn/end", "data": {"reason": {"kind": "completed"}}}}})())

    body = client.get(f"/api/v1/agent/runs/{started['run_id']}").json()
    assert body["status"] == "completed"
    assert body["final_text"] == "配速 4:28/km。"
    types = [event["type"] for event in body["events"]]
    assert "tool_call_started" in types and "run_completed" in types


def test_unknown_run_is_404(client, seeded_user, fake_runtime):
    response = client.get("/api/v1/agent/runs/does-not-exist")
    assert response.status_code == 404


def test_empty_prompt_rejected(client, seeded_user, fake_runtime):
    response = client.post("/api/v1/agent/runs", json={"prompt": "   "})
    assert response.status_code == 422


def test_list_runs_endpoint_returns_history(client, seeded_user, fake_runtime, tmp_path):
    from app.services.agent_run_store import AgentRunStore

    store = AgentRunStore(tmp_path / "runs")
    store.save({"run_id": "hist-1", "session_id": "s", "status": "completed",
                "finish_reason": "completed", "final_text": "历史回答", "error": None,
                "events": [{"type": "run_started"}]})
    facade_module._facade.attach_store(store)

    response = client.get("/api/v1/agent/runs?limit=5")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert items and items[0]["run_id"] == "hist-1"
    assert items[0]["final_text"] == "历史回答"


def test_get_run_reads_persisted_snapshot_after_restart(client, seeded_user, fake_runtime, tmp_path):
    from app.services.agent_run_store import AgentRunStore

    store = AgentRunStore(tmp_path / "runs")
    store.save({"run_id": "hist-2", "session_id": "s", "status": "running",
                "finish_reason": None, "final_text": "", "error": None,
                "events": [{"type": "run_started"}]})
    facade_module._facade.attach_store(store)

    response = client.get("/api/v1/agent/runs/hist-2")
    assert response.status_code == 200
    assert response.json()["status"] == "interrupted"
