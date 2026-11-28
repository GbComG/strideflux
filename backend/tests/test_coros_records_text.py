from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.adapters.coros_records_text import find_record, parse_records_response, parse_records_text

ROOT = Path(__file__).resolve().parents[2]
REAL_RESPONSE = (
    ROOT / "evidence" / "coros-final-acceptance-20261126" / "owner-reads" /
    "querySportRecords" / "641c065bf1a0449bb1cd22b30014daf6-4.bin"
)
TARGET_LABEL = "480563699665371841"
TARGET_SPORT = 103


def _real_body() -> dict:
    return json.loads(REAL_RESPONSE.read_text(encoding="utf-8"))


def _real_text() -> str:
    return json.loads(_real_body()["result"]["content"][0]["text"])


def _parse(text: str):
    return parse_records_text(text)


@pytest.mark.private_replay
def test_real_response_parses_all_ten_records_and_hashes() -> None:
    outcome = parse_records_response(_real_body())
    assert outcome.ok, outcome.error
    assert outcome.header == {
        "window_start": "2026-09-23",
        "window_end": "2026-09-29",
        "declared_count": 10,
    }
    assert len(outcome.records) == 10
    assert [record["index"] for record in outcome.records] == list(range(1, 11))
    assert outcome.source_text_sha256 == "7bc19e7aadd524d261f1e4bc4fc1d9c3d4c1d287315d3daa0ccaa25605da763f"
    assert outcome.decoded_text_sha256 == "031f0f2821db455398fe20d38f9e49c9592b89878542d5497af55d53033f2076"


@pytest.mark.private_replay
def test_target_activity_fields_are_exact() -> None:
    outcome = parse_records_response(_real_body())
    target = find_record(outcome.records, TARGET_LABEL, TARGET_SPORT)
    assert target is not None
    assert target["index"] == 8
    assert target["sport_name"] == "Track Run"
    assert target["date"] == "2026-09-24"
    assert target["location"] == "绵阳市 运动场跑步"
    assert target["start_latitude"] == 31.424999
    assert target["start_longitude"] == 104.757004
    assert target["start_timestamp"] == 1790238034
    assert target["end_timestamp"] == 1790238901
    assert target["duration_text"] == "14:27"
    assert target["duration_s"] == 867
    assert target["distance_text"] == "4.00 km"
    assert target["distance_km"] == 4.0
    assert target["distance_m"] == 4000
    assert target["avg_pace_text"] == "3:37 /km"
    assert target["avg_pace_s_per_km"] == 217
    assert target["avg_hr_bpm"] == 169
    assert target["calories_kcal"] == 233
    assert target["source_record_id"] == "480563699665371841:103"


@pytest.mark.private_replay
def test_missing_optional_field_is_none() -> None:
    text = _real_text().replace(
        "   Average Pace: 4:32 /km | Avg HR: 147 bpm | Calories: 890 kcal",
        "   Average Pace: 4:32 /km | Calories: 890 kcal",
        1,
    )
    outcome = _parse(text)
    assert outcome.ok, outcome.error
    assert outcome.records[0]["avg_hr_bpm"] is None
    assert outcome.records[0]["avg_pace_s_per_km"] == 272


@pytest.mark.private_replay
def test_field_order_variation_is_supported() -> None:
    text = _real_text().replace(
        "   Location: 绵阳市 运动场跑步\n   Start Coordinates: 31.424000, 104.755997",
        "   Start Coordinates: 31.424000, 104.755997\n   Location: 绵阳市 运动场跑步",
        1,
    ).replace(
        "   Duration: 1:08:03 | Distance: 15.00 km",
        "   Distance: 15.00 km | Duration: 1:08:03",
        1,
    )
    outcome = _parse(text)
    assert outcome.ok, outcome.error
    assert outcome.records[0]["distance_km"] == 15.0
    assert outcome.records[0]["start_latitude"] == 31.424


@pytest.mark.private_replay
@pytest.mark.parametrize(
    ("old", "new", "error"),
    [
        ("Distance: 15.00 km", "Distance: 0.00 km", "DISTANCE_INVALID"),
        ("Duration: 1:08:03", "Duration: 0:00", "DURATION_INVALID"),
        ("(10 records)", "(9 records)", "COUNT_MISMATCH"),
        ("Sport Records", "Sport Log", "HEADER_INVALID"),
        ("   Location: 绵阳市 运动场跑步", "   Unknown Field: x", "UNKNOWN_FIELD"),
    ],
)
def test_bad_distance_duration_or_format_fails_closed(old: str, new: str, error: str) -> None:
    outcome = _parse(_real_text().replace(old, new, 1))
    assert not outcome.ok
    assert outcome.error == error


@pytest.mark.private_replay
def test_duplicate_record_fails_closed() -> None:
    text = _real_text().replace(
        "LabelId: 480626186607690033 | SportType: 103",
        f"LabelId: {TARGET_LABEL} | SportType: {TARGET_SPORT}",
        1,
    )
    outcome = _parse(text)
    assert not outcome.ok
    assert outcome.error == "DUPLICATE_RECORD"


@pytest.mark.private_replay
def test_incomplete_record_fails_closed() -> None:
    text = _real_text().replace(
        "   Time Window: startTimestamp=1790467704 | endTimestamp=1790471787\n",
        "",
        1,
    )
    outcome = _parse(text)
    assert not outcome.ok
    assert outcome.error == "RECORD_INCOMPLETE"


def test_empty_and_illegal_text_fail_closed() -> None:
    assert parse_records_response({"result": {"content": [{"type": "text", "text": ""}]}}).error == "EMPTY_TEXT"
    assert parse_records_text("").error == "EMPTY_TEXT"
    assert parse_records_text("not a records summary").error == "HEADER_INVALID"


@pytest.mark.private_replay
def test_extra_content_is_rejected() -> None:
    body = _real_body()
    body["result"]["content"].append({"type": "text", "text": "extra"})
    outcome = parse_records_response(body)
    assert not outcome.ok
    assert outcome.error == "EXTRA_CONTENT"
