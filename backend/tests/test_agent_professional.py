import json
from datetime import datetime
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.agent.llm import LlmResponse, LlmToolCall
from app.agent.orchestrator import AgentOrchestrator, get_agent_orchestrator
from app.agent.verification import ToolEvidence, verify_final_answer
from app.core.context import UserContext
from app.models.activity import Activity
from app.models.user import UserProfile
from app.tools.registry import get_tool_registry


def _figure(tool, path, metric, label, value, unit="s", display="hms"):
    return dict(id="f", source_tool=tool, source_path="data." + path, source_metric=metric,
                label=label, value=value, unit=display, source_unit=unit)


def _answer(figures):
    if not figures:
        return json.dumps({"segments": [{"type": "text", "text": "没有实测锚点，数据不足。"}], "figures": []})
    for index, figure in enumerate(figures):
        figure["id"] = f"f{index}"
    return json.dumps({"segments": [{"type": "figure", "figure_id": f["id"]} for f in figures], "figures": figures})


def _call(tool, arguments):
    raw = {"id": tool, "type": "function", "function": {"name": tool, "arguments": json.dumps(arguments)}}
    return LlmToolCall(tool, tool, raw["function"]["arguments"], raw)


@pytest.mark.parametrize("scenario", ["pb", "load", "ability", "prediction", "comparison", "composite", "no_anchor"])
def test_actual_professional_tools_use_http_services_and_persist(
    scenario, client, db, seeded_user, second_user, monkeypatch,
):
    db.add(UserProfile(user_id=seeded_user.id, hr_max=190, hr_rest=55))
    db.add_all([
        Activity(user_id=seeded_user.id, activity_type="running",
                 started_at=datetime(2026, 10, 1), distance_m=5000, duration_s=1400, avg_hr=150, is_simulated=0),
        Activity(user_id=seeded_user.id, activity_type="running",
                 started_at=datetime(2026, 11, 12), distance_m=5000, duration_s=1200, avg_hr=150, is_simulated=0),
        Activity(user_id=second_user.id, activity_type="running",
                 started_at=datetime(2026, 11, 10), distance_m=10000, duration_s=1200, avg_hr=150, is_simulated=0),
    ] if scenario != "no_anchor" else [
        Activity(user_id=seeded_user.id, activity_type="running",
                 started_at=datetime(2026, 11, 12), distance_m=8000, duration_s=2200, avg_hr=150, is_simulated=0),
    ])
    db.commit()
    endpoint = "/api/v1/analysis/"
    stamp = "2026-11-22T00:00:00Z"
    load_data = client.get(endpoint + "training-load", params={"range": "30d", "as_of": stamp}).json()
    perf = client.get(endpoint + "performance", params={"range": "30d", "as_of": stamp}).json()
    pb = client.get(endpoint + "personal-best", params={"as_of": stamp}).json()

    def performance(target=None):
        args = {"range": "30d", "as_of": stamp}
        if target:
            args["distance"] = target
        return ("performance", args)

    load = ("training_load", {"range": "30d", "as_of": stamp})
    choices = {
        "pb": [("personal_best", {"distance": "5k", "as_of": stamp})], "load": [load],
        "ability": [performance()], "prediction": [performance("10k")],
        "comparison": [performance()], "composite": [load, performance("10k")],
        "no_anchor": [performance("10k")],
    }[scenario]
    received = {}

    class Gateway:
        def chat(self, *, messages, tools=None, **_):
            if messages[-1]["role"] == "user":
                names = {entry["function"]["name"] for entry in tools}
                assert {"personal_best", "training_load", "performance"} <= names
                return LlmResponse("", [_call(*choice) for choice in choices], "tool_calls", {}, "stub")
            for row in messages:
                if row["role"] == "tool":
                    received[row["name"]] = json.loads(row["content"])["data"]
            figures = []
            for name, data in received.items():
                if name == "personal_best":
                    assert data["items"] == [pb["items"][0]]
                    figures.append(_figure(name, "items[0].best.time_s", "pb_measured_time", "实测个人最佳", 1200))
                elif name == "training_load":
                    assert data["summary"] == load_data["summary"]
                    figures.append(_figure(name, "summary.total_load_au", "training_load", "训练负荷",
                                           data["summary"]["total_load_au"], "au", "au"))
                else:
                    assert data["current_ability"] == perf["current_ability"]
                    if scenario == "no_anchor":
                        assert data["status"] == "no_anchor" and data["targets"][0]["prediction"] is None
                    elif scenario in {"prediction", "composite"}:
                        assert data["targets"] == [perf["targets"][1]]
                        assert data["targets"][0]["actual"] is None
                        figures.append(_figure(name, "targets[0].prediction.time_s", "performance_prediction",
                                               "预测用时", data["targets"][0]["prediction"]["time_s"]))
                    elif scenario == "comparison":
                        assert data["change"] == perf["change"]
                        figures.append(_figure(name, "change.recent_vs_prior_pct", "performance_change", "近期能力变化",
                                               data["change"]["recent_vs_prior_pct"], "pct", "pct"))
                    else:
                        figures.append(_figure(name, "current_ability.equivalent_5k_s", "ability_equivalent",
                                               "五公里等效用时", data["current_ability"]["equivalent_5k_s"]))
            return LlmResponse(_answer(figures), [], "stop", {}, "stub")

    monkeypatch.setenv("RUNNERDATA_LLM_API_KEY", "synthetic-only")
    monkeypatch.setitem(client.app.dependency_overrides, get_agent_orchestrator,
                        lambda: AgentOrchestrator(gateway=Gateway()))
    conversation = client.post("/api/v1/agent/conversations", json={}).json()["id"]
    key = str(uuid4())
    path = f"/api/v1/agent/conversations/{conversation}/messages"
    response = client.post(path, json={"content": scenario, "request_key": key})
    assert response.status_code == 200, response.text
    assistant = response.json()["assistant"]
    assert assistant["state"] == "completed" and len(received) == len(choices), assistant
    assert assistant["verification_status"] == ("not_applicable" if scenario == "no_anchor" else "verified"), assistant
    if scenario in {"prediction", "composite"}:
        assert "预测 " in assistant["content"]
    if scenario in {"load", "composite"}:
        assert "含近似的负荷 " in assistant["content"]
    assert client.get(path, params={"request_key": key}).json()["items"][-1] == assistant
    audit = client.get(f"/api/v1/agent/messages/{assistant['id']}/tool-calls").json()
    assert [item["tool_name"] for item in audit["items"]] == [name for name, _ in choices]


def test_reject_identity_injection_and_proxy_metric_labels(seeded_user):
    registry = get_tool_registry()
    rejected = registry.execute("personal_best", UserContext(seeded_user.id), user_id=23)
    assert not rejected.ok
    result = registry.execute("training_load", UserContext(seeded_user.id), range="custom")
    assert not result.ok
    data = {"targets": [{"prediction": {"time_s": 1200}}]}
    mistaken = _figure("performance", "targets[0].prediction.time_s", "performance_actual", "实测用时", 1200)
    _, verified = verify_final_answer(_answer([mistaken]), [ToolEvidence("performance", {}, "c", {"ok": True, "data": data})])
    assert verified.status == "failed"


@pytest.mark.parametrize("tool", ["personal_best", "training_load", "performance"])
@pytest.mark.parametrize("arguments", [
    {"range": "custom"},
    {"range": "30d", "start": "2026-11-01T00:00:00+08:00", "end": "2026-11-20T00:00:00+08:00"},
    {"range": "custom", "start": "2026-11-21T00:00:00Z", "end": "2026-11-20T00:00:00Z"},
    {"as_of": "2026-11-22T00:00:00"},
    {"user_id": 2},
])
def test_professional_tools_reject_invalid_period_or_identity(tool, arguments, seeded_user):
    result = get_tool_registry().execute(tool, UserContext(seeded_user.id), **arguments)
    assert result.ok is False and result.error_code == "VALIDATION_ERROR"


def test_professional_prompt_units_match_answer_verifier():
    from app.agent.orchestrator import _system_prompt
    from app.agent.verification import ALLOWED_SOURCE_UNITS, ALLOWED_UNITS

    prompt = _system_prompt("Asia/Shanghai", "2026-11-26T12:00:00+08:00")
    assert "unit 只能是 " + "/".join(sorted(ALLOWED_UNITS)) + "；" in prompt
    assert "source_unit 只能是 " + "/".join(sorted(ALLOWED_SOURCE_UNITS)) + "；" in prompt
