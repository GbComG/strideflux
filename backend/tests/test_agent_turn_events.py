import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

from app.agent.llm import LlmResponse
from app.agent.orchestrator import AgentOrchestrator, get_agent_orchestrator
from app.core.context import UserContext, get_user_context


def _events(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    result = []
    for frame in response.text.strip().split("\n\n"):
        event, data = frame.splitlines()
        result.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return result


def test_reconnect_reads_durable_turn_without_admitting_another_request(
    client, seeded_user, second_user, monkeypatch,
):
    entered = Event()
    resume = Event()
    calls = []
    monkeypatch.setenv("RUNNERDATA_LLM_API_KEY", "synthetic-only")

    class Stub:
        def chat(self, **_):
            calls.append(1)
            entered.set()
            assert resume.wait(10)
            return LlmResponse(content="已完成", tool_calls=[], finish_reason="stop", usage={}, model="synthetic")

    monkeypatch.setitem(client.app.dependency_overrides, get_agent_orchestrator, lambda: AgentOrchestrator(gateway=Stub()))
    conversation_id = client.post("/api/v1/agent/conversations", json={}).json()["id"]
    base = f"/api/v1/agent/conversations/{conversation_id}"
    request_key = str(uuid4())
    path = f"{base}/turn-events?request_key={request_key}"
    assert client.get(path).status_code == 404
    monkeypatch.setattr("app.api.v1.agent._EVENT_WINDOW_SECONDS", 0)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, f"{base}/messages", json={"request_key": request_key, "content": "总结训练"})
        try:
            assert entered.wait(5)
            snapshot, reconnect = _events(client.get(path))
            assert snapshot[0] == "snapshot" and snapshot[1]["assistant"]["state"] == "running"
            assert reconnect == ("reconnect", {"request_key": request_key})
        finally:
            resume.set()
        persisted = pending.result(timeout=10).json()["assistant"]
        assert persisted["state"] == "completed"
    terminal, done = _events(client.get(path))
    assert terminal[1]["assistant"] == persisted
    assert done == ("done", {"state": "completed"})
    monkeypatch.setitem(client.app.dependency_overrides, get_user_context, lambda: UserContext(second_user.id))
    assert client.get(path).status_code == 404
    assert len(calls) == 1
