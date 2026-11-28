"""Replay the owner-approved Garmin G5–G8 health captures through production code.

Chain: archived HTTP/SSE bytes -> Garmin adapter fetch_health (pins + per-tool
isolation) -> parse into VendorMetricInput -> vendor_health.persist_health ->
vendor_metrics + daily_health -> API (/analysis/recovery, /analysis/body-battery)
-> Agent tool (vendor_health).

No network, no credentials. Evidence lives outside Git; the test skips when absent.
"""
from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

import pytest
from sqlalchemy import select

from app.adapters import coros_mcp_client as transport
from app.adapters import garmin_health
from app.adapters.base import AdapterError
from app.core.context import UserContext
from app.models.metric import DailyHealth, VendorMetric
from app.repository import sync as sync_repo
from app.repository.vendor_metrics import list_vendor_metrics
from app.services import source_adapter
from app.services.sync import SyncRequest, SyncService
from app.services.vendor_health import BATTERY_CODES, HRV_AVG, LTHR, LT_PACE
from app.tools.professional import _vendor_health

CAPTURES = {
    "get_sleep_data": ("33dcf24f9fca4a1c93519c54c796a2c2", {"date": "2026-10-06"}),
    "get_hrv_data": ("28ef7ee7e8ba4749982cdb93c18b292b",
                     {"date": "2026-10-06", "return_timeseries": True}),
    "get_lactate_threshold": ("057ccd902a664261bc74a1eba409c1fe", {}),
    "get_body_battery": ("cc332678b804418a8d2136b07fc4ef49",
                         {"start_date": "2026-10-06", "end_date": "2026-10-06"}),
}
DAY = date(2026, 10, 6)
THRESHOLD_DAY = date(2026, 11, 6)


def _evidence() -> Path:
    raw = os.environ.get("RUNNERDATA_STAGE_A_EVIDENCE_DIR")
    if not raw:
        pytest.skip("RUNNERDATA_STAGE_A_EVIDENCE_DIR 未设置：跳过真实健康归档重放")
    root = Path(raw)
    if any(not (root / f"{audit}-4.bin").exists() for audit, _ in CAPTURES.values()):
        pytest.skip(f"证据目录缺少 G5–G8 抓取：{root}")
    return root


def _sse(raw: bytes) -> dict:
    data: list[str] = []
    for line in raw.decode("utf-8").splitlines():
        if line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
        elif data and not line.strip():
            break
    return json.loads("\n".join(data))


def _load(root: Path) -> tuple[dict, list[dict]]:
    """Verify every capture and return (tool -> payload, tools/list inventory)."""
    payloads: dict[str, dict] = {}
    tools: list[dict] | None = None
    for tool, (audit, arguments) in CAPTURES.items():
        report = json.loads((root / f"{audit}-report.json").read_text(encoding="utf-8"))
        assert report["tool"] == tool
        assert report["request_arguments"] == arguments
        assert report["state"] == "review_required" and report["approval_consumed"] is True
        assert report["approved_full_tool_sha256"] == report["observed_full_tool_sha256"]
        for exchange in report["exchanges"]:
            raw = (root / f"{audit}-{exchange['sequence']}.bin").read_bytes()
            assert sha256(raw).hexdigest() == exchange["response_raw_sha256"], (tool, exchange["sequence"])
        call = _sse((root / f"{audit}-4.bin").read_bytes())
        assert call["result"]["isError"] is False
        payloads[tool] = json.loads(call["result"]["content"][0]["text"])
        inventory = _sse((root / f"{audit}-3.bin").read_bytes())
        assert len(inventory["result"]["tools"]) == 157
        descriptor, = (item for item in inventory["result"]["tools"] if item["name"] == tool)
        from app.adapters import garmin_contract
        assert garmin_contract.fingerprint_tool(descriptor) == report["normalized_schema_sha256"]
        assert garmin_health.TOOL_PINS[tool] == report["normalized_schema_sha256"]
        tools = inventory["result"]["tools"]
    return payloads, tools or []


class _ReplaySession:
    """Serve archived tools/call bodies; unknown (tool, arguments) pairs fail closed."""

    def __init__(self, payloads: dict[str, dict], tools: list[dict]) -> None:
        self._bodies = {tool: self._envelope(payload)
                        for tool, payload in payloads.items()}
        self._tools = tools
        self.calls: list[tuple[str, dict]] = []

    @staticmethod
    def _envelope(payload) -> dict:
        return {"jsonrpc": "2.0", "id": 1, "result": {
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
            "isError": False}}

    def tools_list(self) -> tuple[list[dict], list[str]]:
        return list(self._tools), []

    def call_tool(self, name: str, arguments: dict | None = None, *, guard=None):
        if guard is not None:
            guard()
        arguments = dict(arguments or {})
        if name not in self._bodies:
            raise AdapterError("归档中未包含该工具", code="REPLAY_TOOL_NOT_CAPTURED")
        expected = CAPTURES[name][1]
        if {k: str(v) for k, v in arguments.items()} != {k: str(v) for k, v in expected.items()}:
            # 同工具但日期不同（如 latest 同步按今天取睡眠）：归档里没有该日响应。
            raise AdapterError("归档中未包含该参数的抓取", code="REPLAY_TOOL_NOT_CAPTURED")
        self.calls.append((name, arguments))
        meta = transport.HttpMeta(status=200, content_type="application/json",
                                  session_id="archived-session")
        return self._bodies[name], meta


def _setup(db, seeded_user, payloads, tools):
    source = sync_repo.create_data_source(
        seeded_user.id, db, source_type="garmin_mcp", name="Garmin health replay",
        implementation="Taxuspt/garmin_mcp",
        config_json={"endpoint": "http://127.0.0.1:8771/mcp", "page_size": 1, "max_pages": 1},
        is_enabled=1,
    )
    db.commit()
    adapter = source_adapter.build_adapter(source)
    adapter.set_timezone("Asia/Shanghai")
    replay = _ReplaySession(payloads, tools)
    adapter._session = replay  # noqa: SLF001 - archived-transport seam
    return source, adapter, replay


def _metrics(db, user_id, code=None):
    stmt = select(VendorMetric).where(
        VendorMetric.user_id == user_id,
        VendorMetric.source_type == "garmin_mcp",
        VendorMetric.local_date >= date(2026, 10, 1),
        VendorMetric.local_date <= date(2026, 12, 31),
    )
    if code is not None:
        stmt = stmt.where(VendorMetric.metric_code == code)
    return list(db.scalars(stmt).all())


@pytest.mark.private_replay
def test_garmin_health_replay_closure(db, seeded_user, client):
    root = _evidence()
    payloads, tools = _load(root)
    source, adapter, replay = _setup(db, seeded_user, payloads, tools)

    tz8 = timezone(timedelta(hours=8))
    day_start = datetime(2026, 10, 6, 0, 0, tzinfo=tz8)
    run1 = SyncService().run_sync(
        seeded_user.id, db,
        SyncRequest(data_source_id=source.id, trigger_type="manual", scope="health",
                    since=day_start, until=day_start),
        adapter=adapter,
    )
    db.expire_all()
    assert run1.fetched == 0  # 健康同步不产生活动记录
    # 睡眠/HRV/Body Battery 成功；窗口化乳酸阈路径没有对应归档 → 如实 issue，不伪造
    assert run1.status == "partial"
    issues = sync_repo.get_sync_job(seeded_user.id, db, run1.job_id).checkpoint["health"]["issues"]
    assert issues["get_lactate_threshold"] == "REPLAY_TOOL_NOT_CAPTURED"
    assert "get_recovery_time_remaining" in issues

    # 生产映射本身拒绝把 2026-11-06 的快照强行归入 2026-10-06 窗口
    with pytest.raises(AdapterError) as denied:
        garmin_health._latest_threshold(payloads["get_lactate_threshold"], DAY, lambda value: None)
    assert denied.value.code == "HEALTH_DATE_MISMATCH"

    rows = {row.metric_code: row for row in _metrics(db, seeded_user.id)}
    assert float(rows["sleep.main_duration"].value_num) == 34560.0
    # 睡眠窗口按 GMT 毫秒时间戳落库（本地 23:31:24+08 / 09:45:24+08 = 15:31:24Z / 01:45:24Z）
    assert rows["sleep.main_duration"].period_start == datetime(2026, 10, 5, 15, 31, 24)
    assert rows["sleep.main_duration"].period_end == datetime(2026, 10, 6, 1, 45, 24)
    assert float(rows["sleep.deep_duration"].value_num) == 7800
    assert float(rows["sleep.light_duration"].value_num) == 17340
    assert float(rows["sleep.rem_duration"].value_num) == 9420
    assert float(rows["sleep.awake_duration"].value_num) == 2280
    assert float(rows["sleep.score"].value_num) == 86
    assert float(rows["heart.resting"].value_num) == 39
    assert float(rows[HRV_AVG].value_num) == 127.0 and rows[HRV_AVG].unit == "ms"
    assert rows["hrv.sleep_status"].value_text == "UNBALANCED"
    assert float(rows[BATTERY_CODES[1]].value_num) == 50.0   # charged
    assert float(rows[BATTERY_CODES[2]].value_num) == 60.0   # drained
    # 厂商给的是定性档位 "HIGH"，不是数值；原有 schema 为数值列 → 不写入、不伪造
    assert BATTERY_CODES[0] not in rows

    health = db.scalars(select(DailyHealth).where(
        DailyHealth.user_id == seeded_user.id, DailyHealth.source_type == "garmin_mcp",
        DailyHealth.local_date == DAY)).one()
    assert (health.sleep_score, health.sleep_total_s) == (86, 34560)
    assert (health.sleep_deep_s, health.sleep_shallow_s, health.sleep_rem_s) == (7800, 17340, 9420)
    assert health.sleep_awake_s == 2280
    assert health.resting_hr == 39
    assert health.hrv_status == "UNBALANCED"

    # API 回读（真实 daily_health 投影，按来源隔离）
    recovery = client.get("/api/v1/analysis/recovery", params={"range": "90d"})
    assert recovery.status_code == 200, recovery.text
    body = recovery.json()
    observation = next(item for item in body["observations"]
                       if item["source_type"] == "garmin_mcp" and item["local_date"] == "2026-10-06")
    assert observation["sleep_total_s"] == 34560
    assert observation["hrv_nightly_ms"] == 127
    assert observation["hrv_status"] == "UNBALANCED"

    battery = client.get("/api/v1/analysis/body-battery",
                         params={"start_date": "2026-10-06", "end_date": "2026-10-06"})
    assert battery.status_code == 200, battery.text
    battery_items = {(item["metric_code"], item["value"]) for item in battery.json()["items"]}
    assert ("garmin.body_battery.charged", 50.0) in battery_items
    assert ("garmin.body_battery.drained", 60.0) in battery_items
    # 定性档位 "HIGH" 未落库 → API 不会给出 level 数值（不伪造）
    assert all(code != BATTERY_CODES[0] for code, _ in battery_items)

    # Agent 只读工具读同一份库
    agent = _vendor_health(UserContext(user_id=seeded_user.id), max_items=14, range="90d")
    agent_row = next(item for item in agent["observations"]
                     if item["source_type"] == "garmin_mcp" and item["local_date"] == "2026-10-06")
    assert agent_row["sleep_total_s"] == 34560 and agent_row["hrv_nightly_ms"] == 127

    # 幂等：同一窗口重跑只产生 duplicate，不新增记录
    before = len(_metrics(db, seeded_user.id))
    run1b = SyncService().run_sync(
        seeded_user.id, db,
        SyncRequest(data_source_id=source.id, trigger_type="manual", scope="health",
                    since=day_start, until=day_start),
        adapter=adapter,
    )
    db.expire_all()
    job_checkpoint = sync_repo.get_sync_job(seeded_user.id, db, run1b.job_id).checkpoint["health"]
    assert job_checkpoint["created"] == 0 and job_checkpoint["duplicate"] > 0
    assert len(_metrics(db, seeded_user.id)) == before

    # 第二段：latest 同步（无显式窗口）→ 乳酸阈快照按真实 speed_hr_date 归属
    run2 = SyncService().run_sync(
        seeded_user.id, db,
        SyncRequest(data_source_id=source.id, trigger_type="manual", scope="health"),
        adapter=adapter,
    )
    db.expire_all()
    assert run2.status == "partial"  # 其余工具在该窗口无归档 → 如实 issue
    threshold_rows = {row.metric_code: row for row in _metrics(db, seeded_user.id)
                      if row.metric_code in {LTHR, LT_PACE}}
    assert float(threshold_rows[LTHR].value_num) == 178.0 and threshold_rows[LTHR].unit == "bpm"
    assert threshold_rows[LTHR].local_date == THRESHOLD_DAY
    assert threshold_rows[LTHR].measured_at == datetime(2026, 11, 6, 4, 36, 10)
    assert float(threshold_rows[LT_PACE].value_num) == round(1000 / 4.5555428, 3)
    assert threshold_rows[LT_PACE].unit == "s_per_km"
    # 快照没有被强行归入 2026-10-06
    assert threshold_rows[LTHR].local_date != DAY

    # 第一段数据没有被第二段的失败清空
    assert len(_metrics(db, seeded_user.id, HRV_AVG)) == 1

    # Agent 阈值投影
    agent2 = _vendor_health(UserContext(user_id=seeded_user.id), max_items=14, range="90d")
    assert any(item["value"] == 178 for item in agent2["threshold_hr"])
    assert any(abs(item["value"] - round(1000 / 4.5555428, 3)) < 1e-6 for item in agent2["threshold_pace"])

    if results_path := os.environ.get("RUNNERDATA_GARMIN_HEALTH_RESULTS"):
        Path(results_path).write_text(json.dumps({
            "mode": "archived real Garmin HTTP/SSE bytes; no network, no credentials",
            "captures": {tool: {"audit_id": audit, "arguments": args}
                         for tool, (audit, args) in CAPTURES.items()},
            "run1": {"status": run1.status, "error_code": run1.error_code},
            "run2": {"status": run2.status, "error_code": run2.error_code},
            "sleep": {"total_s": 34560, "deep_s": 7800, "light_s": 17340, "rem_s": 9420,
                      "awake_s": 2280, "score": 86, "resting_hr": 39,
                      "period_start": "2026-10-05T23:31:24", "period_end": "2026-10-06T09:45:24"},
            "hrv": {"nightly_ms": 127, "status": "UNBALANCED", "readings": 117},
            "threshold": {"lthr_bpm": 178, "speed_mps": 4.5555428,
                          "pace_s_per_km": round(1000 / 4.5555428, 3),
                          "speed_hr_date": "2026-11-06T12:36:10.802",
                          "local_date": THRESHOLD_DAY.isoformat(),
                          "measured_at_utc": "2026-11-06T04:36:10"},
            "body_battery": {"charged": 50, "drained": 60, "level_text": "HIGH",
                             "level_persisted": False},
            "idempotent_replay": {"created": 0, "duplicate_gt_zero": True},
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
