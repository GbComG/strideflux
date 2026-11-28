"""Canonical YYYY-MM-DD input shared by memory and plan contracts."""

from datetime import date
from typing import Annotated

from pydantic import BeforeValidator

def _iso_date(value: object) -> date:
    if type(value) is date:
        return value
    if isinstance(value, str):
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    raise ValueError("日期必须为 YYYY-MM-DD 格式")


IsoDate = Annotated[date, BeforeValidator(_iso_date)]
