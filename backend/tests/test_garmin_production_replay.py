"""Replay the owner-approved Garmin captures (G1/G2/G3) through production code.

Chain: archived HTTP/SSE bytes -> Garmin adapter parse -> Normalization ->
enrichment (detail + splits) -> SyncService (idempotency/savepoints) -> SQLite ->
API -> Agent tool.

No network, no credentials, no live MCP session. Evidence lives outside Git and the
test skips when it is absent.
"""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

import pytest
from sqlalchemy import select, text

from app.adapters import coros_mcp_client as transport
from app.adapters import garmin_contract
from app.adapters.base import AdapterError
from app.core.context import UserContext
from app.models.activity import Activity, ActivityLap, ActivitySource
from app.repository import sync as sync_repo
from app.services import source_adapter
from app.services.sync import SyncRequest, SyncService
from app.tools.builtin import _activity_detail

# audit_id -> (tool, approved arguments)
CAPTURES = {
    "0163e2a148ea48a993869d5a32e170f7": (
        "get_activities_by_date",
        {"start_date": "2026-10-06", "end_date": "2026-10-06",
         "page": 0, "page_size": 1, "activity_type": "running"},
    ),
    "e183bce4c4694b399e284abe8155314b": ("get_activity", {"activity_id": 647588180}),
    "b3d2d8be0a1a4640a30bcf9a5d66d517": ("get_activity_splits", {"activity_id": 647588180}),
}
ACTIVITY_ID = 647588180


def _evidence() -> Path:
    raw = os.environ.get("RUNNERDATA_GARMIN_REPLAY_EVIDENCE")
    if not raw:
        pytest.skip("RUNNERDATA_GARMIN_REPLAY_EVIDENCE 未设置：跳过真实归档重放")
    root = Path(raw)
    if any(not (root / f"{audit}-4.bin").exists() for audit in CAPTURES):
        pytest.skip(f"证据目录缺少 Stage A 抓取：{root}")
    return root


def _sse_envelope(raw: bytes) -> dict:
    data_lines: list[str] = []
    for line in raw.decode("utf-8").splitlines():
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
        elif data_lines and not line.strip():
            break
    assert data_lines, "capture has no SSE data event"
    return json.loads("\n".join(data_lines))


def _verify_captures(root: Path) -> tuple[dict, dict[str, dict]]:
    reports: dict[str, dict] = {}
    envelopes: dict[str, dict] = {}
    for audit, (tool, arguments) in CAPTURES.items():
        report = json.loads((root / f"{audit}-report.json").read_text(encoding="utf-8"))
        assert report["tool"] == tool
        assert report["request_arguments"] == arguments
        assert report["state"] == "review_required" and report["approval_consumed"] is True
        assert report["approved_full_tool_sha256"] == report["observed_full_tool_sha256"]
        assert report["normalized_schema_sha256"] == report["approved_normalized_schema_sha256"]
        for exchange in report["exchanges"]:
            raw = (root / f"{audit}-{exchange['sequence']}.bin").read_bytes()
            assert sha256(raw).hexdigest() == exchange["response_raw_sha256"], (tool, exchange["sequence"])
        call = _sse_envelope((root / f"{audit}-4.bin").read_bytes())
        inventory = _sse_envelope((root / f"{audit}-3.bin").read_bytes())
        assert call["result"]["isError"] is False
        assert len(inventory["result"]["tools"]) == 157
        descriptor, = (t for t in inventory["result"]["tools"] if t["name"] == tool)
        assert garmin_contract.fingerprint_tool(descriptor) == report["normalized_schema_sha256"]
        reports[tool] = report
        envelopes[tool] = call
    return reports, envelopes


class _ReplaySession:
    """Stand-in for GarminSession over archived bytes (no network, no credentials)."""

    def __init__(self, envelopes: dict[str, dict], tools: list[dict]) -> None:
        self._envelopes = envelopes
        self._tools = tools
        self.calls: list[tuple[str, dict]] = []

    def tools_list(self) -> tuple[list[dict], list[str]]:
        return list(self._tools), []

    def call_tool(self, name: str, arguments: dict | None = None, *, guard=None):
        if guard is not None:
            guard()
        if name not in self._envelopes:
            # FIT 本批未授权：重放不得凭空构造响应。
            raise AdapterError("归档中未包含该工具的抓取", code="REPLAY_TOOL_NOT_CAPTURED")
        self.calls.append((name, dict(arguments or {})))
        meta = transport.HttpMeta(status=200, content_type="text/event-stream",
                                  session_id="archived-session")
        return self._envelopes[name], meta


@pytest.mark.private_replay
def test_real_garmin_stage_a_captures_through_production_chain(client, db, seeded_user):
    root = _evidence()
    reports, envelopes = _verify_captures(root)
    first_audit = next(iter(CAPTURES))
    tools = _sse_envelope((root / f"{first_audit}-3.bin").read_bytes())["result"]["tools"]

    source = sync_repo.create_data_source(
        seeded_user.id, db, source_type="garmin_mcp", name="Garmin Stage A replay",
        implementation="Taxuspt/garmin_mcp",
        config_json={"endpoint": "http://127.0.0.1:8771/mcp", "page_size": 1, "max_pages": 1},
        is_enabled=1,
    )
    db.commit()
    adapter = source_adapter.build_adapter(source)
    adapter.set_timezone("Asia/Shanghai")
    replay = _ReplaySession(envelopes, tools)
    adapter._session = replay  # noqa: SLF001 - archived-transport seam

    tz8 = timezone(timedelta(hours=8))
    request = SyncRequest(
        data_source_id=source.id, trigger_type="manual",
        since=datetime(2026, 10, 6, 0, 0, tzinfo=tz8),
        until=datetime(2026, 10, 6, 23, 59, 59, tzinfo=tz8),
        include_training_metrics=False,  # T10 不在本批审批范围
    )
    first = SyncService().run_sync(seeded_user.id, db, request, adapter=adapter)
    db.expire_all()

    assert (first.fetched, first.created, first.skipped_invalid, first.failed_records) == (1, 1, 0, 0)
    assert first.status == "partial" and first.truncated is True

    # 取数请求与审批参数一致（生产同步不发送 activity_type）
    list_calls = [call for call in replay.calls if call[0] == "get_activities_by_date"]
    assert list_calls == [("get_activities_by_date", {
        "start_date": "2026-10-06", "end_date": "2026-10-06", "page": 0, "page_size": 1,
    })]
    assert [call for call in replay.calls if call[0] != "get_activities_by_date"] == [
        ("get_activity", {"activity_id": ACTIVITY_ID}),
        ("get_activity_splits", {"activity_id": ACTIVITY_ID}),
    ]

    activity = db.scalars(select(Activity)).one()
    source_row = db.scalars(select(ActivitySource)).one()
    activity_id, payload_hash = activity.id, source_row.payload_hash

    # 摘要 + 详情两层字段
    assert (activity.activity_type, activity.distance_m, activity.duration_s) == ("running", 4280.0, 1367)
    assert (activity.avg_hr, activity.max_hr, activity.calories) == (151, 190, 268)
    assert activity.moving_duration_s == 937
    assert round(float(activity.best_pace_s_per_km), 2) == round(1000 / 6.242, 2)
    assert activity.started_at == datetime(2026, 10, 6, 8, 52, 40)
    assert activity.tz_offset_min == 480
    assert source_row.source_record_id == str(ACTIVITY_ID)
    assert len(payload_hash) == 64

    raw_payload = source_row.raw_payload or {}
    assert raw_payload["_runnerdata"]["detail_time_verified"] is True
    assert "detail" in raw_payload and "splits" in raw_payload
    extras = activity.raw_extras or {}
    metrics = extras["garmin_metrics"]
    # 详情指标按既有设计存放在 raw_extras.garmin_metrics，再由 API/Agent 投影
    assert metrics["aerobic_te"] == 3.0
    assert round(metrics["anaerobic_te"], 3) == 2.8
    assert metrics["avg_cadence_spm"] == 112
    assert metrics["avg_power_w"] == 220.0
    assert round(metrics["avg_stride_m"], 4) == 1.5136
    assert round(metrics["training_load"], 3) == round(130.70411682128906, 3)

    # 14 圈全部入库，字段与 splits 抓取一致
    laps = db.scalars(select(ActivityLap).order_by(ActivityLap.lap_index)).all()
    assert len(laps) == 14
    first_lap = laps[0]
    assert first_lap.lap_index == 1
    assert float(first_lap.distance_m) == 400.0
    assert first_lap.duration_s == 83
    assert (first_lap.avg_hr, first_lap.max_hr) == (140, 187)
    assert round(float(first_lap.avg_pace_s_per_km), 2) == round(1000 / 4.821, 2)
    lap_metrics = (activity.raw_extras or {}).get("garmin_lap_metrics") or {}
    assert lap_metrics["1"]["avg_cadence_spm"] == 155.0625
    assert lap_metrics["1"]["avg_power_w"] == 308.0

    # API 回读
    detail = client.get(f"/api/v1/activities/{activity_id}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["activity_type"] == "running"
    assert (body["distance_m"], body["duration_s"], body["moving_duration_s"]) == (4280.0, 1367, 937)
    assert (body["avg_hr"], body["max_hr"], body["calories"]) == (151, 190, 268)
    assert body["avg_cadence_spm"] == 112
    assert body["training_load_source"] == "garmin_mcp"
    assert round(body["moving_avg_pace_s_per_km"], 2) == round(937 * 1000 / 4280, 2)
    assert body["started_at"].startswith("2026-10-06T08:52:40")

    laps_response = client.get(f"/api/v1/activities/{activity_id}/laps")
    assert laps_response.status_code == 200, laps_response.text
    laps_body = laps_response.json()
    assert laps_body["groups"] == {}
    assert len(laps_body["items"]) == 14
    assert laps_body["items"][0]["lap_index"] == 1
    assert laps_body["items"][0]["distance_m"] == 400.0

    # Agent 只读工具与 API 同源
    agent = _activity_detail(UserContext(user_id=seeded_user.id), activity_id=activity_id)
    assert agent["id"] == activity_id
    assert agent["moving_duration_s"] == 937
    assert agent["training_load_source"] == "garmin_mcp"
    assert datetime.fromisoformat(agent["started_at"]) == datetime(2026, 10, 6, 8, 52, 40, tzinfo=UTC)
    assert len(agent["laps"]) == 14
    assert agent["laps"][0]["distance_m"] == 400.0
    assert agent["laps"][0]["avg_cadence_spm"] == 155.0625

    # 幂等：重跑不新增、不改版本、不重写字段
    second = SyncService().run_sync(seeded_user.id, db, request, adapter=adapter)
    db.expire_all()
    assert (second.created, second.updated, second.skipped_duplicate) == (0, 0, 1)
    assert db.scalars(select(Activity)).one().id == activity_id
    assert db.scalars(select(ActivitySource)).one().payload_hash == payload_hash
    assert len(db.scalars(select(ActivityLap)).all()) == 14
    assert db.execute(text("PRAGMA integrity_check")).scalar_one() == "ok"

    if results_path := os.environ.get("RUNNERDATA_GARMIN_REPLAY_RESULTS"):
        Path(results_path).write_text(json.dumps({
            "mode": "archived real Garmin HTTP/SSE bytes; no network, no credentials",
            "captures": {tool: {"audit_id": audit, "arguments": args}
                         for audit, (tool, args) in CAPTURES.items()},
            "tool_count": len(tools),
            "normalized_fingerprints": {tool: reports[tool]["normalized_schema_sha256"]
                                        for tool in reports},
            "sync_first": {"fetched": first.fetched, "created": first.created,
                           "status": first.status, "truncated": first.truncated},
            "sync_second": {"created": second.created, "updated": second.updated,
                            "skipped_duplicate": second.skipped_duplicate},
            "activity": {
                "activity_type": activity.activity_type,
                "distance_m": float(activity.distance_m),
                "duration_s": activity.duration_s,
                "moving_duration_s": activity.moving_duration_s,
                "avg_hr": activity.avg_hr,
                "max_hr": activity.max_hr,
                "calories": activity.calories,
                "avg_cadence_spm": metrics["avg_cadence_spm"],
                "avg_power_w": metrics["avg_power_w"],
                "best_pace_s_per_km": float(activity.best_pace_s_per_km),
                "training_load": metrics["training_load"],
                "started_at_utc": activity.started_at.isoformat(),
                "tz_offset_min": activity.tz_offset_min,
                "source_record_id": source_row.source_record_id,
                "payload_hash": payload_hash,
                "detail_time_verified": raw_payload["_runnerdata"]["detail_time_verified"],
            },
            "laps": {"count": len(laps), "first": {
                "lap_index": first_lap.lap_index,
                "distance_m": float(first_lap.distance_m),
                "duration_s": first_lap.duration_s,
                "avg_hr": first_lap.avg_hr,
                "max_hr": first_lap.max_hr,
                "avg_pace_s_per_km": float(first_lap.avg_pace_s_per_km),
                "avg_cadence_spm": lap_metrics["1"]["avg_cadence_spm"],
                "avg_power_w": lap_metrics["1"]["avg_power_w"],
            }},
            "api_detail_matches": True,
            "api_laps_items": len(laps_body["items"]),
            "agent_matches_api": True,
            "integrity_check": "ok",
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
