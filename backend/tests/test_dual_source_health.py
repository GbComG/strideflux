"""Synthetic product sync tests. Tool descriptors are replayed without vendor requests."""

from datetime import date, datetime
import json
from types import SimpleNamespace

from sqlalchemy import select

from app.adapters import coros_mcp_client
from app.agent.verification import ToolEvidence, verify_final_answer
from app.adapters.garmin_health import TOOL_PINS
from app.adapters.garmin_mcp_client import make_http
from app.core.context import UserContext
from app.models.metric import DailyHealth, VendorMetric
from app.repository import users as users_repo
from app.services import source_adapter, sync as sync_service
from app.tools.registry import get_tool_registry
from tests.garmin_schema_fixtures import synthetic_garmin_inventory
from tests.test_garmin_adapter import FakeGarminTransport

DAY = "2026-11-25"
UNTIL = f"{DAY}T23:00:00+08:00"


def _source(client, vendor):
    result = client.post("/api/v1/sources", json={"name": vendor, "source_type": vendor})
    assert result.status_code == 201, result.text
    return result.json()["id"]


def _sync(client, source):
    result = client.post(f"/api/v1/sources/{source}/sync", json={"scope": "health", "until": UNTIL})
    assert result.status_code == 202, result.text
    return result.json()


def test_dual_source_health_sync_retries_and_reads_sqlite(client, db, seeded_user, monkeypatch):
    tools = synthetic_garmin_inventory(monkeypatch)
    sleep = {
        "dailySleepDTO": {
            "calendarDate": DAY, "sleepTimeSeconds": 24000, "napTimeSeconds": 1800,
            "deepSleepSeconds": 4100, "lightSleepSeconds": 15000, "remSleepSeconds": 4900,
            "awakeSleepSeconds": 900, "sleepStartTimestampGMT": 1795531200000,
            "sleepEndTimestampGMT": 1795556100000,
        },
        "restingHeartRate": 51, "sleepLevels": [{"level": 1}], "unrelated": "must not persist",
    }
    hrv = {"date": DAY, "last_night_avg_hrv_ms": 43.2, "status": "UNBALANCED",
           "sleep_start": "2026-11-24T23:00:00", "sleep_end": "2026-11-25T06:15:00",
           "hrv_readings": [{"time": "2026-11-25T02:00:00", "hrv_ms": 43}]}
    thresholds = {
        "start_date": DAY, "end_date": DAY,
        "heart_rate_history": [{"date": DAY + "T06:00:00+08:00", "heart_rate_bpm": 168, "series": "running"}],
        "speed_history": [{"date": DAY, "speed_mps": 4, "series": "running"}],
    }
    mock = FakeGarminTransport([], tools=tools, enrichment={
        "get_sleep_data": sleep, "get_hrv_data": None, "get_lactate_threshold": thresholds,
        "get_recovery_time_remaining": {"date": DAY, "value_type": "snapshot",
                                        "remaining_hours_at_snapshot": 2.25, "source": "training_readiness"},
        "get_body_battery": [{"date": DAY, "charged": 31, "drained": 0, "body_battery_level": 58,
                              "events": [{"type": "ACTIVITY", "body_battery_impact": -3}]}],
    })
    monkeypatch.setattr(source_adapter, "make_http", lambda endpoint, **_: make_http(endpoint, raw=mock))

    def coros_sleep(token, since, until):
        assert token == "mock-token"
        assert since == until == date.fromisoformat(DAY)
        text = (f"Sleep Overview\n\n{DAY}\nSleep Score: 80\n"
                "Daily Sleep: 8h 15min (incl. naps)\nMain Sleep (asleep): 7h 45min\n"
                "Deep Sleep Ratio: 23%\nLight Sleep Ratio: 51%\nREM Ratio: 26%\n"
                "Awake Time: 0 min\nNaps Total: 30 min")
        return {"result": {"content": [{"type": "text", "text": json.dumps(text)}]}}, SimpleNamespace(status=200)

    monkeypatch.setattr(coros_mcp_client, "call_sleep_overview", coros_sleep)
    def mock_coros_access_token(self, user_id, source_id, *, resource):
        assert resource == coros_mcp_client.DEFAULT_MCP_URL
        return "mock-token"

    monkeypatch.setattr(type(source_adapter.get_coros_oauth_service()), "get_access_token", mock_coros_access_token)
    monkeypatch.setattr(coros_mcp_client, "_direct_open",
                        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("Unexpected vendor access")))

    users_repo.upsert_profile(seeded_user.id, db, {"hr_lthr": 163, "timezone": "Asia/Shanghai"})
    db.commit()
    garmin, coros = (_source(client, vendor) for vendor in ("garmin_mcp", "coros_mcp"))
    first = _sync(client, garmin)
    assert first["scope"] == "health" and first["status"] == "partial"
    assert first["health"]["created"] and set(first["health"]["issues"]) == {"get_hrv_data"}
    mock.enrichment["get_hrv_data"] = hrv
    second = _sync(client, garmin)
    assert second["status"] == "succeeded"
    assert second["health"]["created"] == 2
    third = _sync(client, garmin)
    assert third["health"]["created"] == 0 and third["health"]["duplicate"] > 0
    from app.models.source import DataSource

    coros_source = db.get(DataSource, coros)
    coros_source.status = "connected"
    coros_source.is_enabled = 1
    db.commit()
    coros_result = _sync(client, coros)
    assert coros_result["status"] == "partial"
    assert set(coros_result["health"]["issues"]) == {"querySleepHrv", "queryFitnessAssessmentOverview"}
    assert all(params["name"] in TOOL_PINS for method, params, _ in mock.calls if method == "tools/call")

    def read(name):
        result = client.get(f"/api/v1/analysis/{name}", params={"range": "7d", "as_of": UNTIL})
        assert result.status_code == 200, result.text
        return result.json()

    rows = {item["source_type"]: item for item in read("recovery")["observations"]}
    assert set(rows) == {"garmin_mcp", "coros_mcp"}
    assert rows["garmin_mcp"]["sleep_total_s"] == 24000
    assert rows["garmin_mcp"]["sleep_rem_s"] == 4900
    assert rows["garmin_mcp"]["recovery_time_s"] == 8100
    assert rows["garmin_mcp"]["sleep_awake_s"] == 900
    assert rows["garmin_mcp"]["sleep_efficiency"] is None
    assert rows["garmin_mcp"]["hrv_nightly_ms"] == 43.2
    assert rows["garmin_mcp"]["hrv_rmssd_ms"] is None
    assert rows["garmin_mcp"]["hrv_status"] == "UNBALANCED"
    assert rows["garmin_mcp"]["hrv_window_end"] == "2026-11-24T22:15:00Z"
    assert rows["coros_mcp"]["sleep_total_s"] == 27900
    assert rows["coros_mcp"]["sleep_awake_s"] == 0
    assert rows["coros_mcp"]["sleep_deep_s"] is None
    assert rows["coros_mcp"]["sleep_stage_ratios_pct"]["deep"] == 23
    assert rows["coros_mcp"]["hrv_status"] is None

    threshold = read("threshold")
    assert threshold["lthr"]["bpm"] == 163
    assert threshold["threshold_pace"]["source"] == "garmin_mcp"
    assert threshold["device_estimate"]["bpm"] == 168
    assert threshold["lab_measurement"]["available"] is False
    estimates = {x["metric_code"]: x for x in threshold["vendor_estimates"]}
    assert estimates["threshold.running_hr"]["value"] == 168
    assert estimates["threshold.running_hr"]["measured_at"] == "2026-11-24T22:00:00Z"
    assert estimates["threshold.running_pace"]["value"] == 250
    assert estimates["threshold.running_pace"]["measured_at"] is None

    battery = client.get("/api/v1/analysis/body-battery", params={"start_date": DAY, "end_date": DAY}).json()
    assert {row["metric_code"]: row["value"] for row in battery["items"]} == {
        "garmin.body_battery.level": 58, "garmin.body_battery.charged": 31, "garmin.body_battery.drained": 0,
    }
    assert "body_battery" not in json.dumps(rows)
    db.expire_all()
    assert len(db.scalars(select(DailyHealth)).all()) == 2
    facts = {row.metric_code: row for row in db.scalars(
        select(VendorMetric).where(VendorMetric.source_type == "garmin_mcp")
    )}
    assert facts["sleep.main_duration"].raw_ref["sleepLevels"] == sleep["sleepLevels"]
    assert "unrelated" not in facts["sleep.main_duration"].raw_ref
    assert facts["hrv.sleep_avg"].raw_ref["observation"]["hrv_readings"] == hrv["hrv_readings"]
    assert facts["garmin.body_battery.level"].raw_ref["observation"]["events"]
    db.rollback()

    calls = len(mock.calls)
    agent = get_tool_registry().execute("vendor_health", UserContext(user_id=seeded_user.id),
                                        range="7d", as_of=UNTIL)
    assert agent.ok, agent.error_message
    assert agent.data["data_source"] == "database"
    assert {row["source_type"] for row in agent.data["observations"]} == set(rows)
    assert agent.data["threshold_hr"][0]["bpm"] == 168
    assert agent.data["threshold_pace"][0]["s_per_km"] == 250
    assert len(mock.calls) == calls


    figure = {"id": "hr", "label": "设备估计乳酸阈心率", "value": 168, "unit": "bpm",
              "source_tool": "vendor_health", "source_path": "data.threshold_hr[0].bpm",
              "source_unit": "bpm", "source_metric": "device_lthr"}
    rendered, verification = verify_final_answer(
        json.dumps({"segments": [{"type": "figure", "figure_id": "hr"}], "figures": [figure]}),
        [ToolEvidence(name="vendor_health", arguments={}, call_id="health", payload={"data": agent.data})],
    )
    assert verification.status == "verified" and "Garmin 设备估计 168 bpm" in rendered

    monkeypatch.setattr(sync_service, "_utcnow", lambda: datetime.fromisoformat(DAY + "T12:00:00"))
    mock.enrichment["get_lactate_threshold"] = {
        "speed_hr_date": "2026-11-20", "lactate_threshold_heart_rate_bpm": 166,
        "lactate_threshold_speed_mps": 3.8, "heart_rate_cycling_bpm": 158,
    }
    response = client.post(f"/api/v1/sources/{garmin}/sync", json={"scope": "health"})
    assert response.status_code == 202 and response.json()["status"] == "succeeded"
    assert any(params == {"name": "get_lactate_threshold", "arguments": {}}
               for method, params, _ in mock.calls if method == "tools/call")
    previous_day = client.get("/api/v1/analysis/threshold", params={
        "range": "custom", "start": "2026-11-20T00:00:00+08:00", "end": "2026-11-20T23:59:59+08:00",
    }).json()
    values = {row["metric_code"]: row["value"] for row in previous_day["vendor_estimates"]}
    assert values == {"threshold.running_hr": 166, "threshold.running_pace": 263.158}
