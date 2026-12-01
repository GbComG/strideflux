"""增量同步窗口解析的单元测试（纯函数，无数据库、无网络）。

覆盖任务书 §7.2 / §7.3 的关键语义：
- auto 模式从「上次完整成功的水位 − 重叠窗口」续跑；
- 首次同步回落到固定回看天数，并标记 first_sync；
- backfill 必须显式给出 since，否则拒绝；
- Provider 覆盖起点作为下界钳制，且被标记 limited_by_coverage；
- 只有 succeeded 推进水位。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.services.sync_window import (
    DEFAULT_OVERLAP,
    WindowError,
    is_empty_success,
    next_watermark,
    normalize_mode,
    resolve_window,
)

NOW = datetime(2026, 11, 29, 12, 0)


def test_auto_uses_last_success_minus_overlap():
    window = resolve_window(
        mode="auto", now=NOW, last_success_until=datetime(2026, 11, 28, 6, 0),
    )
    assert window.since == datetime(2026, 11, 28, 6, 0) - DEFAULT_OVERLAP
    assert window.until == NOW
    assert window.reason == "last_success_minus_overlap"
    assert window.first_sync is False
    # 关键回归：日常同步绝不能是 30 天窗口（本例 = 24h 重叠 + 1.25 天间隔）
    assert window.days == pytest.approx(2.25)
    assert window.days < 30


def test_auto_first_sync_falls_back_to_lookback():
    window = resolve_window(mode="auto", now=NOW, last_success_until=None, lookback_days=30)
    assert window.since == NOW - timedelta(days=30)
    assert window.first_sync is True
    assert window.reason == "lookback"


def test_auto_respects_provider_coverage_start():
    coverage = datetime(2026, 11, 20, 0, 0)
    window = resolve_window(
        mode="auto", now=NOW, last_success_until=datetime(2026, 11, 10, 0, 0),
        coverage_start=coverage,
    )
    assert window.since == coverage
    assert window.limited_by_coverage is True


def test_full_honors_explicit_since_over_recorded_coverage():
    """显式区间优先于记录下来的 coverage_start。

    coverage_start 是由"某次成功窗口的起点"推出来的**默认下界**，不是厂商声明的
    真实覆盖起点；把它当硬钳会让一次算错的首次同步永久锁死更早的历史
    （实测：COROS 首次同步只回看 30 天，写下了 2026-10-30，此后 9 月的历史再也补不回来，
    并且 until 早于该值时直接报"同步起点晚于终点"）。
    """
    coverage = datetime(2026, 1, 1, 0, 0)
    window = resolve_window(
        mode="full", now=NOW, requested_since=datetime(2025, 11, 1, 0, 0),
        coverage_start=coverage,
    )
    assert window.since == datetime(2025, 11, 1, 0, 0)
    assert window.limited_by_coverage is False
    assert window.reason == "explicit_full"


def test_backfill_honors_explicit_since_over_recorded_coverage():
    window = resolve_window(
        mode="backfill", now=NOW, requested_since=datetime(2024, 12, 1, 0, 0),
        coverage_start=datetime(2026, 10, 30, 0, 0),
    )
    assert window.since == datetime(2024, 12, 1, 0, 0)
    assert window.limited_by_coverage is False


def test_backfill_requires_since():
    with pytest.raises(WindowError):
        normalize_mode("backfill", requested_since=None, full=False)


def test_backfill_keeps_explicit_window():
    window = resolve_window(
        mode="backfill", now=NOW,
        requested_since=datetime(2026, 9, 1), requested_until=datetime(2026, 10, 1),
    )
    assert (window.since, window.until) == (datetime(2026, 9, 1), datetime(2026, 10, 1))
    assert window.reason == "explicit_backfill"


def test_unknown_mode_rejected():
    with pytest.raises(WindowError):
        normalize_mode("incremental", requested_since=None, full=False)


def test_since_after_until_rejected():
    with pytest.raises(WindowError):
        resolve_window(
            mode="backfill", now=NOW,
            requested_since=NOW, requested_until=NOW - timedelta(days=1),
        )


def test_mode_inference_from_request():
    assert normalize_mode(None, requested_since=None, full=False) == "auto"
    assert normalize_mode(None, requested_since=None, full=True) == "full"
    assert normalize_mode(None, requested_since=NOW, full=False) == "backfill"


def test_watermark_only_advances_on_success():
    assert next_watermark(until=NOW, status="succeeded") == NOW
    assert next_watermark(until=NOW, status="partial") is None
    assert next_watermark(until=NOW, status="failed") is None
    assert next_watermark(until=NOW, status="cancelled") is None


def test_empty_success_detection():
    assert is_empty_success(fetched=0, created=0, updated=0, status="succeeded") is True
    assert is_empty_success(fetched=3, created=0, updated=0, status="succeeded") is True
    assert is_empty_success(fetched=3, created=1, updated=0, status="succeeded") is False
    assert is_empty_success(fetched=0, created=0, updated=0, status="failed") is False
