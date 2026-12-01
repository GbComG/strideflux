"""Trusted, externally configured prices and hard limits for paid model routes."""

import json
import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_FLOOR, localcontext

from app.services.agent_cost import OffPeakTier, PriceSnapshot, PricingUnavailable
from app.services.fx_rates import FxQuote, lookup_fx
from app.services.model_catalog import FETCHED_AT, VERSION, OfficialModel, official_matches

MAX_UNITS = 10**18 - 1


def to_units(amount: Decimal) -> int:
    numerator, denominator = amount.as_integer_ratio()
    units, remainder = divmod(numerator * 10**8, denominator)
    if remainder or not 0 <= units <= MAX_UNITS:
        raise PricingUnavailable("Amount is not representable in ledger units")
    return units


def from_units(units: int) -> Decimal:
    return Decimal(f"{units}e-8")


def _decimal(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise PricingUnavailable("Invalid amount")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise PricingUnavailable("Invalid amount") from exc
    if not result.is_finite():
        raise PricingUnavailable("Invalid amount")
    return result


@dataclass(frozen=True)
class BudgetPolicy:
    provider: str
    version: str
    pricing: PriceSnapshot
    prompt_bound: int
    day_limit: int
    month_limit: int
    max_request_bytes: int
    supports_streaming: bool = False
    official_model: OfficialModel | None = None
    budget_fx: FxQuote | None = None
    display_fx: FxQuote | None = None
    check_settings: bool = False
    stored_settings: dict | None = None

    def price_metadata(self) -> dict:
        official = self.official_model
        data = {
            "basis": "official_reference" if official else "server_catalog",
            "catalog_version": self.version,
            "currency": self.pricing.currency,
            "unit": "per_million_tokens",
            "input": str(self.pricing.prompt_price),
            "output": str(self.pricing.completion_price),
            "cached_input": str(self.pricing.cached_price) if self.pricing.cached_price is not None else None,
            "off_peak": (
                {
                    "input": str(self.pricing.off_peak.prompt_price),
                    "output": str(self.pricing.off_peak.completion_price),
                    "cached_input": str(self.pricing.off_peak.cached_price)
                    if self.pricing.off_peak.cached_price is not None else None,
                }
                if self.pricing.off_peak is not None else None
            ),
            "peak_windows": (
                [[start, end] for start, end in self.pricing.off_peak.peak_windows]
                if self.pricing.off_peak is not None else None
            ),
            "billing_timezone": self.pricing.off_peak.timezone if self.pricing.off_peak is not None else None,
            "peak_weekdays_only": self.pricing.off_peak.weekdays_only if self.pricing.off_peak is not None else None,
            "fx_to_cny": str(self.pricing.fx_rate) if self.pricing.fx_rate is not None
            and self.pricing.budget_currency == "CNY" else None,
            "budget_currency": self.pricing.budget_currency,
            "display_currency": self.pricing.display_currency,
            "budget_fx": self.budget_fx.snapshot() if self.budget_fx else None,
            "display_fx": self.display_fx.snapshot() if self.display_fx else None,
        }
        if official:
            data.update(model=official.model, official_aliases=list(official.aliases), source_url=official.source,
                        fetched_at=FETCHED_AT, effective_at=official.effective_at)
        return data


def trusted_price_row(endpoint: str, model: str) -> dict:
    """Match both the exact final URL and model using server-owned configuration."""
    try:
        rows = json.loads(os.environ.get("RUNNERDATA_AGENT_PRICE_CATALOG", "[]"), parse_float=Decimal)
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise PricingUnavailable("Invalid price catalogue")
        [row] = [row for row in rows if (row.get("endpoint"), row.get("model")) == (endpoint, model)]
        return row
    except (KeyError, ValueError, OverflowError, TypeError) as exc:
        raise PricingUnavailable("No unambiguous trusted tariff for this endpoint and model") from exc


class QuoteUnavailable(PricingUnavailable):
    def __init__(self, status: str, message: str) -> None:
        super().__init__(message)
        self.status = status


def _caps() -> tuple[int, int]:
    try:
        daily = to_units(_decimal(os.environ["RUNNERDATA_AGENT_DAILY_LIMIT_CNY"]))
        monthly = to_units(_decimal(os.environ["RUNNERDATA_AGENT_MONTHLY_LIMIT_CNY"]))
    except (KeyError, PricingUnavailable):
        raise QuoteUnavailable("budget_missing", "模型的日/月硬预算尚未配置") from None
    if not daily or not monthly:
        raise QuoteUnavailable("budget_missing", "模型的日/月硬预算必须为正")
    return daily, monthly


def _settings(user_id: int | None) -> dict | None:
    if user_id is None:
        return None
    from app.core.db import SessionLocal
    from app.repository.users import get_settings

    with SessionLocal() as db:
        settings = get_settings(user_id, db)
        return settings.agent_currency_json if settings else None


def _currency_policy(
    entry_currency: str, prices: tuple, stored: dict | None, off_peak: OffPeakTier | None = None,
):
    from app.schemas.agent_currency import CurrencySettings

    settings = CurrencySettings(**(stored or {}))
    try:
        budget_fx = lookup_fx(entry_currency, settings.budget_currency)
    except PricingUnavailable:
        raise QuoteUnavailable("fx_missing", "模型报价需要经批准的预算币种汇率") from None
    try:
        display_fx = lookup_fx(entry_currency, settings.display_currency)
    except PricingUnavailable:
        display_fx = None
    pricing = PriceSnapshot(
        prices[0], prices[1], entry_currency, prices[2],
        budget_fx.rate if entry_currency != settings.budget_currency else None,
        settings.budget_currency, settings.display_currency, display_fx.rate if display_fx else None,
        off_peak=off_peak,
    )
    if stored is None:
        daily, monthly = _caps()
    else:
        daily, monthly = to_units(_decimal(settings.daily_limit)), to_units(_decimal(settings.monthly_limit))
        if not 0 < daily <= monthly:
            raise QuoteUnavailable("budget_missing", "预算金额无效")
        if any(name in os.environ for name in ("RUNNERDATA_AGENT_DAILY_LIMIT_CNY", "RUNNERDATA_AGENT_MONTHLY_LIMIT_CNY")):
            legacy_daily, legacy_monthly = _caps()
            try:
                ceiling = lookup_fx("CNY", settings.budget_currency)
            except PricingUnavailable:
                raise QuoteUnavailable("fx_missing", "运维 CNY 预算上限需要经批准的汇率") from None
            with localcontext() as context:
                context.prec = 80
                daily = min(daily, int((legacy_daily * ceiling.rate).to_integral_value(rounding=ROUND_FLOOR)))
                monthly = min(monthly, int((legacy_monthly * ceiling.rate).to_integral_value(rounding=ROUND_FLOOR)))
            if not daily or not monthly:
                raise QuoteUnavailable("budget_missing", "预算上限低于最小结算单位")
    return pricing, daily, monthly, budget_fx, display_fx


def load_budget_policy(
    endpoint: str, model: str, provider_key: str | None = None, user_id: int | None = None,
) -> BudgetPolicy:
    """Match both the exact final URL and model using server-owned configuration."""
    stored = _settings(user_id)
    official = official_matches(endpoint, model, None)
    if len(official) > 1:
        raise QuoteUnavailable("ambiguous", "官方目录有多个匹配项，价格无法确认")
    if official:
        entry = official[0]
        if provider_key not in (None, entry.provider):
            raise QuoteUnavailable("provider_mismatch", "模型供应商与官方计费端点不匹配")
        if not entry.billing_verified or (entry.off_peak is not None and not entry.peak_windows):
            raise QuoteUnavailable("billing_unverified", "当前端点的账单币种或计费时间无法确认")
        tier = None
        if entry.off_peak is not None:
            # 分时价目：高峰价目仍作为预留上限，空闲时段价目用于结算。
            try:
                tier = OffPeakTier(
                    Decimal(entry.off_peak[0]), Decimal(entry.off_peak[1]), Decimal(entry.off_peak[2]),
                    tuple(entry.peak_windows), entry.billing_timezone, entry.peak_weekdays_only,
                )
            except (IndexError, TypeError):
                raise QuoteUnavailable("billing_unverified", "当前端点的分时价目无法解析") from None
        try:
            pricing, daily, monthly, budget_fx, display_fx = _currency_policy(
                entry.currency, (Decimal(entry.input_price), Decimal(entry.output_price),
                                 Decimal(entry.cached_price) if entry.cached_price is not None else None), stored,
                tier,
            )
        except PricingUnavailable as exc:
            if isinstance(exc, QuoteUnavailable):
                raise
            raise QuoteUnavailable("billing_unverified", "当前端点的分时价目不可用") from None
        if not entry.capped_output or entry.capabilities.context_window is None:
            raise QuoteUnavailable("transport_unverified", "模型的已计费 Token 上限无法确认")
        return BudgetPolicy(
            entry.provider, VERSION, pricing, entry.capabilities.context_window, daily, monthly, 65536,
            supports_streaming=entry.capabilities.streaming is True, official_model=entry,
            budget_fx=budget_fx, display_fx=display_fx, check_settings=user_id is not None, stored_settings=stored,
        )
    try:
        price = trusted_price_row(endpoint, model)
        provider, version = price["provider"], price["version"]
        # Only admit routes with a trusted, provider-enforced bound on billed prompt usage.
        prompt_bound = price["provider_prompt_token_ceiling"]
        request_bytes = price["max_request_bytes"]
        if price.get("billed_output_capped_by_max_tokens") is not True:
            raise PricingUnavailable("Billed output is not capped by max_tokens")
        if not all(isinstance(value, str) and 0 < len(value) <= 32 for value in (provider, version)):
            raise PricingUnavailable("Invalid price identity")
        if type(prompt_bound) is not int or not 0 < prompt_bound < 2**31:
            raise PricingUnavailable("Invalid input window")
        if type(request_bytes) is not int or not 0 < request_bytes <= 2**20:
            raise PricingUnavailable("Invalid request byte limit")
        if provider_key not in (None, "custom", provider):
            raise QuoteUnavailable("provider_mismatch", "供应商与受信端点的计费身份不一致")
        cached = price.get("cached_price")
        pricing, daily, monthly, budget_fx, display_fx = _currency_policy(
            price["currency"], (_decimal(price["prompt_price"]), _decimal(price["completion_price"]),
                                _decimal(cached) if cached is not None else None), stored,
        )
        return BudgetPolicy(provider, version, pricing, prompt_bound, daily, monthly, request_bytes,
                            supports_streaming=price.get("supports_streaming") is True,
                            budget_fx=budget_fx, display_fx=display_fx, check_settings=user_id is not None,
                            stored_settings=stored)
    except QuoteUnavailable:
        raise
    except (KeyError, ValueError, OverflowError, TypeError):
        raise QuoteUnavailable("unknown", "无法确认模型价格或传输上限") from None
