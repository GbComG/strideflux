"""按 1 km 折算的分段计算（2026-12-01 实测缺陷的修复）。

事故：问"第 5 公里配速/心率"，真实模型选了正确工具与真实圈数据，却引用了错的圈，
报 4:34 / 152 bpm；按库内圈数据实算应为 277 s/km（4:37）/ 146.8 bpm。
机械算术不该交给模型，因此在工具层算好，并把**用了哪些圈、各占多少权重**一起返回。
"""
from __future__ import annotations

import pytest

from app.services.km_splits import METHOD, km_splits


def _laps(count: int, *, distance_m: float = 400.0, pace: float = 277.0,
          hr: int = 148, max_hr: int = 152) -> list[dict]:
    return [
        {"lap_index": index + 1, "distance_m": distance_m,
         "duration_s": round(pace * distance_m / 1000.0, 3),
         "avg_pace_s_per_km": pace, "avg_hr": hr, "max_hr": max_hr}
        for index in range(count)
    ]


def test_uniform_400m_laps_are_merged_into_kilometre_splits() -> None:
    out = km_splits(_laps(40))
    assert out["status"] == "ok"
    assert out["method"] == METHOD
    assert out["split_count"] == 16
    assert out["total_distance_m"] == pytest.approx(16000.0)
    for split in out["splits"]:
        assert split["distance_m"] == pytest.approx(1000.0)
        assert split["pace_s_per_km"] == pytest.approx(277.0, abs=0.01)
        assert split["partial"] is False


def test_first_split_spans_two_full_laps_and_half_of_the_third() -> None:
    out = km_splits(_laps(40))
    first = out["splits"][0]
    assert [item["lap_index"] for item in first["laps_used"]] == [1, 2, 3]
    assert [item["fraction"] for item in first["laps_used"]] == [1.0, 1.0, 0.5]
    # 第二个公里由"后半圈 3 + 圈 4 + 圈 5"组成，权重顺序相反。
    second = out["splits"][1]
    assert [item["lap_index"] for item in second["laps_used"]] == [3, 4, 5]
    assert [item["fraction"] for item in second["laps_used"]] == [0.5, 1.0, 1.0]


def test_fifth_kilometre_uses_laps_11_12_and_half_of_13() -> None:
    out = km_splits(_laps(40))
    fifth = out["splits"][4]
    assert fifth["km"] == 5
    assert [item["lap_index"] for item in fifth["laps_used"]] == [11, 12, 13]
    assert fifth["distance_m"] == pytest.approx(1000.0)


def test_pace_is_distance_weighted_not_averaged() -> None:
    laps = [
        {"lap_index": 1, "distance_m": 400, "duration_s": 100, "avg_pace_s_per_km": 250,
         "avg_hr": 140, "max_hr": 150},
        {"lap_index": 2, "distance_m": 400, "duration_s": 120, "avg_pace_s_per_km": 300,
         "avg_hr": 160, "max_hr": 170},
        {"lap_index": 3, "distance_m": 400, "duration_s": 100, "avg_pace_s_per_km": 250,
         "avg_hr": 140, "max_hr": 150},
    ]
    first = km_splits(laps)["splits"][0]
    # 圈1 全部 + 圈2 全部 + 圈3 的 200 m = 100 + 120 + 50 = 270 s/km
    # （不是三个配速的算术平均 266.7）
    assert first["pace_s_per_km"] == pytest.approx(270.0, abs=0.01)
    # 心率按距离加权：(140*400 + 160*400 + 140*200)/1000 = 148.0
    assert first["avg_hr"] == pytest.approx(148.0, abs=0.1)
    assert first["max_hr"] == 170


def test_tail_shorter_than_one_km_is_marked_partial() -> None:
    out = km_splits(_laps(5))  # 5 × 400 m = 2000 m，恰好 2 km
    assert out["split_count"] == 2
    assert all(split["partial"] is False for split in out["splits"])


def test_short_tail_has_no_pace_to_quote() -> None:
    laps = _laps(5) + [{"lap_index": 6, "distance_m": 10, "duration_s": 1,
                        "avg_pace_s_per_km": 100, "avg_hr": 150, "max_hr": 150}]
    tail = km_splits(laps)["splits"][-1]
    assert tail["partial"] is True
    assert tail["distance_m"] == pytest.approx(10.0)
    assert tail["pace_s_per_km"] is None
    assert tail["pace_note"].startswith("segment_too_short")


def test_laps_without_distance_are_skipped_with_reason() -> None:
    laps = _laps(3) + [{"lap_index": 4, "distance_m": 0, "duration_s": 480,
                        "avg_pace_s_per_km": None, "avg_hr": 100, "max_hr": 110}]
    out = km_splits(laps)
    assert out["status"] == "ok"
    assert out["skipped"] == [{"lap_index": 4, "reason": "NO_DISTANCE"}]
    assert out["total_distance_m"] == pytest.approx(1200.0)


def test_no_usable_laps_reports_unavailable_instead_of_guessing() -> None:
    out = km_splits([{"lap_index": 1, "distance_m": 0, "duration_s": 60,
                      "avg_pace_s_per_km": None, "avg_hr": None, "max_hr": None}])
    assert out["status"] == "unavailable"
    assert out["reason"] == "NO_USABLE_LAPS"
    assert out["splits"] == []


def test_duration_falls_back_to_pace_when_missing() -> None:
    laps = [{"lap_index": 1, "distance_m": 1000, "duration_s": None,
             "avg_pace_s_per_km": 300, "avg_hr": 150, "max_hr": 160}]
    out = km_splits(laps)
    assert out["status"] == "ok"
    assert out["splits"][0]["pace_s_per_km"] == pytest.approx(300.0, abs=0.01)


def test_single_1km_laps_map_one_to_one() -> None:
    laps = [{"lap_index": index + 1, "distance_m": 1000, "duration_s": 280 + index,
             "avg_pace_s_per_km": 280 + index, "avg_hr": 150, "max_hr": 155}
            for index in range(3)]
    out = km_splits(laps)
    assert [split["pace_s_per_km"] for split in out["splits"]] == [280.0, 281.0, 282.0]
    assert all(split["partial"] is False for split in out["splits"])


def test_half_km_laps_produce_two_per_kilometre() -> None:
    laps = [{"lap_index": index + 1, "distance_m": 500, "duration_s": 140,
             "avg_pace_s_per_km": 280, "avg_hr": 150, "max_hr": 155} for index in range(4)]
    out = km_splits(laps)
    assert out["split_count"] == 2
    assert [item["fraction"] for item in out["splits"][0]["laps_used"]] == [1.0, 1.0]
