"""R9 计划自检测试：每条规则都要有「通过」和「违规」两种证据。"""

from __future__ import annotations

import pytest

from app.services.plan_rules import PlanSchemaError, check_plan


def session(day, kind, distance=None, intensity=None, hr_cap=165):
    data = {"day": day, "kind": kind, "hr_cap": hr_cap}
    if distance is not None:
        data["distance_km"] = distance
    if intensity is not None:
        data["intensity"] = intensity
    return data


def good_week(volume=40.0, quality2=True, threshold_km=None):
    threshold_km = threshold_km if threshold_km is not None else round(volume * 0.16, 2)
    """一个满足全部规则的基准周：周一休 / 周二质量 / 周五质量(小) / 周日长距离。"""
    long_km = round(volume * 0.30, 2)
    easy = round((volume - long_km - threshold_km - (3.0 if quality2 else 0)) / 2, 2)
    sessions = [
        session("mon", "rest"),
        session("tue", "quality", threshold_km, "threshold"),
        session("wed", "easy", easy, "easy"),
        session("fri", "quality", 3.0, "steady") if quality2 else session("fri", "easy", 3.0, "easy"),
        session("sat", "easy", easy, "easy"),
        session("sun", "long", long_km, "steady"),
    ]
    return {"sessions": sessions}


def plan(*weeks):
    return {"week_type": "build", "weeks": list(weeks)}


def failed_ids(result):
    return {check.id for check in result.errors}


def test_good_plan_passes_all_checks():
    result = check_plan(plan(good_week()))
    assert result.ok, result.errors
    assert {c.id for c in result.checks} >= {f"R9-{i}" for i in range(1, 12)}


def test_monday_training_and_three_quality_sessions_fail():
    week = good_week()
    week["sessions"].append(session("mon", "easy", 5.0, "easy"))
    week["sessions"].append(session("thu", "quality", 4.0, "threshold"))
    result = check_plan(plan(week))
    assert {"R9-1", "R9-2"} <= failed_ids(result)


def test_tuesday_must_not_be_lighter_than_friday():
    week = good_week()
    for item in week["sessions"]:
        if item["day"] == "tue":
            item["intensity"] = "easy"
        if item["day"] == "fri":
            item["intensity"] = "speed"
    result = check_plan(plan(week))
    assert "R9-3" in failed_ids(result)


def test_long_run_must_be_sunday_and_within_35_percent():
    week = good_week(volume=40.0)
    for item in week["sessions"]:
        if item["day"] == "sun":
            item["distance_km"] = 20.0        # 50% 总量
        if item["day"] == "sat":
            item["distance_km"] = 12.0        # 周六比周日短，但检查的是"最长在周日"
    result = check_plan(plan(week))
    assert "R9-5" in failed_ids(result)

    moved = good_week(volume=40.0)
    for item in moved["sessions"]:
        if item["day"] == "sun":
            item["distance_km"] = 8.0
        if item["day"] == "sat":
            item["distance_km"] = 14.0
    assert "R9-4" in failed_ids(check_plan(plan(moved)))


def test_weekly_increase_over_15_percent_is_rejected():
    result = check_plan(plan(good_week(volume=30.0), good_week(volume=40.0)))  # +33%
    assert "R9-6" in failed_ids(result)

    reduced_ok = check_plan(plan(good_week(volume=30.0), good_week(volume=38.0)))  # +26.7%
    assert "R9-6" in failed_ids(reduced_ok)


def test_recovery_transition_exempts_increase():
    first = good_week(volume=20.0)
    second = good_week(volume=40.0)
    second["back_to_baseline"] = True
    assert "R9-6" not in failed_ids(check_plan(plan(first, second)))


def test_threshold_share_out_of_band_fails():
    low = good_week(volume=40.0, threshold_km=2.0)      # 5%
    assert "R9-7" in failed_ids(check_plan(plan(low)))
    high = good_week(volume=40.0, threshold_km=10.0)    # 25%
    assert "R9-7" in failed_ids(check_plan(plan(high)))


def test_quality_spacing_and_pre_long_distance_gap():
    week = good_week()
    week["sessions"].append(session("wed", "quality", 5.0, "threshold"))  # 周二/周三相邻
    result = check_plan(plan(week))
    assert {"R9-8"} <= failed_ids(result)

    close_to_long = good_week()
    close_to_long["sessions"].append(session("sat", "quality", 4.0, "steady"))  # 周六→周日 24h
    result = check_plan(plan(close_to_long))
    assert "R9-9" in failed_ids(result)


def test_strength_same_day_as_run_and_missing_hr_cap():
    week = good_week()
    week["sessions"].append(session("wed", "strength"))
    result = check_plan(plan(week))
    assert "R9-10" in failed_ids(result)

    no_cap = good_week()
    for item in no_cap["sessions"]:
        if item["kind"] != "rest":
            item.pop("hr_cap", None)
    assert "R9-11" in failed_ids(check_plan(plan(no_cap)))


def test_schema_errors_are_explicit():
    with pytest.raises(PlanSchemaError):
        check_plan({"weeks": []})
    with pytest.raises(PlanSchemaError):
        check_plan({"weeks": [{"sessions": [{"day": "mon", "kind": "nap"}]}]})
    with pytest.raises(PlanSchemaError):
        check_plan({"weeks": [{"sessions": [{"day": "tue", "kind": "quality"}]}]})
