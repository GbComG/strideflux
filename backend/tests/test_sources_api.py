"""数据源 API：新建 / 测试连接 / 能力 / 手动同步 / 任务日志。

Garmin 全部走 fake 传输（无真实请求）；COROS 未接线凭证，必须明确 AUTH_REQUIRED。
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

import app.api.v1.sources as sources_api
from app.adapters import coros_mcp_client
from app.adapters.garmin_contract import CONTRACT, FIT_TOOL
from app.adapters.garmin import GarminMCPAdapter
from app.adapters.garmin_mcp_client import DEFAULT_ENDPOINT, make_http
from app.core.context import UserContext
from app.models.activity import Activity, ActivitySource
from app.services import source_adapter
from app.tools.registry import get_tool_registry
from tests.garmin_schema_fixtures import synthetic_garmin_inventory
from tests.test_garmin_adapter import ENDPOINT, TZ, FakeGarminTransport, _activity


def _create(client, body: dict | None = None, **kwargs) -> dict:
    payload = {**kwargs, **(body or {})}
    response = client.post("/api/v1/sources", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _garmin_body(name: str = "Garmin", config: dict | None = None) -> dict:
    return {
        "source_type": "garmin_mcp",
        "name": name,
        "implementation": "Taxuspt/garmin_mcp",
        "config": config if config is not None else {"endpoint": ENDPOINT, "tz_offset_min": TZ},
    }


def test_create_and_list_source(client, seeded_user):
    created = _create(client, **_garmin_body())

    assert created["source_type"] == "garmin_mcp"
    assert created["status"] == "configured"
    assert created["credential_hint"] is None

    listing = client.get("/api/v1/sources").json()
    assert listing["total"] == 1
    assert listing["items"][0]["id"] == created["id"]


def test_create_rejects_plaintext_credentials(client, seeded_user):
    response = client.post("/api/v1/sources", json={**_garmin_body(), "credentials": {"token": "x"}})

    assert response.status_code == 422
    assert "凭证" in response.json()["message"]


def test_create_rejects_unknown_config_key(client, seeded_user):
    response = client.post("/api/v1/sources", json={
        "source_type": "garmin_mcp", "name": "G", "config": {"endpoint": ENDPOINT, "token": "x"},
    })

    assert response.status_code == 422
    assert response.json()["detail"]["unknown"] == ["token"]


def test_create_duplicate_name_conflicts(client, seeded_user):
    _create(client, **_garmin_body())
    response = client.post("/api/v1/sources", json=_garmin_body())

    assert response.status_code == 409
    assert response.json()["code"] == "CONFLICT"


def test_test_connection_endpoint_uses_adapter(client, seeded_user, monkeypatch):
    created = _create(client, **_garmin_body())
    transport = FakeGarminTransport([[_activity(1)]])
    monkeypatch.setattr(sources_api, "build_adapter",
                        lambda ds: GarminMCPAdapter(endpoint=ENDPOINT, http=make_http(ENDPOINT, raw=transport),
                                                    tz_offset_min=TZ))

    body = client.post(f"/api/v1/sources/{created['id']}/test").json()

    assert body["ok"] is True and body["auth_state"] == "valid"
    assert body["details"]["verified"] is True
    assert body["latency_ms"] is not None


def test_test_connection_without_transport_is_honest(client, seeded_user, monkeypatch):
    created = _create(client, **_garmin_body())
    # 不注入传输：用于证明"未配置传输时不会偷偷发起真实请求"
    monkeypatch.setattr(sources_api, "build_adapter", lambda ds: GarminMCPAdapter(endpoint=ENDPOINT))

    body = client.post(f"/api/v1/sources/{created['id']}/test").json()

    assert body["ok"] is False
    assert body["details"]["verified"] is False
    assert ENDPOINT in body["message"]


def test_capabilities_endpoint_lists_tools(client, seeded_user, monkeypatch):
    created = _create(client, **_garmin_body())
    transport = FakeGarminTransport([[_activity(1)]])
    monkeypatch.setattr(sources_api, "build_adapter",
                        lambda ds: GarminMCPAdapter(endpoint=ENDPOINT, http=make_http(ENDPOINT, raw=transport),
                                                    tz_offset_min=TZ))

    body = client.get(f"/api/v1/sources/{created['id']}/capabilities").json()

    assert {tool["name"] for tool in body["tools"]} == {
        "get_activities_by_date", "get_activity", "get_activity_splits",
    }
    assert all(tool["verified"] for tool in body["tools"])
    assert body["supports_pagination"] is True
    assert body["supports_incremental"] is False


def test_sync_endpoint_runs_unified_service(client, seeded_user, db, monkeypatch):
    created = _create(client, **_garmin_body())
    transport = FakeGarminTransport([
        [_activity(2001), _activity(2002, distance=5000.0, duration=1800)]
    ])
    monkeypatch.setattr(sources_api, "build_adapter",
                        lambda ds: GarminMCPAdapter(endpoint=ENDPOINT, http=make_http(ENDPOINT, raw=transport),
                                                    tz_offset_min=TZ))

    response = client.post(f"/api/v1/sources/{created['id']}/sync", json={})

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["created"] == 2 and body["fetched"] == 2
    assert body["error_code"] is None

    db.expire_all()
    sources = list(db.execute(select(ActivitySource)).scalars())
    assert len(sources) == 2
    assert sorted(row.source_record_id for row in sources) == ["2001", "2002"]

    jobs = client.get(f"/api/v1/sources/{created['id']}/sync-jobs").json()
    assert jobs["items"][0]["id"] == body["id"]

    logs = client.get(f"/api/v1/sources/{created['id']}/logs").json()
    assert logs["items"] and all(item["sync_job_id"] == body["id"] for item in logs["items"])


def test_sync_full_requires_explicit_since(client, seeded_user, monkeypatch):
    created = _create(client, **_garmin_body())
    monkeypatch.setattr(sources_api, "build_adapter",
                        lambda ds: GarminMCPAdapter(endpoint=ENDPOINT, tz_offset_min=TZ))

    response = client.post(f"/api/v1/sources/{created['id']}/sync", json={"full": True})

    assert response.status_code == 422
    assert "since" in response.json()["message"]


def test_coros_source_is_not_silently_connected(client, seeded_user, db, monkeypatch):
    created = _create(client, {"source_type": "coros_mcp", "name": "COROS"})

    test_body = client.post(f"/api/v1/sources/{created['id']}/test").json()
    assert test_body["ok"] is False
    assert "AUTH_REQUIRED" in test_body["message"]

    caps = client.get(f"/api/v1/sources/{created['id']}/capabilities").json()
    assert caps["tools"] == []
    assert "未验证" in caps["notes"][0]

    sync_body = client.post(f"/api/v1/sources/{created['id']}/sync", json={}).json()
    assert sync_body["status"] == "failed"
    assert sync_body["error_code"] == "AUTH_REQUIRED"
    db.expire_all()
    assert db.execute(select(Activity)).scalars().all() == []


def test_manual_source_is_not_syncable(client, seeded_user):
    created = _create(client, {"source_type": "manual", "name": "History"})

    assert client.post(f"/api/v1/sources/{created['id']}/test").status_code == 422
    assert client.post(f"/api/v1/sources/{created['id']}/sync", json={}).status_code == 422


def test_missing_source_returns_404(client, seeded_user):
    assert client.get("/api/v1/sources/9999/capabilities").status_code == 404
    assert client.post("/api/v1/sources/9999/test").status_code == 404
    assert client.post("/api/v1/sources/9999/sync", json={}).status_code == 404


def test_patch_and_delete_still_501(client, seeded_user):
    created = _create(client, **_garmin_body())
    assert client.patch(f"/api/v1/sources/{created['id']}", json={}).status_code == 501
    assert client.delete(f"/api/v1/sources/{created['id']}").status_code == 501


def test_default_endpoint_constant_matches_product_default():
    # 产品默认取历史部署记录 8765；如部署端口变化，应在数据源 config.endpoint 显式给出。
    assert DEFAULT_ENDPOINT == "http://127.0.0.1:8771/mcp"



def test_garmin_release_sync_reads_sqlite_after_retry(client, seeded_user, db, monkeypatch):
    tools = synthetic_garmin_inventory(monkeypatch)
    row = _activity(5991, duration=1800, distance=5000, start="2026-11-26 07:15:00")
    row.pop("max_hr_bpm")
    mock_mcp = FakeGarminTransport(
        [[row, row]], tools=tools,
        enrichment={"get_activity": None, "get_activity_splits": None, FIT_TOOL: None},
    )
    built_endpoints = []

    def bind(endpoint, **_options):
        built_endpoints.append(endpoint)
        return make_http(endpoint, raw=mock_mcp)

    def training(payload, _token, _session):
        if payload["method"] != "tools/call":
            return mock_mcp(payload, _token, _session)
        args = payload["params"]["arguments"]
        data = {**args, "days_with_data": 0, "trend": []}
        return mock_mcp._json({
            "jsonrpc": "2.0", "id": 1,
            "result": {"content": [{"type": "text", "text": json.dumps(data)}]},
        })

    monkeypatch.setattr(coros_mcp_client, "_direct_open", lambda *_a, **_kw: pytest.fail("Network reached"))
    monkeypatch.setattr(source_adapter, "make_http", bind)
    monkeypatch.setattr(source_adapter, "make_t10_http", lambda endpoint, **_: make_http(endpoint, raw=training))

    created = _create(client, **_garmin_body(config={"tz_offset_min": TZ}))
    source_url = f"/api/v1/sources/{created['id']}"
    assert client.post(f"{source_url}/test").json()["ok"] is True
    source = client.get("/api/v1/sources").json()["items"][0]
    assert (source["status"], source["is_enabled"]) == ("connected", True)
    assert source["last_connected_at"] is not None

    def sync():
        response = client.post(f"{source_url}/sync", json={
            "since": "2026-11-25T16:00:00Z", "until": "2026-11-26T15:59:59Z",
        })
        assert response.status_code == 202, response.text
        return response.json()

    first = sync()
    assert (first["status"], first["created"], first["skipped_duplicate"]) == ("partial", 1, 1)
    assert first["error_code"] == "ACTIVITY_ENRICHMENT_PARTIAL"
    assert {"GET_ACTIVITY_GATE_BODY_ERROR", "GET_ACTIVITY_SPLITS_GATE_BODY_ERROR"} <= {
        event["code"] for event in first["events"]
    }
    items = client.get("/api/v1/activities").json()["items"]
    assert [a["sources"] for a in items] == [["garmin_mcp"]]
    activity_id = items[0]["id"]
    activity_url = f"/api/v1/activities/{activity_id}"
    incomplete = client.get(activity_url).json()
    assert incomplete["distance_m"] == 5000
    assert incomplete["max_hr"] is None
    assert incomplete["training_load"] is None
    assert incomplete["training_load_source"] is None
    assert client.get(f"{activity_url}/laps").json()["items"] == []

    detail = {
        "id": 5991, "start_time_gmt": "2026-11-25 22:15:00", "start_time_local": row["start_time"],
        "moving_duration_seconds": 1700, "max_speed_mps": 5, "max_hr_bpm": 179,
        "avg_cadence": 171.6, "avg_power_watts": 248, "avg_stride_length_cm": 112,
        "training_load": 0, "training_effect": 2.8,
    }
    splits = {"activity_id": 5991, "lap_count": 1, "laps": [{
        "lap_number": 1, "distance_meters": 1000, "duration_seconds": 347.9,
        "avg_speed_mps": 2.5, "avg_hr_bpm": 145, "avg_cadence": 170,
        "avg_power_watts": 0, "elevation_gain_meters": 0,
    }]}
    fit = {"activity_id": 5991, "records": [
        {"timestamp": "2026-11-25 22:15:01", "heart_rate_bpm": 136,
         "lat_deg": 0, "lon_deg": 12, "speed_mps": 0, "altitude_m": -5},
        {"timestamp": "2026-11-25 22:15:03", "heart_rate_bpm": 140, "speed_mps": 4, "power_w": 240},
    ]}
    mock_mcp.enrichment.update({"get_activity": detail, "get_activity_splits": splits, FIT_TOOL: fit})
    second = sync()
    assert (second["status"], second["created"], second["updated"]) == ("succeeded", 0, 1)
    assert any(
        method == "tools/call" and params == {"name": FIT_TOOL, "arguments": {"activity_id": 5991, "include_records": True}}
        for method, params, _ in mock_mcp.calls
    )
    db.expire_all()
    activity = db.get(Activity, activity_id)
    assert activity.started_at.isoformat() == "2026-11-25T22:15:00"
    assert activity.tz_offset_min == 540
    link = db.execute(select(ActivitySource)).scalar_one()
    assert link.source_record_id == "5991"
    assert link.raw_payload["summary"] == row
    assert link.raw_payload["detail"] == detail
    assert link.raw_payload["splits"] == splits
    assert link.raw_payload["fit_records"] == fit["records"]
    db.rollback()

    detail_out = client.get(activity_url).json()
    assert {key: detail_out[key] for key in (
        "avg_pace_s_per_km", "best_pace_s_per_km", "moving_duration_s", "max_hr", "avg_cadence_spm",
        "avg_power_w", "avg_stride_m", "training_load", "training_load_source", "elevation_gain_m",
    )} == {
        "avg_pace_s_per_km": 360, "best_pace_s_per_km": 200, "moving_duration_s": 1700, "max_hr": 179,
        "avg_cadence_spm": 172, "avg_power_w": 248, "avg_stride_m": 1.12, "training_load": 0,
        "training_load_source": "garmin_mcp", "elevation_gain_m": 42,
    }
    lap = client.get(f"{activity_url}/laps").json()["items"][0]
    assert [lap[key] for key in ("lap_index", "duration_s", "avg_pace_s_per_km", "avg_power_w", "elevation_gain_m")] == [1, 348, 400, 0, 0]
    streams = client.get(f"{activity_url}/streams?type=pace").json()
    assert [(point["t"], point["v"]) for point in streams["points"]] == [(3, 250)]
    gps = client.get(f"{activity_url}/streams?type=gps").json()["points"]
    assert [(point["t"], point["lat"], point["lon"]) for point in gps] == [(1, 0, 12)]

    third = sync()
    assert (third["created"], third["updated"], third["skipped_duplicate"]) == (0, 0, 2)
    mock_mcp.enrichment.update({"get_activity": None, "get_activity_splits": None, FIT_TOOL: None})
    row["duration_seconds"] = 1810
    assert sync()["status"] == "partial"
    assert client.get(activity_url).json()["started_at"] == detail_out["started_at"]
    assert client.get(activity_url).json()["max_hr"] == 179
    assert client.get(f"{activity_url}/laps").json()["items"] == [lap]
    assert client.get(f"{activity_url}/streams?type=pace").json() == streams

    mcp_calls = len(mock_mcp.calls)
    registry = get_tool_registry()
    owner = UserContext(user_id=seeded_user.id)
    query = registry.execute("activities_query", owner, activity_type="running")
    answer = registry.execute("activity_detail", owner, activity_id=activity_id)
    assert query.ok and query.data["items"][0]["sources"] == ["garmin_mcp"]
    assert answer.ok and answer.data["meta"]["data_source"] == "database"
    assert answer.data["training_load_source"] == "garmin_mcp"
    assert answer.data["training_load"] == 0 and answer.data["laps"][0]["avg_power_w"] == 0
    assert len(mock_mcp.calls) == mcp_calls
    assert set(built_endpoints) == {DEFAULT_ENDPOINT}
