"""Exact pricing for one Agent model attempt from a supplied price snapshot."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Context, Decimal, ROUND_CEILING, ROUND_HALF_UP, localcontext
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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
class OffPeakTier:
    """空闲时段价目（与高峰价目同一原始币种、同一 per-million-token 单位）。

    ``peak_windows`` 用本地时间 ``HH:MM`` 左闭右开表示；窗口之外为空闲时段。
    ``weekdays_only`` 为真时只有工作日（周一至周五）进入高峰窗口——这与官方
    「周一至周五（不含法定节假日）9:00-12:00、14:00-18:00 为高峰」的口径一致：
    法定节假日无法在离线环境判定，因此节假日的工作日白天仍按高峰计价（只会多收，
    不会少收），空闲时段与周末的折扣则完全确定。
    """

    prompt_price: Decimal
    completion_price: Decimal
    cached_price: Decimal | None = None
    peak_windows: tuple[tuple[str, str], ...] = ()
    timezone: str = "Asia/Shanghai"
    weekdays_only: bool = True

    def __post_init__(self) -> None:
        _validate_price(self.prompt_price)
        _validate_price(self.completion_price)
        if self.cached_price is not None:
            _validate_price(self.cached_price)
        if not self.peak_windows:
            raise PricingUnavailable("Off-peak tier needs its peak windows")
        zone = _zone(self.timezone)
        for window in self.peak_windows:
            if not isinstance(window, tuple) or len(window) != 2:
                raise PricingUnavailable("Invalid peak window")
            start, end = (_minutes(value) for value in window)
            if not 0 <= start < end <= 24 * 60:
                raise PricingUnavailable("Invalid peak window")
        if zone is None:
            raise PricingUnavailable("Invalid billing timezone")

    @property
    def zone(self) -> ZoneInfo:
        return _zone(self.timezone)

    def is_peak(self, moment: datetime) -> bool:
        """判断某一时刻是否落在高峰窗口内（时刻按快照时区换算）。"""
        local = _local(moment, self.zone)
        if self.weekdays_only and local.weekday() >= 5:
            return False
        minute = local.hour * 60 + local.minute
        return any(_minutes(start) <= minute < _minutes(end) for start, end in self.peak_windows)


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise PricingUnavailable("Invalid billing timezone") from None


def _local(moment: datetime, zone: ZoneInfo) -> datetime:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(zone)


def _minutes(value: str) -> int:
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
        raise PricingUnavailable("Invalid peak window")
    hours, minutes = value[:2], value[3:]
    if not (hours.isdigit() and minutes.isdigit()):
        raise PricingUnavailable("Invalid peak window")
    hour, minute = int(hours), int(minutes)
    if hour > 24 or minute > 59 or (hour == 24 and minute):
        raise PricingUnavailable("Invalid peak window")
    return hour * 60 + minute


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
    # 分时价目（可选）：有值表示该端点的计费时间规则已确认，可按请求时刻选择价目档。
    off_peak: OffPeakTier | None = None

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
        if self.off_peak is not None:
            self._validate_tier(self.off_peak)

    def _validate_tier(self, tier: OffPeakTier) -> None:
        # 空闲价目不得高于高峰价目，否则“预留按高峰价、结算按实际档”的保守性不成立。
        for peak, off in (
            (self.prompt_price, tier.prompt_price),
            (self.completion_price, tier.completion_price),
            (self.cached_price, tier.cached_price),
        ):
            if peak is not None and off is not None and off > peak:
                raise PricingUnavailable("Off-peak tariff above the peak tariff")

    @staticmethod
    def _validate_rate(rate: Decimal | None) -> None:
        if not isinstance(rate, Decimal) or not rate.is_finite() or not 0 < rate <= 10**10:
            raise PricingUnavailable("Invalid or missing exchange rate")

    def reserve_cny(self, prompt_bound: int, completion_bound: int) -> Decimal:
        return self.reserve_budget(prompt_bound, completion_bound).budget

    def reserve_budget(self, prompt_bound: int, completion_bound: int) -> AttemptCost:
        """Price documented token bounds conservatively before a paid request.

        预留永远按「所有档位中的最高单价」计算：分时价只会把实际结算价压低，
        因此先按高峰价预留、结算时再释放差额，不会出现预留不足。
        """
        _validate_usage(prompt_bound, completion_bound)
        input_rate = max(
            self.prompt_price, self.cached_price or _ZERO,
            *((
                self.off_peak.prompt_price, self.off_peak.cached_price or _ZERO,
            ) if self.off_peak is not None else ()),
        )
        completion_rate = max(
            self.completion_price,
            self.off_peak.completion_price if self.off_peak is not None else _ZERO,
        )
        return self._calculate(
            prompt_bound, completion_bound, 0, input_rate, input_rate, completion_rate, ROUND_CEILING
        )

    def settle(self, prompt: int, completion: int, cached: int = 0, *, at: datetime | None = None) -> AttemptCost:
        """Price observed usage with the same rates captured at reservation.

        ``at`` 是请求发起时刻：分时价目按它选择高峰/空闲档。没有分时价目时一律按
        高峰价结算；缺失时刻也按高峰价（保守）。
        """
        _validate_usage(prompt, completion, cached)
        prompt_rate, completion_rate, cached_rate = self.prompt_price, self.completion_price, self.cached_price
        tier = self._tier_at(at)
        if tier is not None:
            prompt_rate, completion_rate = tier.prompt_price, tier.completion_price
            cached_rate = tier.cached_price if tier.cached_price is not None else self.cached_price
        if cached and cached_rate is None:
            raise PricingUnavailable("Cached usage has no price in the snapshot")
        return self._calculate(
            prompt, completion, cached, prompt_rate, cached_rate or _ZERO, completion_rate, ROUND_HALF_UP
        )

    def tier_at(self, at: datetime | None) -> str:
        return "off_peak" if self._tier_at(at) is not None else "peak"

    def _tier_at(self, at: datetime | None) -> OffPeakTier | None:
        if self.off_peak is None or at is None:
            return None
        return None if self.off_peak.is_peak(at) else self.off_peak

    def _calculate(
        self, prompt: int, completion: int, cached: int, input_rate: Decimal,
        cached_rate: Decimal, completion_rate: Decimal, rounding: str,
    ) -> AttemptCost:
        with localcontext(Context(prec=80)):
            original = (
                (prompt - cached) * input_rate
                + cached * cached_rate
                + completion * completion_rate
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
