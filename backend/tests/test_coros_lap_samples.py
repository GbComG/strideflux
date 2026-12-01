"""COROS 圈次：真实载荷 fixture 回归。

fixture 来自 2026-12-01 真机抓取，覆盖三种真实形态：
* 跑道活动——同一活动同时存在 400 m / 1 km / 5 km / 10 km / full 五种粒度；
* 时间型圈——`distance=0`、`time>0`、`avgPace=0`（不是坏数据）；
* 含零距离圈的 5 km 组。

已用真实载荷逐项核对过的换算：
* `distance` 单位厘米（100000 → 1 km），各组合计 = 活动总距离；
* `avgPace` 单位 秒/公里（1 km 圈 278.29 s ↔ 278.29 s/km）；
* `avgSpeedV2` 单位为 0.01 km/h（1322.27 ↔ 13.22 km/h ≈ 15 km / 4083 s）。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.adapters.coros_activity_laps import parse_laps_response

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "coros"


def _body(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _data(name: str) -> dict:
    return json.loads(_body(name)["result"]["content"][0]["text"])


def _parse(name: str):
    data = _data(name)
    return parse_laps_response(_body(name), expected_label_id=str(data["labelId"]),
                               expected_sport_type=int(data["sportType"]))


def test_track_run_has_all_five_real_group_granularities() -> None:
    outcome = _parse("laps_track_run.json")
    assert outcome.ok, outcome.error
    keys = [group["group_key"] for group in outcome.data["groups"]]
    assert keys == ["10000m", "1000m", "400m", "5000m", "full"]
    # 每个粒度都是同一活动的不同聚合，合计必须一致。
    sums = {group["distance_sum_m"] for group in outcome.data["groups"]}
    assert len(sums) == 1, sums


def test_distance_is_centimetres_and_sums_to_activity_distance() -> None:
    outcome = _parse("laps_track_run.json")
    assert outcome.ok, outcome.error
    full = next(g for g in outcome.data["groups"] if g["group_key"] == "full")
    assert full["lap_count"] == 1
    lap = full["laps"][0]
    # 1499813 cm = 14998.13 m，与详情卡片的 15.00 km 相差 1.87 m（厂商四舍五入）。
    assert lap["distance_cm"] == 1499813
    assert lap["distance_m"] == 14998.13


def test_lap_pace_unit_is_seconds_per_km() -> None:
    outcome = _parse("laps_track_run.json")
    assert outcome.ok, outcome.error
    group = next(g for g in outcome.data["groups"] if g["group_key"] == "1000m")
    lap = group["laps"][0]
    assert lap["distance_m"] == 1000.0
    assert lap["duration_s"] == pytest.approx(278.29, abs=0.01)
    # 1 km 用时 278.29 s ⇒ 配速 278.29 s/km（换算自洽，不是猜的）。
    assert lap["avg_pace_s_per_km"] == pytest.approx(278.29, abs=0.01)
    assert lap["pace_derived"] is False


def test_avg_speed_v2_is_hundredths_of_km_per_hour() -> None:
    outcome = _parse("laps_track_run.json")
    assert outcome.ok, outcome.error
    full = next(g for g in outcome.data["groups"] if g["group_key"] == "full")
    lap = full["laps"][0]
    assert lap["avg_speed_v2_raw"] == pytest.approx(1322.27, abs=0.01)
    assert lap["avg_speed_kmh_inferred"] == pytest.approx(13.2227, abs=0.001)


def test_time_based_laps_keep_zero_distance_and_null_pace() -> None:
    """时间型圈：distance=0、time>0、avgPace=0 —— 保留原样，不编造配速。"""
    outcome = _parse("laps_time_based.json")
    assert outcome.ok, outcome.error
    zero_laps = [lap for group in outcome.data["groups"] for lap in group["laps"]
                 if lap["distance_cm"] == 0]
    assert zero_laps, "fixture should contain time-based laps"
    for lap in zero_laps:
        assert lap["distance_m"] == 0.0
        assert lap["avg_pace_s_per_km"] is None
        assert lap["duration_s"] > 0


def test_group_key_follows_lap_distance_not_type() -> None:
    """实测同一 type 会配不同 lapDistance，因此分组名只能来自距离。

    同一单圈距离出现多个 type 时，名字用 ``__typeN`` 后缀消歧（不合并不同分组）。
    """
    outcome = _parse("laps_with_zero_distance.json")
    assert outcome.ok, outcome.error
    for group in outcome.data["groups"]:
        if group["group_key"] == "full":
            continue
        base = group["group_key"].split("__")[0]
        assert base == f"{round(group['lap_distance_cm'] / 100)}m"
        if "__type" in group["group_key"]:
            assert group["group_key"].endswith(f"__type{group['type']}")


def test_unverified_sub_metrics_stay_marked_unverified() -> None:
    """无法用算术验证的单位（踏地时间/步幅高度等）必须保留 UNVERIFIED 标记。"""
    outcome = _parse("laps_track_run.json")
    assert outcome.ok, outcome.error
    lap = outcome.data["groups"][0]["laps"][0]
    assert lap["ground_time_unit"] == "UNVERIFIED"
    assert lap["stride_height_unit"] == "UNVERIFIED"
    assert lap["ground_balance_unit"] == "UNVERIFIED"


def test_label_mismatch_fails_closed() -> None:
    data = _data("laps_track_run.json")
    outcome = parse_laps_response(_body("laps_track_run.json"),
                                  expected_label_id="1", expected_sport_type=int(data["sportType"]))
    assert not outcome.ok
    assert outcome.error == "LAP_LABEL_MISMATCH"


def test_sport_mismatch_fails_closed() -> None:
    data = _data("laps_track_run.json")
    outcome = parse_laps_response(_body("laps_track_run.json"),
                                  expected_label_id=str(data["labelId"]), expected_sport_type=999)
    assert not outcome.ok
    assert outcome.error == "LAP_SPORT_MISMATCH"
