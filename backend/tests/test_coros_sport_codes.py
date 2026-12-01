"""COROS 运动码映射：收录要有证据，未收录要能诊断。

2026-12-01 正式库审计发现：22 个月里每个月都有 1–3 条活动因为运动码未收录被整条丢弃
（`SPORT_CODE_UNKNOWN`），而且拒绝事件里连**是哪个码**都没记下来——
数据丢了却无从复盘。这里钉住两条：
1. 已经见到过的码（401 GPS Cardio、1002 Basketball）必须有明确映射，且不能混进跑量；
2. 未收录的码必须在拒绝里带上观测值。
"""
from __future__ import annotations

import pytest

from app.adapters import coros_contract as contract
from app.adapters.coros import _Rejected


def test_gps_cardio_and_basketball_are_mapped_not_dropped() -> None:
    """实测 2025-06 "GPS Cardio" / 2025-08 "Basketball" / 2024-12 "Jump Rope" 的码值。"""
    assert contract.sport_category(401) == ("other", "DOCUMENTED")
    assert contract.sport_category(1002) == ("other", "DOCUMENTED")
    assert contract.sport_category(901) == ("other", "DOCUMENTED")


def test_ball_sports_never_count_as_running() -> None:
    """篮球 1002 带 GPS 与距离，混进跑量会直接污染跑量/配速统计。"""
    for code in (401, 901, 1002):
        category, status = contract.sport_category(code)
        assert status == "DOCUMENTED"
        assert category not in ("running", "trail_running", "treadmill_running")


def test_running_family_unchanged() -> None:
    assert contract.sport_category(100) == ("running", "DOCUMENTED")
    assert contract.sport_category(101) == ("treadmill_running", "DOCUMENTED")
    assert contract.sport_category(102) == ("trail_running", "DOCUMENTED")
    assert contract.sport_category(103) == ("running", "DOCUMENTED")
    assert contract.sport_category(402) == ("strength_training", "DOCUMENTED")
    assert contract.sport_category(900) == ("walking", "DOCUMENTED")


def test_unseen_code_still_refuses_to_guess() -> None:
    """没见过的码不许猜类别，否则等于伪造运动类型。"""
    category, status = contract.sport_category(4242)
    assert category is None
    assert status == "UNKNOWN_CODE"


def test_rejection_carries_the_observed_code() -> None:
    with pytest.raises(_Rejected) as exc:
        raise _Rejected("SPORT_CODE_UNKNOWN", field="sport_type", observed=4242)
    assert exc.value.observed == 4242
    assert exc.value.field == "sport_type"
