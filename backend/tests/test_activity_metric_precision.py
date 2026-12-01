"""数值展示契约的后端一侧：原始值不得在 API 层被截断或提前取整。

展示精度（整数/1 位/2 位小数）只在前端格式化层决定，后端保留原始读数。
"""

from __future__ import annotations

from app.schemas.activity import ActivityDetailOut


def _detail(**overrides) -> ActivityDetailOut:
    base = {
        "id": 1,
        "activity_type": "running",
        "started_at": "2026-11-20T08:00:00+08:00",
        "duration_s": 3600,
        "distance_m": 8000.0,
        "source_count": 1,
    }
    return ActivityDetailOut(**{**base, **overrides})


def test_cadence_keeps_fractional_value_for_display_rounding():
    # 138.6 不能在 API 层被截断成 138：展示层需要按四舍五入显示 139。
    assert _detail(avg_cadence_spm=138.6).avg_cadence_spm == 138.6


def test_training_effect_and_stride_are_not_pre_rounded():
    detail = _detail(aerobic_te=2.400000095, anaerobic_te=1.263599975, avg_stride_m=1.263599975)
    assert detail.aerobic_te == 2.400000095
    assert detail.anaerobic_te == 1.263599975
    assert detail.avg_stride_m == 1.263599975


def test_training_load_keeps_raw_value():
    assert _detail(training_load=56.841018).training_load == 56.841018


def test_missing_values_stay_none_and_are_not_zeroed():
    detail = _detail()
    assert detail.avg_cadence_spm is None
    assert detail.training_load is None
    assert detail.aerobic_te is None
