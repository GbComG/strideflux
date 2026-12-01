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
    assert target["location"] == "示例城市 田径场"
    assert target["start_latitude"] == 12.345000
    assert target["start_longitude"] == 67.890000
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
        "   Location: 示例城市 田径场\n   Start Coordinates: 12.345000, 67.890000",
        "   Start Coordinates: 12.345000, 67.890000\n   Location: 示例城市 田径场",
        1,
    ).replace(
        "   Duration: 1:08:03 | Distance: 15.00 km",
        "   Distance: 15.00 km | Duration: 1:08:03",
        1,
    )
    outcome = _parse(text)
    assert outcome.ok, outcome.error
    assert outcome.records[0]["distance_km"] == 15.0
    assert outcome.records[0]["start_latitude"] == 12.345


@pytest.mark.private_replay
@pytest.mark.parametrize(
    ("old", "new", "error"),
    [
        ("Distance: 15.00 km", "Distance: 0.00 km", "DISTANCE_INVALID"),
        ("Duration: 1:08:03", "Duration: 0:00", "DURATION_INVALID"),
        ("(10 records)", "(9 records)", "COUNT_MISMATCH"),
        ("Sport Records", "Sport Log", "HEADER_INVALID"),
        ("   Location: 示例城市 田径场", "   Unknown Field: x", "UNKNOWN_FIELD"),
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


# 实测空窗口响应（2026-11-30 真机，窗口 2026-10-30~2026-11-30）：
# {"content":[{"type":"text","text":"\"No sport records found from 2026-10-30 to 2026-11-30.\""}],
#  "isError":false}
EMPTY_SENTENCE = "No sport records found from 2026-10-30 to 2026-11-30."


def test_empty_window_is_a_valid_empty_result_not_a_format_error() -> None:
    outcome = parse_records_text(EMPTY_SENTENCE)
    assert outcome.ok, outcome.error
    assert outcome.records == ()
    assert outcome.header == {
        "window_start": "2026-10-30",
        "window_end": "2026-11-30",
        "declared_count": 0,
        "empty": True,
    }


def test_empty_window_envelope_matches_real_bytes() -> None:
    body = {
        "jsonrpc": "2.0",
        "id": 3,
        "result": {
            "content": [{"type": "text", "text": json.dumps(EMPTY_SENTENCE)}],
            "isError": False,
        },
    }
    outcome = parse_records_response(body)
    assert outcome.ok, outcome.error
    assert len(outcome.records) == 0
    assert outcome.header["empty"] is True


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("No sport records found from 2026-11-30 to 2026-10-30.", "HEADER_RANGE_INVALID"),
        ("No sport records found from 2026-10-30 to 2026-11-30", "HEADER_INVALID"),
        ("No sport records found from 2026-10-30 to 2026-11-30.\n意外多一行", "HEADER_INVALID"),
        ("No sport records found.", "HEADER_INVALID"),
    ],
)
def test_empty_window_variants_stay_fail_closed(text: str, error: str) -> None:
    outcome = parse_records_text(text)
    assert not outcome.ok
    assert outcome.error == error


# 实测骑行记录用 ``Average Speed`` 代替 ``Average Pace``（2025-06 真机）。
CYCLING_RECORD = """Sport Records — 2025-06-01 to 2025-06-30 (1 records)
========================

1. Cycling — 2025-06-10
   Location: 示例城市
   Time Window: startTimestamp=1749513600 | endTimestamp=1749517200
   Duration: 1:00:00 | Distance: 16.10 km
   Average Speed: 16.1 km/h | Avg HR: 98 bpm | Calories: 400 kcal
   LabelId: 470000000000000001 | SportType: 200
"""


def test_average_speed_is_kept_as_speed_not_converted_to_pace() -> None:
    outcome = parse_records_text(CYCLING_RECORD)
    assert outcome.ok, outcome.error
    record = outcome.records[0]
    assert record["avg_speed_text"] == "16.1 km/h"
    assert record["avg_speed_kmh"] == 16.1
    # 不反推配速：速度与配速语义不同，换算会凭空造出测量值。
    assert record["avg_pace_s_per_km"] is None
    assert record["avg_pace_text"] is None


@pytest.mark.parametrize("value", ["16.1 mph", "fast", "16.1", "361 km/h"])
def test_invalid_average_speed_rejects_only_that_record(value: str) -> None:
    """单条取值非法只拒这一条，并写明原因；不让整份响应作废（实测多次出现）。"""
    outcome = parse_records_text(CYCLING_RECORD.replace("Average Speed: 16.1 km/h",
                                                        f"Average Speed: {value}"))
    assert outcome.ok, outcome.error
    assert outcome.records == ()
    assert [item["reason"] for item in outcome.rejected] == ["SPEED_INVALID"]


def test_record_block_tolerates_one_internal_blank_line() -> None:
    """实测 2026-08 真机：记录块内部夹一个空行，LabelId 被隔开，不能被判成孤儿行。"""
    text = NO_DISTANCE_RECORD.replace(
        "   Duration: 6:50 | Avg HR: 91 bpm | Calories: 25 kcal\n   LabelId:",
        "   Duration: 6:50 | Avg HR: 91 bpm | Calories: 25 kcal\n\n   LabelId:")
    outcome = parse_records_text(text)
    assert outcome.ok, outcome.error
    assert len(outcome.records) == 1
    assert outcome.records[0]["label_id"] == "471336905982640435"


# 实测 2025-08 真机：``Indoor Cycling`` 6:50，既无距离也无组数。
NO_DISTANCE_RECORD = """Sport Records — 2025-08-01 to 2025-08-31 (1 records)
========================

1. Indoor Cycling — 2025-08-21
   Location: 室内骑行
   Time Window: startTimestamp=1755775888 | endTimestamp=1755776299
   Duration: 6:50 | Avg HR: 91 bpm | Calories: 25 kcal
   LabelId: 471336905982640435 | SportType: 201
"""


def test_record_without_distance_or_sets_parses_and_stays_none() -> None:
    """无位移记录是真实形态，解析层如实记录"没有距离"，不补 0，也不判整份响应失败。"""
    outcome = parse_records_text(NO_DISTANCE_RECORD)
    assert outcome.ok, outcome.error
    record = outcome.records[0]
    assert record["distance_m"] is None
    assert record["distance_km"] is None
    assert record["sets"] is None
    assert record["duration_s"] == 410


@pytest.mark.private_replay
def test_extra_content_is_rejected() -> None:
    body = _real_body()
    body["result"]["content"].append({"type": "text", "text": "extra"})
    outcome = parse_records_response(body)
    assert not outcome.ok
    assert outcome.error == "EXTRA_CONTENT"
