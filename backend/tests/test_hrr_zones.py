"""心率区间专项：HRR/Karvonen 基准、缺参不可计算、边界连续性与跨页面一致性。

全部使用合成档案与临时 SQLite；不读取也不修改正式用户身体指标。
"""

from __future__ import annotations

import pytest

from app.models.user import UserProfile
from app.services.hr_zones import (
    HRR_INTENSITY_BANDS,
    can_compute_hr_zones,
    compute_hr_zones,
    display_zones,
    missing_baseline_reason,
    zone_model,
    zone_of,
)


class _Profile:
    def __init__(self, **kwargs):
        self.hr_zone_model = kwargs.get("hr_zone_model", "karvonen")
        self.hr_max = kwargs.get("hr_max")
        self.hr_rest = kwargs.get("hr_rest")
        self.hr_lthr = kwargs.get("hr_lthr")
        self.birth_year = kwargs.get("birth_year")
        self.hr_zones = kwargs.get("hr_zones")
        self.hr_zones_json = kwargs.get("hr_zones")


def test_hrr_formula_matches_karvonen():
    profile = _Profile(hr_max=190, hr_rest=50)  # HRR = 140
    zones = compute_hr_zones(profile)
    assert [z["zone"] for z in zones] == ["Z1", "Z2", "Z3", "Z4", "Z5"]
    # 目标心率 = HRrest + HRR × 强度
    for zone, (low, high) in zip(zones, HRR_INTENSITY_BANDS, strict=True):
        assert zone["lower_bpm_exact"] == pytest.approx(50 + 140 * low)
        assert zone["upper_bpm_exact"] == pytest.approx(50 + 140 * high)
    assert [z["lower_bpm"] for z in zones] == [120, 134, 148, 162, 176]
    assert zones[-1]["upper_bpm"] == 190


def test_percentages_are_configured_once():
    assert HRR_INTENSITY_BANDS[0] == (0.50, 0.60)
    assert HRR_INTENSITY_BANDS[-1][1] == 1.00
    assert len(HRR_INTENSITY_BANDS) == 5


@pytest.mark.parametrize(
    ("profile", "field"),
    [
        (_Profile(hr_max=None, hr_rest=50), "hr_max"),
        (_Profile(hr_max=190, hr_rest=None), "hr_rest"),
        (_Profile(hr_max=150, hr_rest=150), "大于"),
        (_Profile(hr_max=140, hr_rest=150), "大于"),
    ],
)
def test_missing_or_invalid_baseline_is_not_computable(profile, field):
    assert can_compute_hr_zones(profile) is False
    assert field in missing_baseline_reason(profile)
    with pytest.raises(ValueError):
        compute_hr_zones(profile)


def test_no_fallback_to_percent_of_max_and_no_age_formula():
    # 只有最大心率、没有静息心率：不得回退到「最大心率 × 百分比」
    with pytest.raises(ValueError) as declined:
        compute_hr_zones(_Profile(hr_max=190))
    assert "hr_rest" in str(declined.value)

    # 只有出生年份：不得用 220 - 年龄 推算最大心率
    assert can_compute_hr_zones(_Profile(birth_year=1990)) is False
    assert "hr_max" in missing_baseline_reason(_Profile(birth_year=1990))


def test_baseline_change_moves_zone_boundaries():
    before = compute_hr_zones(_Profile(hr_max=190, hr_rest=50))
    after = compute_hr_zones(_Profile(hr_max=190, hr_rest=60))
    assert [z["lower_bpm"] for z in before] != [z["lower_bpm"] for z in after]
    # 最大心率相同、静息心率不同 → 区间整体上移
    assert after[0]["lower_bpm"] == 125


def test_classification_uses_unrounded_bounds():
    # HRR = 145 → Z1 下界 122.5；展示取整为 123，但归类仍按 122.5 判定
    zones = compute_hr_zones(_Profile(hr_max=195, hr_rest=50))
    assert zones[0]["lower_bpm"] == 123
    assert zones[0]["lower_bpm_exact"] == pytest.approx(122.5)
    assert zone_of(122.4, zones) is None
    assert zone_of(122.5, zones) == "Z1"
    assert zone_of(122.9, zones) == "Z1"


def test_boundaries_are_continuous_and_half_open():
    zones = compute_hr_zones(_Profile(hr_max=190, hr_rest=50))
    for lower, upper in zip(zones, zones[1:], strict=False):
        assert lower["upper_bpm"] == upper["lower_bpm"]
        assert lower["upper_bpm_exact"] == pytest.approx(upper["lower_bpm_exact"])
    assert zone_of(134, zones) == "Z2"      # 上界开区间
    assert zone_of(133.99, zones) == "Z1"
    assert zone_of(190, zones) == "Z5"      # 达到/超过最大心率仍归 Z5
    assert zone_of(205, zones) == "Z5"
    assert zone_of(119.9, zones) is None


def test_legacy_percent_max_is_computed_with_hrr():
    legacy = _Profile(hr_zone_model="percent_max", hr_max=190, hr_rest=50)
    assert zone_model(legacy) == "karvonen"
    assert compute_hr_zones(legacy) == compute_hr_zones(_Profile(hr_max=190, hr_rest=50))


def test_lthr_is_independent_from_hrr():
    with_lthr = _Profile(hr_max=190, hr_rest=50, hr_lthr=172)
    assert compute_hr_zones(with_lthr) == compute_hr_zones(_Profile(hr_max=190, hr_rest=50))

    # LTHR 模型只依赖 hr_lthr，且不借用 hr_rest
    lthr_model = _Profile(hr_zone_model="lthr", hr_lthr=170)
    assert can_compute_hr_zones(lthr_model) is True
    lthr_zones = compute_hr_zones(lthr_model)
    assert lthr_zones[0]["lower_bpm_exact"] == pytest.approx(170 * 0.65)
    assert lthr_zones[-1]["upper_bpm_exact"] == pytest.approx(170 * 1.06)
    # 缺 hr_lthr 时不可计算，也不会退回 HRR
    assert can_compute_hr_zones(_Profile(hr_zone_model="lthr", hr_max=190, hr_rest=50)) is False


def test_manual_zones_are_preserved():
    zones = compute_hr_zones(_Profile(hr_zone_model="manual", hr_zones=[
        {"zone": "Z1", "lower_bpm": 100, "upper_bpm": 120},
        {"zone": "Z2", "lower_bpm": 120, "upper_bpm": 140},
    ]))
    assert [z["lower_bpm"] for z in zones] == [100, 120]
    assert zones[0]["lower_bpm_exact"] == 100.0


def test_display_projection_keeps_contract_keys_only():
    zones = display_zones(compute_hr_zones(_Profile(hr_max=190, hr_rest=50)))
    assert all(set(item) == {"zone", "lower_bpm", "upper_bpm"} for item in zones)


def test_same_profile_gives_same_zones_on_detail_analysis_and_load(client, db, seeded_user):
    """活动详情、心率区间分析、训练负荷三处必须是同一套区间边界。"""
    db.add(UserProfile(user_id=1, hr_max=190, hr_rest=50, hr_zone_model="percent_max"))
    db.commit()

    created = client.post("/api/v1/activities", json={
        "activity_type": "running",
        "started_at": "2026-11-20T08:00:00+08:00",
        "duration_s": 3600,
        "distance_m": 8000,
        "avg_hr": 155,
    })
    assert created.status_code in (200, 201), created.text
    activity_id = created.json()["id"]

    detail = client.get(f"/api/v1/activities/{activity_id}").json()["hr_zones"]
    analysis = client.get(
        "/api/v1/analysis/hr-zones", params={"range": "90d", "as_of": "2026-11-22T12:00:00+08:00"},
    ).json()
    load = client.get(
        "/api/v1/analysis/training-load", params={"range": "90d", "as_of": "2026-11-22T12:00:00+08:00"},
    ).json()

    expected = display_zones(compute_hr_zones(_Profile(hr_max=190, hr_rest=50)))
    assert detail == expected
    assert display_zones(analysis["zones"]) == expected
    assert load["zone_boundaries"] == expected
    assert analysis["model"] == load["zone_model"] == "karvonen"
