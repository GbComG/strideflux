"""Replay approved HTTP captures through the production adapter, with no network or OAuth."""
import pytest

from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
import json
import os

from sqlalchemy import select, text

from app.adapters import coros_gate, coros_mcp_client
from app.adapters.coros_records_text import parse_records_response
from app.core.context import UserContext
from app.models.activity import Activity, ActivityLap, ActivitySource
from app.repository import sync as sync_repo
from app.services import source_adapter
from app.services.sync import SyncRequest, SyncService
from app.tools.builtin import _activity_detail

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "evidence/coros-final-acceptance-20261126"
CAPTURES = {
    "querySportRecords": ("641c065bf1a0449bb1cd22b30014daf6", 3639,
                         "e230ddb81f2f5bd8d7fe9e9ea64a4ef8a6f2521e07a714b096862b64e03cf5cb"),
    "getActivityDetail": ("1aa5dec0ba1e4639ae043420363069fe", 588,
                          "bdeb79d792d1c3d8f7ed8d97e0488c7cc03df94e4c1cdb7ad5911aeddce1665d"),
    "queryActivityLapData": ("c529b9701f3947149a5ed790dc110f0f", 7942,
                            "ab11a8596b3389f023acdbb0cd5a3875ba1c4c6e8b5a26ac795316c0cf25aab9"),
}
TARGET = {"labelId": "480563699665371841", "sportType": 103}


@pytest.mark.private_replay
def test_real_coros_captures_through_production_sync(client, db, seeded_user, monkeypatch):
    bodies, scopes, inventory = {}, {}, {}
    for name, (audit_id, size, digest) in CAPTURES.items():
        path = EVIDENCE / "owner-reads" / name / audit_id
        raw = path.with_name(path.name + "-4.bin").read_bytes()
        assert len(raw) == size and sha256(raw).hexdigest() == digest
        bodies[name] = raw
        scope = json.loads(path.with_name(path.name + "-report.json").read_bytes())
        assert scope["approval_consumed"]
        scopes[name] = scope["request_arguments"]
        tools = json.loads(path.with_name(path.name + "-3.bin").read_bytes())["result"]["tools"]
        tool, = (obj for obj in tools if obj["name"] == name)
        assert coros_gate.full_tool_sha256(tool) == scope["approved_full_tool_sha256"]
        assert coros_gate.schema_hash(coros_gate.sanitize_tool(tool)) == scope["approved_normalized_schema_sha256"]
        inventory[name] = tool

    summary = parse_records_response(json.loads(bodies["querySportRecords"]))
    assert summary.ok and len(summary.records) == 10
    assert scopes["getActivityDetail"] == scopes["queryActivityLapData"] == TARGET

    unavailable = {"getActivityDetail", "queryActivityLapData"}
    attempts = []
    records_scope = scopes["querySportRecords"]

    def offline_wire(payload, token, session_id, *, url, timeout=60):
        assert token == "offline-test-token" and url == coros_mcp_client.DEFAULT_MCP_URL
        headers = {"Content-Type": "application/json"}
        method = payload["method"]
        if method == "initialize":
            return 200, b'{"result":{}}', headers
        if method == "notifications/initialized":
            return 202, b"", headers
        if method == "tools/list":
            return 200, json.dumps({"result": {"tools": list(inventory.values())}}).encode(), headers
        assert method == "tools/call"
        name = payload["params"]["name"]
        arguments = payload["params"]["arguments"]
        if name == "querySportRecords":
            # The replay call uses the original bounded date range, so the
            # archived response stays byte-identical; SyncService still
            # admits only the single activity inside the exact UTC window.
            assert arguments == records_scope
        else:
            assert arguments == scopes[name]
        attempts.append(name)
        if name in unavailable:
            return 503, b"{}", headers
        return 200, bodies[name], headers

    # Match the original RPC correlation IDs without rewriting the response bytes.
    invoke = coros_mcp_client._invoke_checked_tool

    def recorded_request_id(token, name, arguments, session_id, *, http):
        return invoke(token, name, arguments, session_id, http=http,
                      request_id=json.loads(bodies[name])["id"])

    monkeypatch.setattr(coros_mcp_client, "_invoke_checked_tool", recorded_request_id)
    monkeypatch.setattr(coros_mcp_client, "_wire_post", offline_wire)
    monkeypatch.setattr(source_adapter.CorosOAuthService, "get_access_token",
                        lambda _self, _user, _source: "offline-test-token")
    source = sync_repo.create_data_source(
        seeded_user.id, db, source_type="coros_mcp", name="COROS replay", is_enabled=1, status="connected")
    db.commit()
    adapter = source_adapter.build_adapter(source)
    adapter.set_timezone("UTC")

    # Replay the original query scope at transport time. The exact timestamp
    # filter, normalization, enrichment, savepoints and API run as in production.
    request_start = datetime.fromisoformat(records_scope["startDate"]).replace(tzinfo=UTC)
    request_end = datetime.fromisoformat(records_scope["endDate"]).replace(tzinfo=UTC)
    fetch = adapter.fetch_page
    fetch_records = adapter.fetch_sport_records

    def replay_filters(*, since, until):
        return fetch_records(since=since, until=until, limit=records_scope["limit"],
                             sport_type_codes=records_scope["sportTypeCodes"])

    monkeypatch.setattr(adapter, "fetch_sport_records", replay_filters)

    def replay_window(cfg, cursor, _since, _until):
        return fetch(cfg, cursor, request_start, request_end)

    monkeypatch.setattr(adapter, "fetch_page", replay_window)
    instant = datetime.fromtimestamp(1790238034, UTC)
    request = SyncRequest(data_source_id=source.id, trigger_type="manual", since=instant, until=instant)

    def run():
        outcome = SyncService().run_sync(seeded_user.id, db, request, adapter=adapter)
        db.expire_all()
        return outcome

    first = run()
    assert (first.fetched, first.created, first.skipped_invalid, first.failed_records) == (10, 1, 9, 0)
    activity, = db.scalars(select(Activity)).all()
    source_row, = db.scalars(select(ActivitySource)).all()
    activity_id, summary_hash = activity.id, source_row.payload_hash
    assert activity.calories == 233 and activity.max_hr is None
    assert activity.is_simulated == 0 and activity.tz_offset_min == 0
    assert activity.started_at == instant.replace(tzinfo=None)
    assert not db.scalars(select(ActivityLap)).all()
    assert source_row.source_record_id == "480563699665371841:103"

    unavailable.remove("getActivityDetail")
    second = run()
    assert (second.created, second.skipped_duplicate, second.failed_records) == (0, 1, 0)
    assert db.get(Activity, activity_id).best_pace_s_per_km == 213
    assert not db.scalars(select(ActivityLap)).all()

    unavailable.clear()
    third = run()
    assert (third.created, third.skipped_duplicate, third.failed_records) == (0, 1, 0)
    activity, = db.scalars(select(Activity)).all()
    source_row, = db.scalars(select(ActivitySource)).all()
    lap, = db.scalars(select(ActivityLap)).all()
    assert (float(lap.distance_m), lap.duration_s, lap.max_hr) == (4000.3, 867, 177)
    assert activity.id == activity_id and source_row.payload_hash == summary_hash
    assert source_row.raw_payload["recordsResponse"] == json.loads(bodies["querySportRecords"])
    assert source_row.raw_payload["detail"] == json.loads(bodies["getActivityDetail"])
    assert source_row.raw_payload["lapResponse"] == json.loads(bodies["queryActivityLapData"])
    assert sum(len(group["laps"]) for group in source_row.raw_payload["lapGroups"]) == 15

    url = f"/api/v1/activities/{activity_id}"
    detail_response = client.get(url)
    laps_response = client.get(url + "/laps")
    assert detail_response.status_code == laps_response.status_code == 200
    details, laps = detail_response.json(), laps_response.json()
    expected = {
        "started_at": "2026-09-24T08:20:34Z", "avg_hr": 169, "max_hr": 177,
        "duration_s": 867, "distance_m": 4000, "avg_pace_s_per_km": 217,
        "best_pace_s_per_km": 213, "moving_avg_pace_s_per_km": 218,
        "calories": 233, "elevation_gain_m": 0, "elevation_loss_m": 0,
        "avg_cadence_spm": 182, "avg_power_w": 275, "avg_stride_m": 1.52,
        "training_load": 83, "aerobic_te": 2.1, "anaerobic_te": 2.9,
        "training_focus": "VO2 Max", "performance": "Best", "is_simulated": False,
    }
    agent = _activity_detail(UserContext(user_id=seeded_user.id), activity_id=activity_id)
    for key, value in expected.items():
        assert details[key] == value, key
        if key == "started_at":
            assert datetime.fromisoformat(agent[key]) == instant
        else:
            assert agent[key] == value, key
    assert laps["groups"] == agent["groups"]
    assert laps["primary_group"] == agent["primary_group"] == "full"
    assert len(laps["items"]) == 1
    assert {key: group["lap_count"] for key, group in laps["groups"].items()} == {"full": 1, "1000m": 4, "400m": 10}
    full = laps["groups"]["full"]["items"][0]
    assert full["duration_s"] == 866.56
    assert full["ground_contact_time_ms"] is full["vertical_oscillation_mm"] is None
    assert "avg_speed_kmh_inferred" not in full

    fourth = run()
    assert (fourth.created, fourth.updated, fourth.skipped_duplicate) == (0, 0, 1)
    assert client.get(url + "/laps").json() == laps
    assert db.execute(text("PRAGMA integrity_check")).scalar_one() == "ok"
    assert attempts == list(CAPTURES) * 4
    assert len(db.scalars(select(Activity)).all()) == len(db.scalars(select(ActivitySource)).all()) == 1
    assert len(db.scalars(select(ActivityLap)).all()) == 1
    if evidence_path := os.environ.get("RUNNERDATA_COROS_REPLAY_RESULTS"):
        result = {
            "mode": "archived real HTTP entity bytes, no network or production credentials",
            "captures": {tool: {"bytes": entry[1], "sha256": entry[2]}
                         for tool, entry in CAPTURES.items()},
            "summary_count": first.fetched,
            "target_source_id": source_row.source_record_id,
            "activities": 1, "sources": 1, "primary_laps": 1, "raw_laps": 15,
            "integrity_check": "ok", "summary_payload_hash": summary_hash,
            "api_detail": {key: details[key] for key in expected},
            "api_groups": {key: group["lap_count"] for key, group in laps["groups"].items()},
            "api_primary_group": laps["primary_group"],
            "agent_matches_api": True,
            "second_sync_duplicate": second.skipped_duplicate,
            "final_sync_duplicate": fourth.skipped_duplicate,
        }
        Path(evidence_path).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                                       encoding="utf-8")
