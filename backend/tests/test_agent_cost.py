"""Strict budget pricing can be exercised without opening a database or model connection."""

from decimal import Decimal, localcontext

import pytest

from app.services.agent_cost import AttemptCost, PriceSnapshot, PricingUnavailable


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
