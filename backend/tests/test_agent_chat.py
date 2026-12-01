"""Agent 单轮问答编排：工具选择、上限、失败透传、无写入、无配置阻断。"""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from app.agent.llm import LlmResponse, LlmToolCall
from app.agent.orchestrator import AgentOrchestrator, MAX_MODEL_ROUNDS, MAX_TOOL_CALLS
from app.core.context import UserContext

CUSTOM_RANGE = {
    "range": "custom",
    "start": "2026-11-01T00:00:00Z",
    "end": "2026-11-04T00:00:00Z",
}


class FakeGateway:
    """按序回放固定模型响应；不发起任何网络请求。"""

    def __init__(self, responses: list[LlmResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def chat(self, *, config, messages, tools=None, attempt=None) -> LlmResponse:
        self.calls.append({"messages": [dict(m) for m in messages], "tools": tools})
        if not self._responses:
            raise AssertionError("FakeGateway 响应队列已空")
        return self._responses.pop(0)


def _tool_call(name: str, arguments: dict, call_id: str = "call_1") -> LlmToolCall:
    raw = {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
    return LlmToolCall(id=call_id, name=name, arguments=json.dumps(arguments), raw=raw)


def _response(content: str = "", tool_calls: list[LlmToolCall] | None = None) -> LlmResponse:
    return LlmResponse(
        content=content,
        tool_calls=tool_calls or [],
        finish_reason="tool_calls" if tool_calls else "stop",
        usage={},
        model="fake-model",
    )


def _figure(
    figure_id: str,
    *,
    label: str,
    value: float,
    unit: str,
    source_tool: str,
    source_path: str,
    source_unit: str,
    source_metric: str | None = None,
) -> dict:
    figure = {
        "id": figure_id,
        "label": label,
        "value": value,
        "unit": unit,
        "source_tool": source_tool,
        "source_path": source_path,
        "source_unit": source_unit,
    }
    if source_metric is not None:
        figure["source_metric"] = source_metric
    return figure


def _structured(segments: list[dict], figures: list[dict] | None = None) -> LlmResponse:
    return _response(
        json.dumps(
            {"segments": segments, "figures": figures or []},
            ensure_ascii=False,
        )
    )


def _text_answer(text: str) -> LlmResponse:
    return _structured([{"type": "text", "text": text}])


@pytest.fixture()
def llm_env(monkeypatch):
    monkeypatch.setenv("RUNNERDATA_LLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("RUNNERDATA_LLM_API_KEY", "test-key-not-real")
    monkeypatch.setenv("RUNNERDATA_LLM_MODEL", "fake-model")
    for name in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def _seed_runs(db):
    from app.models.activity import Activity

    rows = [
        Activity(
            user_id=1,
            activity_type="running",
            started_at=datetime(2026, 11, 1, 7, 0, 0),
            duration_s=1800,
            distance_m=5000,
            avg_hr=150,
            title="run-a",
            is_simulated=0,
            is_manual_edited=0,
        ),
        Activity(
            user_id=1,
            activity_type="running",
            started_at=datetime(2026, 11, 3, 7, 0, 0),
            duration_s=1700,
            distance_m=5000,
            avg_hr=160,
            title="run-b",
            is_simulated=0,
            is_manual_edited=0,
        ),
    ]
    db.add_all(rows)
    db.commit()
    return rows


def test_chat_executes_whitelisted_tool_and_returns_final_answer(db, seeded_user, llm_env):
    _seed_runs(db)
    gateway = FakeGateway(
        [
            _response(tool_calls=[_tool_call("stats_compute", {"metric": "summary", **CUSTOM_RANGE})]),
            _structured(
                [
                    {"type": "text", "text": "所选区间共 "},
                    {"type": "figure", "figure_id": "f_count"},
                    {"type": "text", "text": "跑步，合计 "},
                    {"type": "figure", "figure_id": "f_distance"},
                    {"type": "text", "text": "。"},
                ],
                [
                    _figure(
                        "f_count",
                        label="跑步次数",
                        value=2,
                        unit="count",
                        source_tool="stats_compute",
                        source_path="data.activity_count",
                        source_unit="count",
                        source_metric="activity_count",
                    ),
                    _figure(
                        "f_distance",
                        label="总距离",
                        value=10.0,
                        unit="km",
                        source_tool="stats_compute",
                        source_path="data.total_distance_m",
                        source_unit="m",
                        source_metric="total_distance",
                    ),
                ],
            ),
        ]
    )
    result = AgentOrchestrator(gateway=gateway).chat(
        user_ctx=UserContext(1), db=db, message="最近几天跑了多少公里？"
    )

    assert result.answer == "所选区间共 2 次跑步，合计 10.00 km。"
    assert result.verification.status == "verified"
    assert result.verification.figures_verified == 2
    assert [item.display for item in result.verification.items] == ["2 次", "10.00 km"]
    assert result.rounds == 2
    assert len(result.tool_calls) == 1
    trace = result.tool_calls[0]
    assert trace.name == "stats_compute"
    assert trace.ok is True and trace.status == "ok"
    # 模型第二次拿到的是真实工具结果，而不是模型自算值。
    tool_message = gateway.calls[1]["messages"][-1]
    payload = json.loads(tool_message["content"])
    assert payload["data"]["activity_count"] == 2
    assert payload["data"]["total_distance_m"] == 10000.0
    assert payload["data"]["avg_pace_s_per_km"] == 350.0
    assert payload["data"]["avg_hr"] == 155


def test_chat_rejects_model_tampered_figure_number(db, seeded_user, llm_env):
    _seed_runs(db)
    gateway = FakeGateway(
        [
            _response(tool_calls=[_tool_call("stats_compute", {"metric": "summary", **CUSTOM_RANGE})]),
            _structured(
                [
                    {"type": "text", "text": "共 "},
                    {"type": "figure", "figure_id": "f_count"},
                    {"type": "text", "text": "跑步。"},
                ],
                [
                    _figure(
                        "f_count",
                        label="跑步次数",
                        value=3,  # 真实结果是 2；故意篡改
                        unit="count",
                        source_tool="stats_compute",
                        source_path="data.activity_count",
                        source_unit="count",
                        source_metric="activity_count",
                    )
                ],
            ),
        ]
    )
    result = AgentOrchestrator(gateway=gateway).chat(
        user_ctx=UserContext(1), db=db, message="最近几天跑了几次？"
    )

    assert result.verification.status == "failed"
    assert result.answer == "回答中的数值均未通过核验，未生成确定结论。"
    assert "3 次" not in result.answer


def test_chat_partially_degrades_only_the_unverifiable_figure(db, seeded_user, llm_env):
    _seed_runs(db)
    gateway = FakeGateway(
        [
            _response(tool_calls=[_tool_call("stats_compute", {"metric": "summary", **CUSTOM_RANGE})]),
            _structured(
                [
                    {"type": "text", "text": "共 "},
                    {"type": "figure", "figure_id": "f_count"},
                    {"type": "text", "text": "跑步，合计 "},
                    {"type": "figure", "figure_id": "f_distance"},
                    {"type": "text", "text": "。"},
                ],
                [
                    _figure(
                        "f_count",
                        label="跑步次数",
                        value=2,
                        unit="count",
                        source_tool="stats_compute",
                        source_path="data.activity_count",
                        source_unit="count",
                        source_metric="activity_count",
                    ),
                    _figure(
                        "f_distance",
                        label="总距离",
                        value=99.0,  # 真实结果是 10.00 km；故意篡改
                        unit="km",
                        source_tool="stats_compute",
                        source_path="data.total_distance_m",
                        source_unit="m",
                        source_metric="total_distance",
                    ),
                ],
            ),
        ]
    )
    result = AgentOrchestrator(gateway=gateway).chat(
        user_ctx=UserContext(1), db=db, message="最近几天跑了多少？"
    )

    assert result.verification.status == "partial"
    assert result.verification.figures_verified == 1
    assert result.verification.figures_unverified == 1
    assert result.answer == "共 2 次跑步，合计 （该数值未通过核验）。"
    assert "99" not in result.answer


def test_unknown_or_forbidden_tool_is_rejected_and_reported(db, seeded_user, llm_env):
    rows = _seed_runs(db)
    gateway = FakeGateway(
        [
            _response(tool_calls=[_tool_call("delete_activity", {"activity_id": rows[0].id})]),
            _text_answer("当前只支持只读查询，无法删除训练记录。"),
        ]
    )
    result = AgentOrchestrator(gateway=gateway).chat(
        user_ctx=UserContext(1), db=db, message="帮我把记录 1 删掉"
    )

    assert result.tool_calls[0].ok is False
    assert result.tool_calls[0].error_code == "NOT_FOUND"
    error_payload = json.loads(gateway.calls[1]["messages"][-1]["content"])
    assert error_payload["ok"] is False
    # 数据没有被删除。
    from app.repository import activities as repo

    assert repo.get_activity(1, db, rows[0].id) is not None


def test_model_cannot_override_user_id_or_schema(db, seeded_user, llm_env):
    _seed_runs(db)
    gateway = FakeGateway(
        [
            _response(
                tool_calls=[
                    _tool_call(
                        "activities_query",
                        {"page_size": 10, "user_id": 2},
                        call_id="call_bad",
                    )
                ]
            ),
            _text_answer("参数被拒绝，没有查询到数据。"),
        ]
    )
    result = AgentOrchestrator(gateway=gateway).chat(
        user_ctx=UserContext(1), db=db, message="查一下最近训练"
    )

    assert result.tool_calls[0].ok is False
    assert result.tool_calls[0].error_code == "VALIDATION_ERROR"
    payload = json.loads(gateway.calls[1]["messages"][-1]["content"])
    assert payload["ok"] is False


def test_tool_calls_are_capped_and_truncation_is_reported(db, seeded_user, llm_env):
    _seed_runs(db)
    requests = [
        _tool_call("activities_query", {"page_size": index + 1}, f"c{index}")
        for index in range(MAX_TOOL_CALLS + 1)
    ]
    gateway = FakeGateway([_response(tool_calls=requests), _text_answer("已按上限执行只读工具。")])
    result = AgentOrchestrator(gateway=gateway).chat(
        user_ctx=UserContext(1), db=db, message="总结最近训练"
    )

    assert len(result.tool_calls) == MAX_TOOL_CALLS
    assert result.truncated_tool_calls == 1
    # 上限用尽后，收口轮必须把 tools 关掉，避免模型继续请求工具。
    assert gateway.calls[1]["tools"] is None


def test_second_decision_cannot_exceed_total_cap(db, seeded_user, llm_env):
    _seed_runs(db)
    gateway = FakeGateway(
        [
            _response(tool_calls=[_tool_call("activities_query", {"page_size": 5}, "c1")]),
            _response(tool_calls=[_tool_call("activity_detail", {"activity_id": 1}, "c2")]),
            _structured(
                [
                    {"type": "text", "text": "第一条记录为 "},
                    {"type": "figure", "figure_id": "f_distance"},
                    {"type": "text", "text": "。"},
                ],
                [
                    _figure(
                        "f_distance",
                        label="本次活动距离",
                        value=5.0,
                        unit="km",
                        source_tool="activity_detail",
                        source_path="data.distance_m",
                        source_unit="m",
                        source_metric="activity_distance",
                    )
                ],
            ),
        ]
    )
    result = AgentOrchestrator(gateway=gateway).chat(
        user_ctx=UserContext(1), db=db, message="第一条训练详情"
    )

    assert result.answer == "第一条记录为 5.00 km。"
    assert result.verification.status == "verified"
    assert [trace.name for trace in result.tool_calls] == ["activities_query", "activity_detail"]
    # 模型在第三轮给出最终回答，就应当在第三轮结束，而不是硬跑满轮数上限。
    assert result.rounds == 3
    # 上限未用尽时每轮都应继续提供工具（模型自己决定收口），tools=None 只属于截断场景。
    assert all(call["tools"] is not None for call in gateway.calls)


def test_dsml_markup_is_not_returned_as_answer(db, seeded_user, llm_env):
    from app.agent.llm import LlmBadResponseError

    gateway = FakeGateway([_response('<｜｜DSML｜｜ invoke name="stats_compute">')])
    with pytest.raises(LlmBadResponseError):
        AgentOrchestrator(gateway=gateway).chat(
            user_ctx=UserContext(1), db=db, message="跑了多少"
        )


def test_oversized_tool_result_stays_valid_json_and_is_truncated():
    from app.agent.orchestrator import MAX_TOOL_RESULT_CHARS, _serialize_result

    payload = {
        "ok": True,
        "data": {
            "total": 200,
            "items": [
                {"id": index, "title": "很长的训练标题" * 8, "distance_m": 5000}
                for index in range(200)
            ],
        },
    }
    text = _serialize_result(payload)
    assert len(text) <= MAX_TOOL_RESULT_CHARS
    parsed = json.loads(text)  # 截断后仍然是合法 JSON，模型可直接解析
    assert parsed["data"]["items_truncated"] is True
    assert parsed["data"]["items_total"] == 200
    assert len(parsed["data"]["items"]) < 200


def test_llm_not_configured_blocks_before_any_tool(db, seeded_user, monkeypatch):
    from app.agent.llm import LlmNotConfiguredError

    for name in (
        "RUNNERDATA_LLM_BASE_URL",
        "RUNNERDATA_LLM_MODEL",
        "RUNNERDATA_LLM_API_KEY",
        "LLM_BASE_URL",
        "LLM_MODEL",
        "LLM_API_KEY",
        "DEEPSEEK_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)

    gateway = FakeGateway([])
    with pytest.raises(LlmNotConfiguredError) as exc:
        AgentOrchestrator(gateway=gateway).chat(
            user_ctx=UserContext(1), db=db, message="跑了多少"
        )
    assert exc.value.code == "LLM_NOT_CONFIGURED"
    assert gateway.calls == []


def test_chat_api_returns_tool_trace_and_no_persistence(client, db, seeded_user, llm_env):
    from app.api.v1.agent import get_agent_orchestrator
    from app.models import AgentConversation, AgentMessage, AgentToolCall

    _seed_runs(db)
    gateway = FakeGateway(
        [
            _response(tool_calls=[_tool_call("stats_compute", {"metric": "summary", **CUSTOM_RANGE})]),
            _structured(
                [
                    {"type": "text", "text": "共 "},
                    {"type": "figure", "figure_id": "f_count"},
                    {"type": "text", "text": "跑步，"},
                    {"type": "figure", "figure_id": "f_distance"},
                    {"type": "text", "text": "。"},
                ],
                [
                    _figure(
                        "f_count",
                        label="跑步次数",
                        value=2,
                        unit="count",
                        source_tool="stats_compute",
                        source_path="data.activity_count",
                        source_unit="count",
                        source_metric="activity_count",
                    ),
                    _figure(
                        "f_distance",
                        label="总距离",
                        value=10.0,
                        unit="km",
                        source_tool="stats_compute",
                        source_path="data.total_distance_m",
                        source_unit="m",
                        source_metric="total_distance",
                    ),
                ],
            ),
        ]
    )
    client.app.dependency_overrides[get_agent_orchestrator] = lambda: AgentOrchestrator(gateway=gateway)
    try:
        response = client.post("/api/v1/agent/chat", json={"message": "最近几天跑了多少公里？"})
    finally:
        client.app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["answer"] == "共 2 次跑步，10.00 km。"
    assert body["tool_calls"][0]["name"] == "stats_compute"
    assert body["tool_calls"][0]["ok"] is True
    assert body["verification"]["status"] == "verified"
    assert body["verification"]["figures_verified"] == 2
    assert body["verification"]["figures_unverified"] == 0
    assert [item["status"] for item in body["verification"]["items"]] == ["verified", "verified"]
    assert body["tool_call_limit"] == MAX_TOOL_CALLS
    assert body["persisted"] is False
    assert db.query(AgentConversation).count() == 0
    assert db.query(AgentMessage).count() == 0
    assert db.query(AgentToolCall).count() == 0


def test_chat_api_rejects_empty_or_overlong_message(client, seeded_user, llm_env):
    for payload in ({"message": ""}, {"message": "x" * 501}, {"message": 123}):
        response = client.post("/api/v1/agent/chat", json=payload)
        assert response.status_code == 422, response.text


def test_chat_api_reports_not_configured(client, seeded_user, monkeypatch):
    from app.api.v1.agent import get_agent_orchestrator

    for name in (
        "RUNNERDATA_LLM_BASE_URL",
        "RUNNERDATA_LLM_MODEL",
        "RUNNERDATA_LLM_API_KEY",
        "LLM_BASE_URL",
        "LLM_MODEL",
        "LLM_API_KEY",
        "DEEPSEEK_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)

    client.app.dependency_overrides[get_agent_orchestrator] = lambda: AgentOrchestrator(
        gateway=FakeGateway([])
    )
    try:
        response = client.post("/api/v1/agent/chat", json={"message": "跑了多少公里？"})
    finally:
        client.app.dependency_overrides.clear()

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "LLM_NOT_CONFIGURED"
