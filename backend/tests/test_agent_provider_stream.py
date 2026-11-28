import json
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models.agent_budget import AgentUsage
from app.services.agent_budget_policy import BudgetPolicy, to_units
from app.services.agent_cost import PriceSnapshot
from app.services.model_catalog import Capabilities
from app.services.model_profiles import edit
from app.schemas.model_profile import ProfilePatch
from tests.test_model_profiles_api import PATH, _create


class Chunks(httpx.SyncByteStream):
    def __init__(self, payload):
        self.payload = payload

    def __iter__(self):
        for offset in range(0, len(self.payload), 11):
            yield self.payload[offset:offset + 11]


def frame(event):
    return b"data: " + json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\r\n\r\n"


def chunk(delta, finish=None):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}], "model": "stub"}


@pytest.mark.parametrize("broken", [False, True])
@pytest.mark.parametrize("use_profile", [False, True])
def test_streamed_roundtrip_reserves_and_reconnect_never_resubmits(client, seeded_user, monkeypatch, broken, use_profile):
    monkeypatch.setenv("RUNNERDATA_LLM_API_KEY", "synthetic-only")
    profile = None
    if use_profile:
        profile = _create(client, "stream-profile", model="original-stream-model")
        assert client.put(PATH + "/default", json={"profile_id": profile}).status_code == 204
    answer = '{"segments":[{"type":"text","text":"训练总结已准备好"}],"figures":[]}'
    calls = []
    price = BudgetPolicy(
        "fake", "initial", PriceSnapshot(Decimal("1"), Decimal("1"), "CNY"),
        4096, to_units(Decimal("1")), to_units(Decimal("1")), 65536, supports_streaming=True,
    )
    monkeypatch.setattr("app.agent.llm.load_budget_policy", lambda *_: price)
    monkeypatch.setattr("app.agent.orchestrator.capabilities_for", lambda *_: Capabilities(tool_calling=True, streaming=True))
    terminal_usage = frame({"choices": [], "usage": {"prompt_tokens": 40, "completion_tokens": 20}})

    @contextmanager
    def transport(method, endpoint, **kwargs):
        payload = json.loads(kwargs["content"])
        assert method == "POST" and payload["stream"] and payload["stream_options"] == {"include_usage": True}
        with SessionLocal() as db:
            assert db.scalar(select(AgentUsage).where(AgentUsage.status == "reserved")) is not None
        calls.append(payload)
        if use_profile:
            assert payload["model"] == "original-stream-model"
            if len(calls) == 1:
                with SessionLocal.begin() as db:
                    edit(seeded_user.id, db, profile, ProfilePatch(model="edited-in-flight"))

        if len(calls) == 1 and not broken:
            tool = {"id": "call_stub", "function": {"name": "activities_query", "arguments": "{\"page_"}, "index": 0}
            more = {"function": {"arguments": 'size":1}'}, "index": 0}
            frames = frame(chunk({"tool_calls": [tool]})) + frame(chunk({"tool_calls": [more]}))
            frames += frame(chunk({}, "tool_calls")) + terminal_usage + b"data: [DONE]\r\n\r\n"
        else:
            frames = frame(chunk({"content": answer[:40]})) + frame(chunk({"content": answer[40:]}))
            if not broken:
                assert any(msg["role"] == "tool" for msg in payload["messages"])
                frames += frame(chunk({}, "stop")) + terminal_usage + b"data: [DONE]\r\n\r\n"
        yield httpx.Response(200, headers={"content-type": "text/event-stream; charset=utf-8"}, stream=Chunks(frames))

    monkeypatch.setattr("app.agent.llm.httpx.stream", transport)
    ident = client.post("/api/v1/agent/conversations", json={}).json()["id"]
    base = f"/api/v1/agent/conversations/{ident}"
    request = {"request_key": str(uuid4()), "content": "总结训练"}
    initial = client.post(f"{base}/messages", json=request).json()["assistant"]
    assert initial["state"] == ("failed" if broken else "completed"), initial
    if not broken:
        assert initial["content"] == "训练总结已准备好"
    for _ in range(2):
        restored = client.get(f"{base}/turn-events", params={"request_key": request["request_key"]})
        assert restored.status_code == 200 and "event: done" in restored.text
        snapshot = json.loads(restored.text.splitlines()[1].removeprefix("data: "))
        assert snapshot["assistant"] == initial
        assert snapshot["user"]["content"] == request["content"]
        assert [tool["tool_name"] for tool in snapshot["tools"]] == ([] if broken else ["activities_query"])
    assert client.post(f"{base}/messages", json=request).json()["assistant"]["id"] == initial["id"]
    with SessionLocal() as db:
        ledger = list(db.scalars(select(AgentUsage).order_by(AgentUsage.attempt_no)))
    assert len(ledger) == len(calls) == (1 if broken else 2)
    assert all(row.message_id == initial["id"] for row in ledger)
    assert all(row.model_profile_id == profile for row in ledger)
    if broken:
        assert ledger[0].status == "unknown" and ledger[0].reserved_units > 0
    else:
        assert all(row.status == "success" and row.cost_units == 6000 and row.reserved_units == 0 for row in ledger)
