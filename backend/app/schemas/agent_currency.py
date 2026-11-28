"""User-owned currency preferences and immutable ledger projections."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Currency = Literal["CNY", "USD", "JPY", "EUR", "KRW"]


class CurrencySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    budget_currency: Currency = "CNY"
    display_currency: Currency = "CNY"
    daily_limit: str | None = Field(default=None, pattern=r"^\d{1,10}(?:\.\d{1,8})?$")
    monthly_limit: str | None = Field(default=None, pattern=r"^\d{1,10}(?:\.\d{1,8})?$")


class UsageCost(BaseModel):
    id: int
    model: str
    status: str
    created_at: str
    original_amount: str | None
    original_currency: Currency | None
    budget_amount: str | None
    budget_currency: Currency
    display_amount: str | None
    display_currency: Currency | None
    estimated: bool
    prompt_tokens: int | None
    completion_tokens: int | None
    pricing_snapshot: dict | None
