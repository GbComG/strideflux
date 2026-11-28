"""COROS health text parsers: offline verification against archived real captures.

Covers the CN 34-tool MCP inventory observed on 2026-11-26:
``querySleepOverview`` (text report), ``querySleepHrv`` (text report),
``queryFitnessAssessmentOverview`` (text snapshot without a date).

The archive lives outside Git; tests skip when the directory variable is absent.
"""
from __future__ import annotations

import json
import os
from datetime import date
from hashlib import sha256
from pathlib import Path

import pytest
from sqlalchemy import select

from app.adapters.base import AdapterError
from app.adapters.coros_fitness import parse_fitness_response
from app.adapters.coros_hrv import HRV_AVG, HRV_STATUS, parse_hrv_response
from app.adapters.coros_sleep import parse_sleep_response
from app.models.metric import DailyHealth
from app.repository import sync as sync_repo
from app.repository.vendor_metrics import list_vendor_metrics
from app.services.vendor_health import persist_health

AUDITS = {
    "querySleepOverview": "028467846b894b889e9428d84e14b59f",
    "querySleepHrv": "f2c9a27c3ee34c419d1acc0a67ce7e89",
    "queryFitnessAssessmentOverview": "a5ae8711d3a546aaa40b4b2ab628431e",
    "sleep_call_sha256": "b7e18c9d778ed2addae7320f284633088b9cacc5edd4b153d259521585354767",
    "hrv_call_sha256": "bbe0094d7629cb3bce42b7257152cbbe951ed3ddd39b587118e7d64067981138",
    "fitness_call_sha256": "13c73285378ed4acea8cf226c6d158cc7342019ad8fe61cce071bd91938fa707",
}
SINCE, UNTIL = date(2026, 9, 22), date(2026, 9, 27)


def _evidence() -> Path:
    raw = os.environ.get("RUNNERDATA_STAGE_A_EVIDENCE_DIR")
    if not raw:
        pytest.skip("RUNNERDATA_STAGE_A_EVIDENCE_DIR 未设置：跳过真实归档校验")
    root = Path(raw)
    if any(not (root / f"{audit}-4.bin").exists() for audit in
           ("028467846b894b889e9428d84e14b59f", "f2c9a27c3ee34c419d1acc0a67ce7e89",
            "a5ae8711d3a546aaa40b4b2ab628431e")):
        pytest.skip(f"证据目录缺少 COROS 健康抓取：{root}")
    return root


def _body(root: Path, tool: str) -> dict:
    audit = AUDITS[tool]
    raw = (root / f"{audit}-4.bin").read_bytes()
    report = json.loads((root / f"{audit}-report.json").read_text(encoding="utf-8"))
    assert report["approval_consumed"] is True and report["state"] == "review_required"
    assert sha256(raw).hexdigest() == report["exchanges"][3]["response_raw_sha256"]
    assert report["exchanges"][3]["response_raw_sha256"] == AUDITS[
        {"querySleepOverview": "sleep_call_sha256", "querySleepHrv": "hrv_call_sha256",
         "queryFitnessAssessmentOverview": "fitness_call_sha256"}[tool]
    ]
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        lines = [line[5:].lstrip(" ") for line in raw.decode("utf-8").splitlines()
                 if line.startswith("data:")]
        return json.loads("\n".join(lines))


@pytest.mark.private_replay
def test_real_sleep_capture_parses_to_daily_sleep_metrics():
    root = _evidence()
    groups = parse_sleep_response(_body(root, "querySleepOverview"), SINCE, UNTIL)
    days = {group[0].local_date for group in groups}
    assert days == {date(2026, 9, 22), date(2026, 9, 23), date(2026, 9, 24),
                    date(2026, 9, 25), date(2026, 9, 26), date(2026, 9, 27)}
    by_day = {group[0].local_date: {item.metric_code: item for item in group} for group in groups}
    first = by_day[date(2026, 9, 22)]
    assert first["sleep.score"].value_num == 91
    assert first["sleep.main_duration"].value_num == 9 * 3600 + 3 * 60  # "9h 3min"
    assert first["sleep.awake_duration"].value_num == 13 * 60
    assert first["sleep.deep_ratio"].value_num == 20


@pytest.mark.private_replay
def test_real_hrv_capture_parses_assessment_days():
    root = _evidence()
    groups = parse_hrv_response(_body(root, "querySleepHrv"), SINCE, UNTIL)
    by_day = {group[0].local_date: {item.metric_code: item for item in group} for group in groups}
    assert set(by_day) == {date(2026, 9, 22), date(2026, 9, 23), date(2026, 9, 25),
                           date(2026, 9, 26), date(2026, 9, 27)}  # 09-24 无评估行
    latest = by_day[date(2026, 9, 27)]
    assert latest[HRV_AVG].value_num == 128.0
    assert latest[HRV_AVG].unit == "ms"
    assert latest[HRV_STATUS].value_text == "Above normal"
    assert latest[HRV_AVG].raw_ref["normal_range_ms"] == [99.0, 123.0]
    assert latest[HRV_AVG].raw_ref["baseline_ms"] == 111.0
    assert latest[HRV_AVG].raw_ref["timeseries_samples"] > 0
    first = by_day[date(2026, 9, 22)]
    assert first[HRV_AVG].value_num == 108.0
    assert first[HRV_STATUS].value_text == "Normal"


@pytest.mark.private_replay
def test_real_fitness_capture_is_snapshot_without_date():
    root = _evidence()
    snapshot = parse_fitness_response(_body(root, "queryFitnessAssessmentOverview"))
    assert snapshot.vo2max == 68
    assert snapshot.running_level == 93
    assert snapshot.threshold_pace_s_per_km == 230.0  # 3:50 /km
    assert snapshot.predictions_s == {"5k": 1097, "10k": 2262,
                                      "half_marathon": 1 * 3600 + 23 * 60 + 11,
                                      "marathon": 2 * 3600 + 52 * 60 + 27}
    assert snapshot.as_dict()["local_date"] is None
    assert snapshot.as_dict()["date_verified"] is False


def test_hrv_parser_rejects_out_of_window_day():
    text = ('"Sleep HRV — 2026-09-01 to 2026-09-02\\n'
            'HRV Assessment — Last 6 days\\n2026-09-30:\\n  HRV Avg: 100 ms — Normal\\n"')
    body = {"result": {"content": [{"type": "text", "text": text}], "isError": False}}
    with pytest.raises(AdapterError) as exc:
        parse_hrv_response(body, SINCE, UNTIL)
    assert exc.value.code == "HEALTH_DATE_MISMATCH"


def test_fitness_parser_rejects_unknown_field():
    text = '"Fitness Assessment Overview\\nVO2max: 68\\nMystery Metric: 7\\n"'
    body = {"result": {"content": [{"type": "text", "text": text}], "isError": False}}
    with pytest.raises(AdapterError) as exc:
        parse_fitness_response(body)
    assert exc.value.code == "HEALTH_SHAPE_UNVERIFIED"


@pytest.mark.private_replay
def test_real_coros_health_persists_and_projects_daily_health(db, seeded_user):
    root = _evidence()
    source = sync_repo.create_data_source(
        seeded_user.id, db, source_type="coros_mcp", name="COROS Stage A health",
        config_json={}, is_enabled=1,
    )
    db.commit()
    from app.services.vendor_health import HealthFetch

    fetch = HealthFetch(
        observations=(parse_sleep_response(_body(root, "querySleepOverview"), SINCE, UNTIL)
                      + parse_hrv_response(_body(root, "querySleepHrv"), SINCE, UNTIL)),
        issues={"queryFitnessAssessmentOverview": "HEALTH_SNAPSHOT_DATE_UNVERIFIED"},
        snapshots={"queryFitnessAssessmentOverview":
                   parse_fitness_response(_body(root, "queryFitnessAssessmentOverview")).as_dict()},
    )
    counts = persist_health(seeded_user.id, db, "coros_mcp", source.id, fetch)
    db.commit()
    assert counts["created"] > 0 and counts["rejected"] == 0

    hrv_rows = list(list_vendor_metrics(seeded_user.id, db, source_type="coros_mcp",
                                        metric_codes=(HRV_AVG,), start_date=SINCE, end_date=UNTIL))
    assert {row.local_date for row in hrv_rows} == {
        date(2026, 9, 22), date(2026, 9, 23), date(2026, 9, 25), date(2026, 9, 26), date(2026, 9, 27)}
    latest = next(row for row in hrv_rows if row.local_date == date(2026, 9, 27))
    assert float(latest.value_num) == 128.0 and latest.unit == "ms"

    health = db.scalars(select(DailyHealth).where(
        DailyHealth.user_id == seeded_user.id,
        DailyHealth.source_type == "coros_mcp",
        DailyHealth.local_date == date(2026, 9, 22),
    )).one()
    assert health.sleep_score == 91
    # 既有映射取 "Main Sleep (asleep)"（9h 3min）；文本里的 "Daily Sleep (incl. naps)" 9h 47min
    # 目前不进入 daily_health.sleep_total_s —— 口径差异已在验收报告中记录。
    assert health.sleep_total_s == 9 * 3600 + 3 * 60
    assert health.hrv_status is None or isinstance(health.hrv_status, str)

    # 幂等：同一抓取再写一次不新增
    again = persist_health(seeded_user.id, db, "coros_mcp", source.id, fetch)
    db.commit()
    assert again["created"] == 0 and again["duplicate"] > 0
