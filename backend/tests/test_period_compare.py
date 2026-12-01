"""周期对比：差值必须由后端算，且缺数据时不能给出荒谬百分比。"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.models.activity import Activity
from app.services.period_compare import compare_periods


@pytest.fixture()
def two_weeks(db, seeded_user):
    """本周 20 km（2 次），上周 10 km（1 次）；配速/心率都给出，便于断言加权。"""
    base = datetime(2026, 11, 16, 1, 0)          # 周一 09:00 (+08)
    rows = [
        ("2026-11-16 00:00:00", 10000.0, 3000.0, 180.0, 150),   # 上周
        ("2026-11-23 00:00:00", 10000.0, 2700.0, 180.0, 148),   # 本周
        ("2026-11-25 00:00:00", 10000.0, 3000.0, 180.0, 152),   # 本周
    ]
    for started, distance, duration, pace, hr in rows:
        db.add(Activity(user_id=seeded_user.id, activity_type="running",
                        started_at=datetime.fromisoformat(started), tz_offset_min=480,
                        distance_m=distance, duration_s=duration, moving_duration_s=duration,
                        avg_pace_s_per_km=pace, avg_hr=hr))
    db.add(Activity(user_id=seeded_user.id, activity_type="hiking",
                    started_at=datetime(2026, 11, 24, 2, 0), tz_offset_min=480,
                    distance_m=20000.0, duration_s=7200, moving_duration_s=7200))
    db.commit()
    assert base  # 仅为可读性保留
    return seeded_user


def test_compare_counts_distance_and_intensity(two_weeks, db):
    out = compare_periods(
        two_weeks.id, db,
        current_start="2026-11-23T00:00:00+00:00", current_end="2026-11-29T23:59:59+00:00",
        previous_start="2026-11-16T00:00:00+00:00", previous_end="2026-11-22T23:59:59+00:00",
    )
    by_key = {m["key"]: m for m in out["metrics"]}
    # 只统计跑步：本周 20 km（徒步 20 km 不计入）
    assert by_key["total_distance_m"]["current"] == 20000.0
    assert by_key["total_distance_m"]["previous"] == 10000.0
    assert by_key["total_distance_m"]["delta"]["percent"] == 100.0
    assert by_key["activity_count"]["current"] == 2
    # 配速是加权值：本周 (2700+3000)/20 = 285 s/km
    assert by_key["avg_pace_s_per_km"]["current"] == pytest.approx(285.0, abs=0.5)
    assert out["method"]["pace"] == "总时长/总距离加权"
    assert out["method"]["activity_types"] == ["running", "trail_running", "treadmill_running"]


def test_compare_reports_zero_baseline_without_infinite_percent(two_weeks, db):
    out = compare_periods(
        two_weeks.id, db,
        current_start="2026-11-23T00:00:00+00:00", current_end="2026-11-29T23:59:59+00:00",
        previous_start="2026-11-01T00:00:00+00:00", previous_end="2026-11-07T23:59:59+00:00",
    )
    distance = next(m for m in out["metrics"] if m["key"] == "total_distance_m")
    assert distance["previous"] == 0.0
    assert distance["delta"]["absolute"] == 20000.0
    assert distance["delta"]["percent"] is None        # 基期为 0 时不给百分比
    assert "基期为 0" in (distance["delta"]["reason"] or "")


def test_compare_flags_missing_data_instead_of_concluding(two_weeks, db):
    """前后都没有记录时，必须明说无法对比，而不是给出 0% 变化。"""
    out = compare_periods(
        two_weeks.id, db,
        current_start="2026-04-06T00:00:00+00:00", current_end="2026-04-12T23:59:59+00:00",
        previous_start="2026-03-30T00:00:00+00:00", previous_end="2026-04-05T23:59:59+00:00",
    )
    assert any("无法对比" in note for note in out["notes"])


def test_compare_tool_is_registered_for_agent():
    from app.tools.registry import AGENT_READ_TOOLS, get_tool_registry

    assert "compare_training_periods" in AGENT_READ_TOOLS
    tools = {tool["name"] for tool in get_tool_registry().list_tools()}
    assert "compare_training_periods" in tools
