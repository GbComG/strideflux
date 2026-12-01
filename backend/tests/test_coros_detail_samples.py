"""COROS 活动详情：真实卡片 fixture 回归。

fixture 来自 2026-12-01 真机抓取（`evidence/coros_live_probe/detail_samples/`），
覆盖跑步 / 骑行 / 室内跑三种真实形态。字段差异是**产品事实**，不是噪音：
骑行只有速度没有配速，室内跑缺功率与爬升，`Performance` 可能是数字哨兵。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.adapters.coros_activity_detail_text import parse_detail_response, parse_detail_text

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "coros"


def _body(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _card(name: str) -> str:
    source = _body(name)["result"]["content"][0]["text"]
    return json.loads(source)


def _parse(name: str):
    return parse_detail_response(_body(name))


@pytest.mark.parametrize(
    ("fixture", "sport", "distance_m", "workout_s", "pace", "hr", "calories"),
    [
        ("detail_track_run.json", "Track Run", 15000.0, 4083, 272, 147, 890),
        ("detail_outdoor_run.json", "Outdoor Run", 11010.0, 3485, 317, 130, 628),
        ("detail_indoor_run.json", "Indoor Run", 600.0, 251, 419, 103, 19),
    ],
)
def test_running_cards_parse_exactly(fixture, sport, distance_m, workout_s, pace, hr, calories) -> None:
    outcome = _parse(fixture)
    assert outcome.ok, outcome.error
    detail = outcome.detail
    assert detail["sport_name"] == sport
    assert detail["distance_m"] == distance_m
    assert detail["workout_time_s"] == workout_s
    assert detail["avg_pace_s_per_km"] == pace
    assert detail["avg_hr_bpm"] == hr
    assert detail["calories_kcal"] == calories


def test_cycling_card_has_speed_and_no_pace() -> None:
    """骑行卡片不提供配速——不能拿速度反推，也不能因此判失败。"""
    outcome = _parse("detail_cycling.json")
    assert outcome.ok, outcome.error
    detail = outcome.detail
    assert detail["sport_name"] == "Cycling"
    assert detail["avg_pace_s_per_km"] is None
    assert detail["avg_speed_kph"] == 7.5
    assert detail["moving_avg_speed_kph"] == 13.3
    assert detail["max_speed_kph"] == 21.9
    assert detail["avg_cadence_spm"] is None
    assert detail["training_load"] is None
    assert detail["training_focus"] is None


def test_numeric_performance_sentinel_is_kept_verbatim() -> None:
    outcome = _parse("detail_cycling.json")
    assert outcome.ok, outcome.error
    assert outcome.detail["performance"] == "-1"


def test_indoor_card_omits_optional_metrics_as_none_not_zero() -> None:
    outcome = _parse("detail_indoor_run.json")
    assert outcome.ok, outcome.error
    detail = outcome.detail
    assert detail["avg_power_w"] is None
    assert detail["elevation_gain_m"] is None
    assert detail["elevation_loss_m"] is None
    assert detail["training_focus"] is None
    assert detail["performance"] is None


def test_badge_is_not_hardcoded_to_running() -> None:
    """首行徽标随运动类型变化；换一个徽标仍要能解析。"""
    card = _card("detail_cycling.json").replace(" Activity Details", " Activity Details", 1)
    badge_swapped = card.replace(card.split()[0], "🏊", 1)
    outcome = parse_detail_text(badge_swapped)
    assert outcome.ok, outcome.error
    assert outcome.detail["sport_name"] == "Cycling"


def test_unknown_field_preserves_diagnosis() -> None:
    card = _card("detail_track_run.json").replace(
        "Calories: 890 kcal", "Calories: 890 kcal\nVertical Oscillation: 8.2 cm")
    outcome = parse_detail_text(card)
    assert not outcome.ok
    assert outcome.error == "DETAIL_UNKNOWN_FIELD"
    # 诊断信息不能丢：原文要留在 outcome 里，便于定位是哪个字段漂移了。
    assert "Vertical Oscillation" in outcome.decoded_text


@pytest.mark.parametrize(
    ("field", "replacement", "error"),
    [
        ("Average Speed: 7.5 km/h", "Average Speed: 7.5 mph", "DETAIL_SPEED_INVALID"),
        ("Average Pace: 5:17 /km", "Average Pace: 5:xx /km", "DETAIL_PACE_INVALID"),
        ("Calories: 628 kcal", "Calories: many", "DETAIL_CALORIES_INVALID"),
        ("Performance: Poor", "Performance: ???", "DETAIL_PERFORMANCE_INVALID"),
        ("Average Cadence: 170 spm", "Average Cadence: 170", "DETAIL_CADENCE_INVALID"),
    ],
)
def test_bad_values_fail_closed(field, replacement, error) -> None:
    source = "detail_cycling.json" if field.startswith("Average Speed") else "detail_outdoor_run.json"
    card = _card(source).replace(field, replacement, 1)
    assert card != _card(source), f"fixture does not contain {field!r}"
    outcome = parse_detail_text(card)
    assert not outcome.ok
    assert outcome.error == error


def test_missing_required_field_fails_closed() -> None:
    card = _card("detail_track_run.json").replace("Total Time: 1:08:03\n", "", 1)
    outcome = parse_detail_text(card)
    assert not outcome.ok
    assert outcome.error == "DETAIL_INCOMPLETE"


def test_metre_distance_is_accepted_without_unit_guessing() -> None:
    card = _card("detail_indoor_run.json").replace("Distance: 0.60 km", "Distance: 600 m", 1)
    outcome = parse_detail_text(card)
    assert outcome.ok, outcome.error
    assert outcome.detail["distance_m"] == 600.0
    assert outcome.detail["distance_km"] == 0.6


def test_header_without_badge_fails_closed() -> None:
    card = _card("detail_track_run.json").replace(" Activity Details", "", 1)
    outcome = parse_detail_text(card)
    assert not outcome.ok
    assert outcome.error == "DETAIL_HEADER_INVALID"
