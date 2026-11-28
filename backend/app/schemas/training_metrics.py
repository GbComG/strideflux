"""T10 训练负荷/状态 API 响应模型（只读，不暴露 raw_ref/凭证/设备 ID）。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

TrainingMetricStatus = Literal["ok", "insufficient_data", "empty"]


class TrainingMetricUnitsOut(BaseModel):
    acute_load: str | None = Field(default=None, description="Garmin weekly load scale；无独立 unit 时为 null")
    chronic_load: str | None = Field(default=None, description="Garmin weekly load scale；无独立 unit 时为 null")
    load_ratio: str | None = Field(default=None, description="acwr 无量纲")
    acwr_percent: str | None = Field(default=None, description="百分比；固定 pct")


class TrainingLoadDayOut(BaseModel):
    date: date
    source_type: str
    data_source_id: int | None = None
    acute_load: float | None = None
    chronic_load: float | None = None
    load_ratio: float | None = None
    acwr_status: str | None = None
    acwr_percent: float | None = None
    optimal_chronic_load_min: float | None = None
    optimal_chronic_load_max: float | None = None
    units: TrainingMetricUnitsOut
    missing_fields: list[str] = Field(default_factory=list)
    fetched_at: datetime | None = None


class TrainingLoadOut(BaseModel):
    status: TrainingMetricStatus
    start_date: date
    end_date: date
    source_type: str
    data_source_id: int | None = None
    days: list[TrainingLoadDayOut] = Field(default_factory=list)
    missing_reason: str | None = None


class TrainingStatusValueOut(BaseModel):
    date: date
    source_type: str
    data_source_id: int | None = None
    raw_status_code: int | str | None = None
    raw_status_name: str | None = None
    feedback: str | None = None
    missing_fields: list[str] = Field(default_factory=list)
    fetched_at: datetime | None = None


class TrainingStatusOut(BaseModel):
    status: TrainingMetricStatus
    date: date
    source_type: str
    data_source_id: int | None = None
    value: TrainingStatusValueOut | None = None
    missing_reason: str | None = None


__all__ = [
    "TrainingLoadDayOut",
    "TrainingLoadOut",
    "TrainingMetricStatus",
    "TrainingMetricUnitsOut",
    "TrainingStatusOut",
    "TrainingStatusValueOut",
]
