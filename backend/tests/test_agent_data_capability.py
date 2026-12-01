"""Offline Agent turn through the HTTP API, real tool registry and migrated SQLite."""

import json
from datetime import date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.agent.llm import LlmConfig, LlmResponse, LlmToolCall
from app.agent.orchestrator import AgentOrchestrator, get_agent_orchestrator
from app.agent.verification import ToolEvidence, verify_final_answer
from app.core.context import UserContext
from app.models.activity import Activity, ActivitySource, ActivityStream
from app.models.metric import DailyHealth
from app.models.source import DataSource, SyncJob
from app.models.training_plan import TrainingPlan, TrainingPlanSession, TrainingPlanWeek
from app.repository.users import upsert_profile
from app.repository.vendor_metrics import VendorMetricInput
from app.services.vendor_health import HealthFetch, persist_health
from app.tools.registry import AGENT_READ_TOOLS, get_tool_registry
from tests.test_t10_vendor_metrics import _point, _trend
from app.services.training_metrics import persist_training_load_trend

DAY = date(2026, 11, 28)
NOW = "2026-11-28T08:00:00+08:00"
UTC_NOW = datetime(2026, 11, 28)
QUESTION = "结合我最近的训练负荷、睡眠、HRV 和训练计划，分析今天的恢复情况，并告诉我今天原定训练是否需要调整。"


def _source(db, owner, name, status="connected"):
    source = DataSource(user_id=owner, source_type=name, name=name, status=status, is_enabled=1)
    db.add(source)
    db.flush()
    return source


def _health(source, day, *, with_hrv, short=False):
    rows = [
        ("sleep.main_duration", 19800 if short else 27000, "s"),
        ("sleep.deep_duration", 3600, "s"), ("sleep.light_duration", 12600, "s"),
        ("sleep.rem_duration", 3600, "s"), ("sleep.score", 64 if short else 86, "score"),
        ("heart.resting", 54 if short else 48, "bpm"),
    ]
    if source == "garmin_mcp":
        rows += [("garmin.body_battery.level", 49, "score"), ("threshold.running_hr", 173, "bpm")]
    if with_hrv:
        rows.append(("hrv.sleep_avg", 44 if short else 62, "ms"))
    items = [
        VendorMetricInput(source_type=source, metric_code=code, granularity="daily",
                          local_date=day, value_num=value, unit=unit)
        for code, value, unit in rows
    ]
    if with_hrv:
        items.append(VendorMetricInput(source_type=source, metric_code="hrv.sleep_status", granularity="daily",
                                       local_date=day, value_text="LOW" if short else "BALANCED"))
    return items


def _fake_reply(content="", calls=None):
    return LlmResponse(content, calls or [], "stop", {}, "synthetic")


def _call(name, arguments):
    raw = json.dumps(arguments)
    return _fake_reply(calls=[LlmToolCall(name, name, raw, {
        "type": "function", "id": name, "function": {"name": name, "arguments": raw},
    })])


def _message(client):
    conv = client.post("/api/v1/agent/conversations", json={}).json()["id"]
    response = client.post(f"/api/v1/agent/conversations/{conv}/messages",
                           json={"request_key": str(uuid4()), "content": QUESTION})
    assert response.status_code == 200, response.text
    reply = response.json()["assistant"]
    assert reply["state"] == "completed", response.text
    return reply


class RecoveryGateway:
    """Select tools and assemble figures from the actual results each round receives."""

    def __init__(self):
        self.results = {}
        self.final_calls = 0

    def chat(self, *, messages, tools, **kwargs):
        if messages[-1]["role"] == "user":
            self.results.clear()
            names = {item["function"]["name"] for item in tools}
            assert names == AGENT_READ_TOOLS
            assert "training_context" in messages[0]["content"] and "vendor_health" in messages[0]["content"]
            assert messages[-1]["content"] == QUESTION
            return _call("vendor_health", {"range": "7d", "as_of": NOW})

        for msg in messages:
            if msg["role"] == "tool":
                payload = json.loads(msg["content"])
                assert payload["ok"], payload
                self.results[msg["name"]] = payload["data"]
        health = self.results["vendor_health"]
        if "training_context" not in self.results:
            assert tools
            # The next tool uses the actual cutoff returned by the first call.
            return _call("training_context", {"range": "30d", "as_of": health["range_end_local"]})

        # 工具预算放宽后，模型可以在拿到两份结果后的任意一轮给出最终回答；
        # 这里不再假设“只有收口轮才允许总结”。
        self.final_calls += 1
        training = self.results["training_context"]
        assert health["focus_date"] == training["focus_date"]
        segments = []
        figures = []

        def text(value):
            segments.append({"type": "text", "text": value})

        def figure(tool, path, value, metric, label, unit):
            key = f"f{len(figures)}"
            figures.append({"id": key, "label": label, "value": value, "unit": unit, "source_tool": tool,
                            "source_path": path, "source_metric": metric, "source_unit": unit})
            segments.append({"type": "figure", "figure_id": key})

        current = [(index, row) for index, row in enumerate(health["observations"])
                   if row["local_date"] == health["focus_date"]]
        assert "tsb" in training["unsupported_metrics"]
        for index, row in current:
            text("今日睡眠评分")
            figure("vendor_health", f"data.observations[{index}].sleep_score", row["sleep_score"],
                   "sleep_score", "睡眠评分", "score")
            if row["hrv_nightly_ms"] is not None:
                text("夜间 HRV")
                figure("vendor_health", f"data.observations[{index}].hrv_nightly_ms", row["hrv_nightly_ms"],
                       "vendor_sleep_hrv", "夜间HRV", "ms")
        garmin_today = next((row for _, row in current if row["source_type"] == "garmin_mcp"), {})
        comparable = [row["hrv_nightly_ms"] for row in health["observations"]
                      if row["source_type"] == "garmin_mcp" and row["local_date"] < health["focus_date"]
                      and row["hrv_nightly_ms"] is not None]
        if garmin_today.get("hrv_nightly_ms") is None:
            text("当日缺少 Garmin 夜间变异性，证据有限。")
        if health["focus_vendor_differences"]:
            text("同日厂商有差异，应分开解释。")
        summary = training["trimp"]["summary"]
        if summary["computable_count"]:
            text("近期负荷")
            figure("training_context", "data.trimp.summary.total_load_au", summary["total_load_au"],
                   "training_load", "训练负荷", "au")
        plan = training["plan"]
        if plan["items"]:
            text("原计划距离")
            figure("training_context", "data.plan.items[0].target_distance_m",
                   plan["items"][0]["target_distance_m"], "plan_distance", "计划距离", "m")
            if comparable and garmin_today.get("hrv_nightly_ms") is not None:
                if garmin_today["hrv_nightly_ms"] < min(comparable) and summary["computable_count"]:
                    text("推断恢复可能偏弱，考虑降低原定课次强度。观察到相关变化，原因未确定。")
        for option in health["sync_options"]["items"]:
            if (option["last_health_job"] or {}).get("status") == "failed":
                text("最近健康同步失败，仍缺少新观测。")
        if not current:
            text("没有目标日健康观测，需要根据数据源状态补齐。")
        return _fake_reply(json.dumps({"segments": segments, "figures": figures}, ensure_ascii=False))


@pytest.fixture
def model(client, monkeypatch):
    monkeypatch.setattr("app.agent.orchestrator.load_llm_config", lambda *_: LlmConfig("unused", "synthetic"))
    monkeypatch.setattr("app.agent.orchestrator._now_context", lambda *_: ("Asia/Shanghai", NOW))
    monkeypatch.setattr("app.services.training_plan_progress._today", lambda *_: DAY)
    monkeypatch.setitem(client.app.dependency_overrides, get_agent_orchestrator,
                        lambda: AgentOrchestrator(gateway=gateway))
    gateway = RecoveryGateway()
    return gateway


def _training(db, owner, garmin):
    upsert_profile(owner, db, {"hr_max": 190, "hr_rest": 48, "timezone": "Asia/Shanghai"})
    activities = []
    for offset in range(1, 29, 2):
        row = Activity(user_id=owner, activity_type="running", started_at=UTC_NOW-timedelta(days=offset),
                       duration_s=1800, distance_m=6000, avg_hr=145, max_hr=166)
        db.add(row)
        db.flush()
        db.add(ActivitySource(user_id=owner, activity_id=row.id, source_type="manual",
                              source_record_id=f"synthetic-{offset}", started_at=row.started_at, is_primary=1))
        activities.append(row)
    plan = TrainingPlan(user_id=owner, plan_group_key=str(uuid4()), version=1, request_key=str(uuid4()),
                        request_sha256="0"*64, title="合成计划", status="active", start_date=DAY-timedelta(days=2),
                        end_date=DAY+timedelta(days=2), created_at=UTC_NOW)
    db.add(plan)
    db.flush()
    week = TrainingPlanWeek(user_id=owner, plan_id=plan.id, week_index=1, week_start=plan.start_date,
                            week_end=plan.end_date)
    db.add(week)
    db.flush()
    db.add_all([
        TrainingPlanSession(user_id=owner, week_id=week.id, session_index=1,
                            session_date=DAY-timedelta(days=1), session_type="running",
                            target_distance_m=6000, matched_activity_id=activities[0].id),
        TrainingPlanSession(user_id=owner, week_id=week.id, session_index=2, session_date=DAY,
                            session_type="running", target_distance_m=8000, target_hr_zone="Z4"),
    ])
    persist_training_load_trend(owner, db, _trend([_point(str(DAY-timedelta(days=i))) for i in range(2, -1, -1)]),
                                data_source_id=garmin.id)
    db.commit()
    return activities[0]


@pytest.mark.parametrize("with_today_hrv", [True, False], ids=["dual-source-recovery", "today-hrv-missing"])
def test_recovery_turn(client, db, seeded_user, model, with_today_hrv):
    owner = seeded_user.id
    garmin = _source(db, owner, "garmin_mcp")
    coros = _source(db, owner, "coros_mcp")
    persist_health(owner, db, garmin.source_type, garmin.id, HealthFetch(observations=[
        _health(garmin.source_type, DAY-timedelta(days=i), with_hrv=with_today_hrv or i != 0, short=i == 0)
        for i in (0, 1, 3, 6)
    ]))
    persist_health(owner, db, coros.source_type, coros.id, HealthFetch(
        observations=[_health(coros.source_type, DAY, with_hrv=False)],
        snapshots={"queryFitnessAssessmentOverview": {"vo2max": 68}},
    ))
    today = db.scalar(select(DailyHealth).where(DailyHealth.local_date == DAY, DailyHealth.source_type == "garmin_mcp"))
    today.respiration_brpm = 14.4
    today.stress_avg = 21
    _training(db, owner, garmin)
    reply = _message(client)
    assert reply["verification_status"] == "verified"
    assert model.final_calls == 1
    health, train = model.results["vendor_health"], model.results["training_context"]
    assert health["focus_date"] == str(DAY)
    assert health["coverage_by_source"]["garmin_mcp"]["missing_days"] == 3
    assert health["body_battery"][-1]["level"] == 49
    row = next(row for row in health["observations"] if row["local_date"] == str(DAY)
               and row["source_type"] == "garmin_mcp")
    assert row["respiration_brpm"] == 14.4 and row["stress_avg"] == 21
    assert "sleep_period_stress" in health["unsupported_or_unverified"]
    assert "dated_vo2max" in health["unsupported_or_unverified"]
    assert "sleep_score" in health["focus_vendor_differences"]
    assert train["activity_sources"] == ["manual"]
    assert train["trimp"]["summary"]["activity_count"] == 14
    assert train["trimp"]["summary"]["avg_estimate_count"] == 14
    assert train["garmin_load"]["items"][-1]["acute_load"] == 433
    assert train["garmin_load"]["items"][-1]["chronic_load"] == 584
    assert "tsb" not in train["garmin_load"]["items"][-1]
    assert train["plan"]["items"][0]["status"] == "pending"
    assert train["plan"]["week_progress"]["completed_sessions"] == 1
    assert ("推断恢复可能偏弱" in reply["content"]) is with_today_hrv
    assert ("当日缺少 Garmin" in reply["content"]) is (not with_today_hrv)
    assert "Garmin 64 分（2026-11-28）" in reply["content"]
    assert "COROS" in reply["content"] and "手动记录或导入" in reply["content"]
    evidence = client.get(f'/api/v1/agent/messages/{reply["id"]}/tool-calls').json()["items"]
    assert {item["tool_name"] for item in evidence} == {"vendor_health", "training_context"}


def test_sleep_only_and_out_of_range(client, db, seeded_user, model):
    db.add(DailyHealth(user_id=seeded_user.id, source_type="garmin_mcp", local_date=DAY,
                       sleep_total_s=26000, sleep_score=79))
    db.commit()
    reply = _message(client)
    assert reply["verification_status"] == "verified"
    health = model.results["vendor_health"]
    assert health["sync_options"]["status"] == "no_vendor_source"
    assert "hrv_nightly_ms" in health["range_missing_fields"]
    assert "当日缺少 Garmin" in reply["content"]
    empty = get_tool_registry().execute("vendor_health", UserContext(seeded_user.id), range="7d",
                                        as_of="2026-10-01T08:00:00+08:00")
    assert empty.ok and empty.data["status"] == "no_data" and empty.data["observations_total"] == 0
    training = model.results["training_context"]
    assert training["plan"]["status"] == "no_active_plan"
    assert training["garmin_load"]["status"] == "empty"


def test_summary_only_and_stream_owner_scope(db, seeded_user, second_user):
    row = Activity(user_id=seeded_user.id, activity_type="running", started_at=UTC_NOW, duration_s=1800,
                   distance_m=6000)
    db.add(row)
    db.commit()
    user = UserContext(seeded_user.id)
    registry = get_tool_registry()
    summary = registry.execute("activities_query", user)
    assert summary.data["items"][0]["id"] == row.id
    detail = registry.execute("activity_detail", user, activity_id=row.id)
    assert detail.ok and detail.data["detail_status"] == "no_laps_or_vendor_detail"
    assert detail.data["laps"] == [] and detail.data["avg_hr"] is None
    assert registry.execute("activity_stream", user, activity_id=row.id, stream_type="cadence").data["status"] == "no_samples"
    db.add_all([ActivityStream(activity_id=row.id, stream_type="cadence", sample_index=i, value=173+i)
                for i in range(2)])
    db.commit()
    first = registry.execute("activity_stream", user, activity_id=row.id, stream_type="cadence", page_size=1)
    assert first.data["items"][0]["value"] == 173 and first.data["next_after_index"] == 0
    second = registry.execute("activity_stream", user, activity_id=row.id, stream_type="cadence", after_index=0)
    assert second.data["items"][0]["value"] == 174 and second.data["next_after_index"] is None
    denied = registry.execute("activity_stream", UserContext(second_user.id), activity_id=row.id, stream_type="cadence")
    assert not denied.ok and denied.error_code == "NOT_FOUND"

    # 摘要模式：一次调用拿到全部采样流的聚合（此前每种流要单独调一次）
    db.add_all([ActivityStream(activity_id=row.id, stream_type="hr", sample_index=i, value=150 + i)
                for i in range(3)])
    db.commit()
    summary_mode = registry.execute("activity_stream", user, activity_id=row.id, mode="summary")
    assert summary_mode.ok
    streams = {item["stream_type"]: item for item in summary_mode.data["streams"]}
    assert set(streams) == {"cadence", "hr"}
    assert streams["cadence"]["samples"] == 2 and streams["cadence"]["min"] == 173.0
    assert streams["hr"]["samples"] == 3 and streams["hr"]["max"] == 152.0
    assert summary_mode.data["mode"] == "summary"
    # 过滤单一流
    only_hr = registry.execute("activity_stream", user, activity_id=row.id, mode="summary",
                               stream_type="hr")
    assert [item["stream_type"] for item in only_hr.data["streams"]] == ["hr"]
    # 别人的活动：摘要模式也必须拒绝
    denied_summary = registry.execute("activity_stream", UserContext(second_user.id),
                                      activity_id=row.id, mode="summary")
    assert not denied_summary.ok and denied_summary.error_code == "NOT_FOUND"


def test_connection_and_user_confirmed_sync_failure_then_retry(client, db, seeded_user, model, monkeypatch):
    source = _source(db, seeded_user.id, "garmin_mcp", "configured")
    db.commit()
    calls = []

    class Adapter:
        tz_offset_min = None

        def fetch_health(self, since, until, *, latest):
            calls.append((since, until))
            if len(calls) == 1:
                return HealthFetch(issues={"get_hrv_data": "HEALTH_TOOL_UNAVAILABLE"})
            return HealthFetch(observations=[_health(source.source_type, until, with_hrv=True)])

    monkeypatch.setattr("app.api.v1.sources.build_adapter", lambda *_: Adapter())
    monkeypatch.setattr("app.api.v1.sources.apply_adapter_timezone", lambda *_: None)
    _message(client)
    before = model.results["vendor_health"]["sync_options"]["items"][0]
    assert before["required_action"] == "connect_or_enable"
    assert calls == [] and db.scalar(select(SyncJob)) is None
    source.status = "connected"
    db.commit()
    endpoint = f"/api/v1/sources/{source.id}/sync"
    body = {"scope": "health", "since": "2026-11-28T00:00:00+08:00", "until": NOW}
    failed = client.post(endpoint, json=body)
    assert failed.status_code == 202 and failed.json()["status"] == "failed", failed.text
    reply = _message(client)
    after = model.results["vendor_health"]["sync_options"]["items"][0]
    assert after["last_health_job"]["status"] == "failed"
    assert after["last_health_job"]["tool_unavailable_reported"] is True
    assert after["required_action"] == "user_confirm_health_sync"
    assert "最近健康同步失败" in reply["content"]
    assert len(calls) == 1
    retried = client.post(endpoint, json=body)
    assert retried.status_code == 202 and retried.json()["status"] == "succeeded", retried.text
    reply = _message(client)
    assert reply["verification_status"] == "verified"
    health = model.results["vendor_health"]
    assert health["observations"][-1]["hrv_nightly_ms"] == 62
    assert health["sync_options"]["items"][0]["last_health_job"]["status"] == "succeeded"
    assert calls == [(DAY, DAY), (DAY, DAY)]



def test_midnight_end_and_unavailable_figures(db, seeded_user):
    owner = seeded_user.id
    source = _source(db, owner, "garmin_mcp")
    recent = DAY - timedelta(days=1)
    persist_health(owner, db, source.source_type, source.id, HealthFetch(observations=[
        _health(source.source_type, recent, with_hrv=False),
        _health(source.source_type, DAY, with_hrv=True),
    ]))
    db.commit()
    result = get_tool_registry().execute(
        "vendor_health", UserContext(owner), range="custom",
        start="2026-11-27T00:00:00+08:00", end="2026-11-28T00:00:00+08:00",
    )
    assert result.ok and result.data["focus_date"] == str(recent)
    assert [row["local_date"] for row in result.data["observations"]] == [str(recent)]
    evidence = [ToolEvidence("vendor_health", {}, "synthetic", {"ok": True, "data": result.data})]
    for path, label, metric, unit in (
        ("hrv_nightly_ms", "夜间HRV", "vendor_sleep_hrv", "ms"),
        ("stress_avg", "睡眠期压力", "sleep_period_stress", "score"),
        ("sleep_score", "静息心率", "resting_hr", "bpm"),
    ):
        figure = {"id": "f", "label": label, "value": 99, "unit": unit, "source_unit": unit,
                  "source_tool": "vendor_health", "source_path": f"data.observations[0].{path}",
                  "source_metric": metric}
        answer, verification = verify_final_answer(json.dumps({
            "segments": [{"type": "figure", "figure_id": "f"}], "figures": [figure],
        }), evidence)
        assert verification.figures_verified == 0 and "99" not in answer
