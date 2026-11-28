from __future__ import annotations

import pytest

import copy
import json
from pathlib import Path

from app.adapters.coros_activity_laps import parse_lap_data, parse_laps_response

ROOT = Path(__file__).resolve().parents[2]
REAL_RESPONSE = (
    ROOT / "evidence" / "coros-final-acceptance-20261126" / "owner-reads" /
    "queryActivityLapData" / "c529b9701f3947149a5ed790dc110f0f-4.bin"
)
LABEL = "480563699665371841"
SPORT = 103


def _real_body() -> dict:
    return json.loads(REAL_RESPONSE.read_text(encoding="utf-8"))


def _real_data() -> dict:
    return json.loads(_real_body()["result"]["content"][0]["text"])


def _parse(data: dict):
    return parse_lap_data(data, expected_label_id=LABEL, expected_sport_type=SPORT)


@pytest.mark.private_replay
def test_real_lap_response_parses_three_groups_and_hashes() -> None:
    outcome = parse_laps_response(_real_body(), expected_label_id=LABEL,
                                  expected_sport_type=SPORT)
    assert outcome.ok, outcome.error
    assert outcome.data["source"] == "activityDetail"
    assert outcome.data["label_id"] == LABEL
    assert outcome.data["sport_type"] == SPORT
    assert outcome.data["mode"] == 20
    assert outcome.data["sub_mode"] == 1
    assert outcome.data["group_count"] == 3
    assert outcome.data["lap_count_total"] == 15
    assert outcome.data["sport_data_details"] == []
    assert len(outcome.data["column_names"]) == 24
    assert outcome.source_text_sha256 == "dd21e33c0920da50574dd3ffe93f09c1f97f72afacf0403c04b93f0a4bc44f2e"
    assert len(outcome.source_text) == 6781


@pytest.mark.private_replay
def test_1000m_group_units_and_rows() -> None:
    outcome = _parse(_real_data())
    assert outcome.ok, outcome.error
    group = outcome.data["groups"][0]
    assert group["group_key"] == "1000m"
    assert group["type"] == 10
    assert group["lap_distance_cm"] == 100000
    assert group["lap_distance_m"] == 1000.0
    assert group["lap_count"] == 4
    assert group["distance_sum_m"] == 4000.0
    assert group["duration_sum_s"] == 865.25
    assert group["fast_lap_index_list"] == [3]
    first = group["laps"][0]
    assert first["lap_index"] == 1
    assert first["distance_m"] == 1000.0
    assert first["duration_s"] == 219.47
    assert first["avg_pace_s_per_km"] == 219.47
    assert first["avg_power_w"] == 271
    assert first["avg_hr_bpm"] == 158
    assert first["avg_cadence_spm"] == 183
    assert first["avg_stride_cm"] == 149
    assert first["avg_stride_m"] == 1.49
    assert first["ground_time_raw"] == 168.0
    assert first["ground_time_unit"] == "UNVERIFIED"


@pytest.mark.private_replay
def test_400m_group_units_and_rows() -> None:
    outcome = _parse(_real_data())
    assert outcome.ok, outcome.error
    group = outcome.data["groups"][1]
    assert group["group_key"] == "400m"
    assert group["type"] == 2
    assert group["lap_distance_cm"] == 40000
    assert group["lap_distance_m"] == 400.0
    assert group["lap_count"] == 10
    assert group["distance_sum_m"] == 4000.0
    assert group["duration_sum_s"] == 865.16
    assert group["fast_lap_index_list"] == [9]
    first = group["laps"][0]
    assert first["distance_m"] == 400.0
    assert first["duration_s"] == 87.18
    assert first["avg_pace_s_per_km"] == 217.96
    assert first["avg_stride_m"] == 1.57


@pytest.mark.private_replay
def test_full_group_derives_pace_without_avg_pace_field() -> None:
    outcome = _parse(_real_data())
    assert outcome.ok, outcome.error
    group = outcome.data["groups"][2]
    assert group["group_key"] == "full"
    assert group["type"] == -1
    assert group["lap_distance_cm"] == 400030
    assert group["lap_distance_m"] == 4000.3
    assert group["lap_count"] == 1
    assert group["distance_sum_m"] == 4000.3
    assert group["duration_sum_s"] == 866.56
    lap = group["laps"][0]
    assert lap["avg_pace_s_per_km"] == 216.62
    assert lap["pace_derived"] is True
    assert lap["avg_speed_v2_raw"] == 1661.82
    assert lap["avg_speed_kmh_inferred"] == 16.6182
    assert lap["avg_stride_m"] == 1.52
    assert lap["avg_hr_bpm"] == 169
    assert lap["max_hr_bpm"] == 177


@pytest.mark.private_replay
def test_label_mismatch_fails_closed() -> None:
    outcome = parse_lap_data(_real_data(), expected_label_id="other", expected_sport_type=SPORT)
    assert not outcome.ok
    assert outcome.error == "LAP_LABEL_MISMATCH"


@pytest.mark.private_replay
def test_sport_mismatch_fails_closed() -> None:
    outcome = parse_lap_data(_real_data(), expected_label_id=LABEL, expected_sport_type=100)
    assert not outcome.ok
    assert outcome.error == "LAP_SPORT_MISMATCH"


@pytest.mark.private_replay
def test_duplicate_lap_index_fails_closed() -> None:
    data = copy.deepcopy(_real_data())
    data["lapGroups"][0]["laps"][1]["lapIndex"] = 1
    outcome = _parse(data)
    assert not outcome.ok
    assert outcome.error == "LAP_INDEX_DUPLICATE"


@pytest.mark.private_replay
def test_unknown_group_type_fails_closed() -> None:
    data = copy.deepcopy(_real_data())
    data["lapGroups"][0]["type"] = 99
    outcome = _parse(data)
    assert not outcome.ok
    assert outcome.error == "LAP_GROUP_TYPE_UNVERIFIED"


@pytest.mark.private_replay
def test_missing_top_level_key_fails_closed() -> None:
    data = copy.deepcopy(_real_data())
    data.pop("sportDataDetails")
    outcome = _parse(data)
    assert not outcome.ok
    assert outcome.error == "LAP_TOP_LEVEL_INCOMPLETE"
