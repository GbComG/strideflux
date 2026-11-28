"""FX quotes for a single conversion direction. Production starts without an approved provider."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Protocol

from app.services.agent_cost import CURRENCIES, PricingUnavailable


@dataclass(frozen=True)
class FxQuote:
    base: str
    target: str
    rate: Decimal
    source: str
    observed_at: datetime
    retrieved_at: datetime

    def snapshot(self) -> dict:
        return {
            "base": self.base, "target": self.target, "rate": str(self.rate),
            "source": self.source, "observed_at": self.observed_at.isoformat(),
            "retrieved_at": self.retrieved_at.isoformat(),
        }


class FxRateProvider(Protocol):
    def quote(self, base: str, target: str, now: datetime) -> FxQuote | None: ...


class UnapprovedFxProvider:
    def quote(self, base: str, target: str, now: datetime) -> None:
        return None


def get_fx_provider() -> FxRateProvider:
    return UnapprovedFxProvider()


def lookup_fx(base: str, target: str, now: datetime | None = None) -> FxQuote:
    now = now or datetime.now(timezone.utc)
    if base not in CURRENCIES or target not in CURRENCIES:
        raise PricingUnavailable("Unsupported quote currency")
    if base == target:
        return FxQuote(base, target, Decimal(1), "identity", now, now)
    quote = get_fx_provider().quote(base, target, now)
    if quote is None:
        raise PricingUnavailable("No approved exchange rate")
    if (
        (quote.base, quote.target) != (base, target)
        or not isinstance(quote.rate, Decimal) or not quote.rate.is_finite() or not 0 < quote.rate <= 10**10
        or not quote.source or quote.observed_at.tzinfo is None or quote.retrieved_at.tzinfo is None
        or not now - timedelta(days=7) <= quote.observed_at <= quote.retrieved_at <= now
    ):
        raise PricingUnavailable("Unusable exchange rate snapshot")
    return quote
