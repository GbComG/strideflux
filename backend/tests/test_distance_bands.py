"""分距离表现：档位边界、加权口径、缺数据不填 0。"""
from __future__ import annotations

from datetime import datetime

import pytest

from app.models.activity import Activity
from app.services.distance_bands import BANDS, _band_of, distance_bands


def add(db, user_id, started: str, distance: float, duration: float | None,
        pace: float | None, hr: int | None, kind: str = "running"):
    db.add(Activity(user_id=user_id, activity_type=kind,
                    started_at=datetime.fromisoformat(started), tz_offset_min=480,
                    distance_m=distance, duration_s=duration, moving_duration_s=duration,
                    avg_pace_s_per_km=pace, avg_hr=hr))


@pytest.fixture()
def mixed(db, seeded_user):
    add(db, seeded_user.id, "2026-11-23 01:00:00", 4000.0, 1400.0, 350.0, 150)     # <5k
    add(db, seeded_user.id, "2026-11-24 01:00:00", 8000.0, 2400.0, 300.0, 152)     # 5-10k
    add(db, seeded_user.id, "2026-11-25 01:00:00", 5000.0, 1500.0, 300.0, 148)     # 边界 5k → 5-10k
    add(db, seeded_user.id, "2026-11-26 01:00:00", 16000.0, 4560.0, 285.0, 155)    # 10k-半马
    add(db, seeded_user.id, "2026-11-27 01:00:00", 25000.0, 8000.0, 320.0, 150)    # 半马+
    add(db, seeded_user.id, "2026-11-28 01:00:00", 0.0, 1800.0, None, 140)         # 无距离（列 NOT NULL，用 0 表示缺失）
    add(db, seeded_user.id, "2026-11-28 02:00:00", 6000.0, 1800.0, None, 145)      # 无配速
    add(db, seeded_user.id, "2026-11-28 03:00:00", 20000.0, 7200.0, 360.0, 140,
        kind="hiking")                                                            # 非跑步
    db.commit()
    return seeded_user


def test_band_boundaries_are_half_open():
    assert _band_of(4999.9).key == "under_5k"
    assert _band_of(5000).key == "5k_10k"          # 左闭
    assert _band_of(10000).key == "10k_half"
    assert _band_of(21097).key == "over_half"


def test_bands_aggregate_running_only(mixed, db):
    out = distance_bands(mixed.id, db, start="2026-11-23T00:00:00+08:00",
                         end="2026-11-29T23:59:59+08:00")
    by_key = {band["key"]: band for band in out["bands"]}
    # 徒步 20 km 不进任何档；0 距离的那次跑步也不进（按缺失处理）
    assert sum(band["count"] for band in out["bands"]) == 6
    assert out["total_activities"] == 7          # 但总数如实统计
    assert by_key["under_5k"]["count"] == 1
    assert by_key["5k_10k"]["count"] == 3          # 8k + 5k 边界 + 6k(无配速)
    assert by_key["10k_half"]["count"] == 1
    assert by_key["over_half"]["count"] == 1


def test_weighted_pace_and_best_single_activity(mixed, db):
    out = distance_bands(mixed.id, db, start="2026-11-23T00:00:00+08:00",
                         end="2026-11-29T23:59:59+08:00")
    band = next(b for b in out["bands"] if b["key"] == "5k_10k")
    # 8k@2400 + 5k@1500 + 6k@1800 = 19 km / 5700 s = 300 s/km
    assert band["avg_pace_s_per_km"] == pytest.approx(300.0, abs=0.2)
    # 最快单次活动平均配速：300 / 300 / 无配速 → 300
    assert band["best_activity_pace_s_per_km"] == pytest.approx(300.0, abs=0.2)
    assert any("没有配速" in note for note in out["notes"])


def test_missing_distance_is_not_zero(mixed, db):
    out = distance_bands(mixed.id, db, start="2026-11-23T00:00:00+08:00",
                         end="2026-11-29T23:59:59+08:00")
    assert any("没有距离数据" in note for note in out["notes"])
    # 无距离活动没有被塞进 under_5k
    assert next(b for b in out["bands"] if b["key"] == "under_5k")["count"] == 1


def test_empty_range_is_explicit(seeded_user, db):
    out = distance_bands(seeded_user.id, db, start="2026-01-01T00:00:00+08:00",
                         end="2026-01-07T23:59:59+08:00")
    assert out["total_activities"] == 0
    assert any("没有跑步记录" in note for note in out["notes"])


def test_tool_registered_for_agent():
    from app.tools.registry import AGENT_READ_TOOLS, get_tool_registry

    assert "distance_performance" in AGENT_READ_TOOLS
    assert "distance_performance" in {t["name"] for t in get_tool_registry().list_tools()}
    assert len(BANDS) == 4


def test_trend_needs_enough_samples_per_slice(seeded_user, db):
    """每段样本不足时必须返回 insufficient_data，不编造百分比。"""
    from app.services.distance_bands import distance_trend

    add(db, seeded_user.id, "2026-10-10 01:00:00", 5000.0, 1500.0, 300.0, 150)
    add(db, seeded_user.id, "2026-11-10 01:00:00", 5000.0, 1400.0, 280.0, 148)
    db.commit()
    out = distance_trend(seeded_user.id, db, start="2026-10-01T00:00:00+08:00",
                         end="2026-11-30T23:59:59+08:00", months=2)
    band = next(t for t in out["trend"] if t["distance_category"] == "5k_10k")
    assert band["status"] == "insufficient_data"
    assert band["trend"]["percent"] is None
    assert out["status"] in {"ok", "insufficient_data"}
    assert any("样本不足" in note for note in out["notes"])


def test_trend_reports_faster_pace_as_positive(seeded_user, db):
    """配速从 300 变 280 s/km 是变快，趋势百分比必须是正数。"""
    from app.services.distance_bands import distance_trend

    for started, pace in (("2026-10-05 01:00:00", 300.0), ("2026-10-20 01:00:00", 300.0),
                          ("2026-11-05 01:00:00", 280.0), ("2026-11-20 01:00:00", 280.0)):
        add(db, seeded_user.id, started, 10000.0, pace * 10, pace, 150)
    db.commit()
    out = distance_trend(seeded_user.id, db, start="2026-10-01T00:00:00+08:00",
                         end="2026-11-30T23:59:59+08:00", months=2)
    band = next(t for t in out["trend"] if t["distance_category"] == "10k_half")
    assert band["status"] == "ok"
    assert band["trend"]["percent"] == pytest.approx(6.7, abs=0.2)
    assert band["trend"]["absolute"] == pytest.approx(-20.0, abs=0.2)


def test_trend_reports_coverage_and_empty_range(seeded_user, db):
    from app.services.distance_bands import distance_trend

    out = distance_trend(seeded_user.id, db, start="2026-01-01T00:00:00+08:00",
                         end="2026-02-28T23:59:59+08:00", months=2)
    assert out["coverage"] is None
    assert any("没有跑步记录" in note for note in out["notes"])
    assert all(item["status"] == "insufficient_data" for item in out["trend"])
