"""Strict budget pricing can be exercised without opening a database or model connection."""

from datetime import UTC, datetime
from decimal import Decimal, localcontext

import pytest

from app.services.agent_cost import AttemptCost, OffPeakTier, PriceSnapshot, PricingUnavailable

# 与官方口径一致：北京时间周一至周五 09:00-12:00、14:00-18:00 为高峰。
PEAK_WINDOWS = (("09:00", "12:00"), ("14:00", "18:00"))


def test_same_snapshot_prices_reservation_and_cached_usage():
    price = PriceSnapshot(
        Decimal("2"), Decimal("8"), "USD", cached_price=Decimal("0.2"), fx_rate=Decimal("7.12")
    )

    assert price.reserve_cny(2000, 1000) == Decimal("0.08544000")
    assert price.settle(2000, 500, cached=1500) == AttemptCost(
        Decimal("0.00530000"), Decimal("0.03773600")
    )


def test_reservation_rounds_up_and_fx_uses_unrounded_original():
    price = PriceSnapshot(Decimal("0.004"), Decimal("0"), "USD", fx_rate=Decimal("7"))
    with localcontext(prec=2):
        assert price.reserve_cny(1, 0) == Decimal("0.00000003")
        assert price.settle(1, 0) == AttemptCost(Decimal("0E-8"), Decimal("0.00000003"))


def test_reservation_uses_the_highest_possible_input_rate():
    price = PriceSnapshot(Decimal("2"), Decimal("0"), "CNY", cached_price=Decimal("3"))
    assert price.reserve_cny(1, 0) == Decimal("0.00000300")
    assert price.reserve_cny(1, 0) == price.settle(1, 0, cached=1).cny


@pytest.mark.parametrize(
    "currency,fx",
    [("USD", None), ("USD", Decimal("0")), ("CHF", Decimal("7")), ("CNY", Decimal("1"))],
)
def test_invalid_currency_or_fx_fails_closed(currency, fx):
    with pytest.raises(PricingUnavailable):
        PriceSnapshot(Decimal("2"), Decimal("8"), currency, fx_rate=fx)


@pytest.mark.parametrize(
    "rate", [None, 2.0, Decimal("NaN"), Decimal("Infinity"), Decimal("-1"), Decimal("0.000000001")]
)
def test_missing_or_invalid_token_price_fails_closed(rate):
    with pytest.raises(PricingUnavailable):
        PriceSnapshot(rate, Decimal("8"), "CNY")


def test_very_large_cost_cannot_overflow_ledger():
    price = PriceSnapshot(Decimal("9999999999.99999999"), Decimal("0"), "CNY")
    with pytest.raises(PricingUnavailable):
        price.reserve_cny(1_000_001, 0)


@pytest.mark.parametrize("prompt,completion,cached", [(True, 0, 0), (3, 0, 4), (2**31-1, 1, 0)])
def test_inconsistent_usage_is_rejected(prompt, completion, cached):
    price = PriceSnapshot(Decimal("2"), Decimal("8"), "CNY")
    with pytest.raises(ValueError):
        price.settle(prompt, completion, cached)


def test_missing_cached_rate_cannot_price_cached_usage():
    price = PriceSnapshot(Decimal("2"), Decimal("8"), "CNY")
    with pytest.raises(PricingUnavailable):
        price.settle(1, 0, cached=1)


def _tiered():
    return PriceSnapshot(
        Decimal("2"), Decimal("8"), "CNY", cached_price=Decimal("0.04"),
        off_peak=OffPeakTier(Decimal("1"), Decimal("4"), Decimal("0.02"), PEAK_WINDOWS),
    )


def test_tiered_reservation_always_uses_the_peak_ceiling():
    price = _tiered()
    # 1200*2 + 800*8 = 8800 → 0.00880000 元；即使请求时刻是空闲时段也按高峰预留。
    assert price.reserve_cny(1200, 800) == Decimal("0.00880000")


@pytest.mark.parametrize(
    "moment,expected",
    [
        (datetime(2026, 11, 30, 1, 59, tzinfo=UTC), "0.00880000"),   # 周一 北京 09:59 高峰
        (datetime(2026, 11, 30, 2, 0, tzinfo=UTC), "0.00880000"),    # 周一 北京 10:00 高峰
        (datetime(2026, 11, 30, 4, 0, tzinfo=UTC), "0.00440000"),    # 周一 北京 12:00 空闲（右开）
        (datetime(2026, 11, 30, 6, 0, tzinfo=UTC), "0.00880000"),    # 周一 北京 14:00 高峰
        (datetime(2026, 11, 30, 10, 0, tzinfo=UTC), "0.00440000"),   # 周一 北京 18:00 空闲
        (datetime(2026, 11, 29, 2, 0, tzinfo=UTC), "0.00440000"),    # 周日 北京 10:00 周末空闲
        (datetime(2026, 12, 5, 2, 0, tzinfo=UTC), "0.00440000"),     # 周六 北京 10:00 周末空闲
    ],
)
def test_settlement_uses_the_tier_in_effect_at_request_time(moment, expected):
    price = _tiered()
    assert price.settle(1200, 800, at=moment).budget == Decimal(expected)


def test_tier_boundary_is_half_open_and_naive_time_is_utc():
    price = _tiered()
    # 08:59 北京时间 = 00:59Z：空闲
    assert price.tier_at(datetime(2026, 11, 30, 0, 59)) == "off_peak"
    # 09:00 整（naive UTC = 17:00 北京，空闲；用 aware 验证左闭）
    assert price.tier_at(datetime(2026, 11, 30, 1, 0, tzinfo=UTC)) == "peak"


def test_missing_request_time_falls_back_to_peak():
    price = _tiered()
    assert price.tier_at(None) == "peak"
    assert price.settle(1200, 800).budget == price.settle(1200, 800, at=datetime(2026, 11, 30, 2, 0, tzinfo=UTC)).budget


def test_snapshot_without_off_peak_ignores_the_request_time():
    price = PriceSnapshot(Decimal("2"), Decimal("8"), "CNY")
    assert price.tier_at(datetime(2026, 11, 29, 2, 0, tzinfo=UTC)) == "peak"
    assert price.settle(1_000_000, 0, at=datetime(2026, 11, 29, 2, 0, tzinfo=UTC)).budget == Decimal("2.00000000")


@pytest.mark.parametrize("tier", [
    # 空闲价高于高峰价会破坏“先按高峰预留”的保守性
    OffPeakTier(Decimal("3"), Decimal("4"), Decimal("0.02"), PEAK_WINDOWS),
    OffPeakTier(Decimal("1"), Decimal("9"), Decimal("0.02"), PEAK_WINDOWS),
])
def test_off_peak_above_peak_is_rejected(tier):
    with pytest.raises(PricingUnavailable):
        PriceSnapshot(Decimal("2"), Decimal("8"), "CNY", off_peak=tier)


@pytest.mark.parametrize("windows", [(), (("09:00",),), (("12:00", "09:00"),), (("9:00", "12:00"),),
                                     (("09:00", "25:00"),)])
def test_invalid_peak_windows_are_rejected(windows):
    with pytest.raises(PricingUnavailable):
        OffPeakTier(Decimal("1"), Decimal("4"), Decimal("0.02"), windows)


def test_invalid_billing_timezone_is_rejected():
    with pytest.raises(PricingUnavailable):
        OffPeakTier(Decimal("1"), Decimal("4"), Decimal("0.02"), PEAK_WINDOWS, "Mars/Olympus")
