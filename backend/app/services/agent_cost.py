"""Exact pricing for one Agent model attempt from a supplied price snapshot."""

from dataclasses import dataclass
from decimal import Context, Decimal, ROUND_CEILING, ROUND_HALF_UP, localcontext

_SCALE = Decimal("0.00000001")
_MAX_AMOUNT = Decimal("9999999999.99999999")
_MAX_TOKENS = 2**31 - 1
_ZERO = Decimal("0")
CURRENCIES = frozenset({"CNY", "USD", "JPY", "EUR", "KRW"})


class PricingUnavailable(ValueError):
    """The attempt cannot be priced with the provided snapshot."""


def _validate_price(value: Decimal, *, allow_zero: bool = True) -> None:
    if (
        not isinstance(value, Decimal)
        or not value.is_finite()
        or not _ZERO <= value <= _MAX_AMOUNT
        or (not allow_zero and value == _ZERO)
    ):
        raise PricingUnavailable("Invalid or missing price or exchange rate")
    with localcontext(Context(prec=80)):
        if value != value.quantize(_SCALE):
            raise PricingUnavailable("Price or exchange rate exceeds eight decimal places")


def _validate_usage(prompt: int, completion: int, cached: int = 0) -> None:
    if any(type(tokens) is not int or tokens < 0 for tokens in (prompt, completion, cached)):
        raise ValueError("Expected nonnegative integer token counts")
    if prompt + completion > _MAX_TOKENS or cached > prompt:
        raise ValueError("Token counts are inconsistent or out of range")


def _ledger_amount(value: Decimal, *, rounding: str) -> Decimal:
    amount = value.quantize(_SCALE, rounding=rounding)
    if amount > _MAX_AMOUNT:
        raise PricingUnavailable("Amount exceeds ledger capacity")
    return amount


@dataclass(frozen=True)
class AttemptCost:
    original: Decimal
    budget: Decimal
    display: Decimal | None = None

    @property
    def cny(self) -> Decimal:
        # Compatibility for callers of the original default-CNY calculator.
        return self.budget


@dataclass(frozen=True)
class PriceSnapshot:
    """Rates per million tokens in the original currency, plus the CNY FX rate."""

    prompt_price: Decimal
    completion_price: Decimal
    currency: str
    cached_price: Decimal | None = None
    fx_rate: Decimal | None = None
    budget_currency: str = "CNY"
    display_currency: str | None = None
    display_rate: Decimal | None = None

    def __post_init__(self) -> None:
        _validate_price(self.prompt_price)
        _validate_price(self.completion_price)
        if self.cached_price is not None:
            _validate_price(self.cached_price)
        if self.currency not in CURRENCIES or self.budget_currency not in CURRENCIES:
            raise PricingUnavailable("Invalid currency")
        if self.currency != self.budget_currency:
            self._validate_rate(self.fx_rate)
        elif self.fx_rate is not None:
            raise PricingUnavailable("Identity conversion requires no exchange rate")
        if self.display_currency is not None and self.display_currency not in CURRENCIES:
            raise PricingUnavailable("Invalid display currency")
        if self.display_rate is not None:
            self._validate_rate(self.display_rate)

    @staticmethod
    def _validate_rate(rate: Decimal | None) -> None:
        if not isinstance(rate, Decimal) or not rate.is_finite() or not 0 < rate <= 10**10:
            raise PricingUnavailable("Invalid or missing exchange rate")

    def reserve_cny(self, prompt_bound: int, completion_bound: int) -> Decimal:
        return self.reserve_budget(prompt_bound, completion_bound).budget

    def reserve_budget(self, prompt_bound: int, completion_bound: int) -> AttemptCost:
        """Price documented token bounds conservatively before a paid request."""
        _validate_usage(prompt_bound, completion_bound)
        highest_input_rate = max(self.prompt_price, self.cached_price or _ZERO)
        return self._calculate(
            prompt_bound, completion_bound, 0, highest_input_rate, ROUND_CEILING
        )

    def settle(self, prompt: int, completion: int, cached: int = 0) -> AttemptCost:
        """Price observed usage with the same rates captured at reservation."""
        _validate_usage(prompt, completion, cached)
        if cached and self.cached_price is None:
            raise PricingUnavailable("Cached usage has no price in the snapshot")
        return self._calculate(prompt, completion, cached, self.prompt_price, ROUND_HALF_UP)

    def _calculate(
        self, prompt: int, completion: int, cached: int, input_rate: Decimal, rounding: str
    ) -> AttemptCost:
        with localcontext(Context(prec=80)):
            original = (
                (prompt - cached) * input_rate
                + cached * (self.cached_price or _ZERO)
                + completion * self.completion_price
            ) / 1_000_000
            converted = original * self.fx_rate if self.fx_rate is not None else original
            display = None
            if self.display_rate is not None:
                try:
                    display = _ledger_amount(original * self.display_rate, rounding=rounding)
                except PricingUnavailable:
                    # Display overflow cannot prevent budget settlement.
                    pass
            return AttemptCost(
                original=_ledger_amount(original, rounding=rounding),
                budget=_ledger_amount(converted, rounding=rounding),
                display=display,
            )
