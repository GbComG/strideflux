"""R5/R7 执行后判定测试：通过、各类违规、数据不足、参数错误。"""

from __future__ import annotations

import pytest

from app.services.session_rules import SessionCheckError, check_quality_session


def lap(index, pace, distance=400.0, hr=165):
    return {"lap_index": index, "distance_m": distance, "avg_pace_s_per_km": pace, "avg_hr": hr}


def test_even_work_laps_pass():
    laps = [lap(1, 232), lap(2, 235), lap(3, 233), lap(4, 236)]
    result = check_quality_session(laps, target_low_s=225, target_high_s=240)
    assert result.status == "ok", result.violations
    assert result.metrics["spread_s_per_km"] == pytest.approx(4.0)
    assert result.metrics["work_laps"] == 4


def test_spread_violation_and_warmup_excluded():
    laps = [lap(1, 300), lap(2, 232), lap(3, 245), lap(4, 233)]  # 第1圈是热身
    result = check_quality_session(laps, target_low_s=225, target_high_s=240)
    roles = {finding.lap_index: finding.role for finding in result.findings}
    assert roles[1] == "warmup"
    assert "R5-spread" in {item["rule"] for item in result.violations}


def test_first_group_slower_than_midpoint_fails():
    laps = [lap(1, 245), lap(2, 232), lap(3, 231)]
    result = check_quality_session(laps, target_low_s=220, target_high_s=238)
    assert "R5-first-slow" in {item["rule"] for item in result.violations}


def test_last_lap_dropping_out_of_band_fails():
    laps = [lap(1, 232), lap(2, 233), lap(3, 265)]
    result = check_quality_session(laps, target_low_s=225, target_high_s=240)
    assert "R5-last-drop" in {item["rule"] for item in result.violations}


def test_hr_cap_violation_for_long_run():
    laps = [lap(1, 260, hr=170), lap(2, 262, hr=165), lap(3, 259, hr=163)]
    result = check_quality_session(laps, target_low_s=250, target_high_s=270, hr_cap=160)
    assert "R7-hr" in {item["rule"] for item in result.violations}


def test_short_laps_and_missing_data_are_reported_not_guessed():
    short = [lap(1, 230, distance=120), lap(2, 231, distance=120)]
    result = check_quality_session(short, target_low_s=225, target_high_s=240)
    assert result.status == "insufficient_data"

    empty = check_quality_session([], target_low_s=225, target_high_s=240)
    assert empty.status == "insufficient_data"
    assert "没有圈次数据" in empty.metrics["reason"]


def test_bad_target_band_is_rejected():
    with pytest.raises(SessionCheckError):
        check_quality_session([lap(1, 230)], target_low_s=0, target_high_s=240)
    with pytest.raises(SessionCheckError):
        check_quality_session([lap(1, 230)], target_low_s=260, target_high_s=240)


def test_session_check_tool_reads_laps_and_reports(monkeypatch, db, seeded_user):
    from app.core.context import UserContext
    from app.tools.registry import AGENT_READ_TOOLS, ToolRegistry
    from app.tools.session_tools import register_session_tools

    class FakeLap:
        def __init__(self, index, pace):
            self.lap_index = index
            self.distance_m = 400.0
            self.duration_s = int(pace * 0.4)
            self.avg_pace_s_per_km = pace
            self.avg_hr = 165

    import app.tools.session_tools as module

    monkeypatch.setattr(module.activities_repo, "list_laps",
                        lambda user_id, session, activity_id: [FakeLap(1, 232), FakeLap(2, 236)])
    registry = ToolRegistry(allowed_tools=AGENT_READ_TOOLS)
    register_session_tools(registry)
    assert "session_check" in {tool["name"] for tool in registry.list_tools()}

    result = registry.execute("session_check", UserContext(user_id=1), activity_id=1,
                              target_low_s=225, target_high_s=240)
    assert result.ok, result.error_code
    assert result.data["status"] == "ok"
    assert result.data["metrics"]["work_laps"] == 2


def test_session_check_tool_reports_missing_activity(monkeypatch):
    from app.core.context import UserContext
    from app.tools.registry import AGENT_READ_TOOLS, ToolRegistry
    from app.tools.session_tools import register_session_tools

    import app.tools.session_tools as module

    monkeypatch.setattr(module.activities_repo, "list_laps", lambda *a, **k: None)
    registry = ToolRegistry(allowed_tools=AGENT_READ_TOOLS)
    register_session_tools(registry)
    result = registry.execute("session_check", UserContext(user_id=1), activity_id=99,
                              target_low_s=225, target_high_s=240)
    assert result.ok is False
