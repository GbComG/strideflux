from __future__ import annotations

import pytest

import json
from pathlib import Path

from app.adapters.coros_activity_detail_text import parse_detail_response, parse_detail_text

ROOT = Path(__file__).resolve().parents[2]
REAL_RESPONSE = (
    ROOT / "evidence" / "coros-final-acceptance-20261126" / "owner-reads" /
    "getActivityDetail" / "1aa5dec0ba1e4639ae043420363069fe-4.bin"
)


def _real_body() -> dict:
    return json.loads(REAL_RESPONSE.read_text(encoding="utf-8"))


def _real_text() -> str:
    return json.loads(_real_body()["result"]["content"][0]["text"])


@pytest.mark.private_replay
def test_real_detail_parses_exact_fields_and_hashes() -> None:
    outcome = parse_detail_response(_real_body())
    assert outcome.ok, outcome.error
    assert outcome.detail == {
        "sport_name": "Track Run",
        "workout_time_text": "14:27",
        "workout_time_s": 867,
        "distance_text": "4.00 km",
        "distance_km": 4.0,
        "distance_m": 4000.0,
        "total_time_text": "14:27",
        "total_time_s": 867,
        "avg_pace_text": "3:37 /km",
        "avg_pace_s_per_km": 217,
        "avg_hr_bpm": 169,
        "calories_kcal": 233,
        "moving_avg_pace_text": "3:38 /km",
        "moving_avg_pace_s_per_km": 218,
        "best_kilometer_text": "3:33 /km",
        "best_kilometer_s_per_km": 213,
        "avg_cadence_spm": 182,
        "avg_stride_m": 1.52,
        "avg_power_w": 275,
        "elevation_gain_m": 0.0,
        "elevation_loss_m": 0.0,
        "training_load": 83.0,
        "aerobic_te": 2.1,
        "anaerobic_te": 2.9,
        "training_focus": "VO2 Max",
        "performance": "Best",
        "workout_total_consistent": True,
    }
    assert outcome.source_text_sha256 == "7c72d200fb9e52ba71403629ae54ad22858ce4dede11debcf547213dc200d1be"
    assert outcome.decoded_text_sha256 == "3eccef668ad9b879fdc0255f7a4731621f79eed9f5ccc7011e52f47b160e8c67"
    assert len(outcome.source_text) == 475
    assert len(outcome.decoded_text) == 454


@pytest.mark.private_replay
def test_missing_optional_fields_are_none() -> None:
    text = _real_text().replace("Average Cadence: 182 spm\n", "")
    outcome = parse_detail_text(text)
    assert outcome.ok, outcome.error
    assert outcome.detail["avg_cadence_spm"] is None
    assert outcome.detail["avg_stride_m"] == 1.52


@pytest.mark.private_replay
def test_unknown_field_fails_closed() -> None:
    text = _real_text().replace("Performance: Best", "Performance: Best\nUnknown: 1")
    outcome = parse_detail_text(text)
    assert not outcome.ok
    assert outcome.error == "DETAIL_UNKNOWN_FIELD"


@pytest.mark.private_replay
def test_duplicate_field_fails_closed() -> None:
    text = _real_text().replace("Performance: Best", "Performance: Best\nPerformance: Best")
    outcome = parse_detail_text(text)
    assert not outcome.ok
    assert outcome.error == "DETAIL_DUPLICATE_FIELD"


@pytest.mark.private_replay
def test_missing_required_field_fails_closed() -> None:
    text = _real_text().replace("Calories: 233 kcal\n", "")
    outcome = parse_detail_text(text)
    assert not outcome.ok
    assert outcome.error == "DETAIL_INCOMPLETE"


@pytest.mark.private_replay
def test_bad_header_fails_closed() -> None:
    text = _real_text().replace("🏃 Track Run Activity Details", "Track Run Activity Details")
    outcome = parse_detail_text(text)
    assert not outcome.ok
    assert outcome.error == "DETAIL_HEADER_INVALID"


@pytest.mark.private_replay
def test_bad_heart_rate_fails_closed() -> None:
    text = _real_text().replace("Average Heart Rate: 169 bpm", "Average Heart Rate: 169")
    outcome = parse_detail_text(text)
    assert not outcome.ok
    assert outcome.error == "DETAIL_VALUE_INVALID"


@pytest.mark.private_replay
def test_bad_distance_fails_closed() -> None:
    text = _real_text().replace("Distance: 4.00 km", "Distance: 4.00 miles")
    outcome = parse_detail_text(text)
    assert not outcome.ok
    assert outcome.error == "DETAIL_DISTANCE_INVALID"


@pytest.mark.private_replay
def test_non_json_envelope_fails_closed() -> None:
    body = _real_body()
    body["result"]["content"][0]["text"] = "not json"
    outcome = parse_detail_response(body)
    assert not outcome.ok
    assert outcome.error == "DETAIL_NOT_JSON_STRING"
