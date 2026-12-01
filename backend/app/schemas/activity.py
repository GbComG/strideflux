"""训练记录请求/响应 Schema。

字段以 docs/contracts/openapi.yaml（components.schemas.Activity / ActivityCreate /
ActivityPatch / ActivityDetail）为唯一事实源。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

from app.core.hr import HR_MAX_BPM, HR_MIN_BPM

SourceType = Literal["manual", "coros_mcp", "garmin_mcp"]


def _validate_decimal_hr(value: object) -> object:
    if isinstance(value, Decimal):
        if not value.is_finite() or value != value.to_integral_value():
            raise ValueError("心率必须为有限整数 bpm")
        # Bound the Decimal before Pydantic converts it to int.
        if not HR_MIN_BPM <= value <= HR_MAX_BPM:
            raise ValueError(f"心率必须在 {HR_MIN_BPM}–{HR_MAX_BPM} bpm 范围内")
    return value


_ActivityHr = Annotated[
    int, Field(ge=HR_MIN_BPM, le=HR_MAX_BPM), BeforeValidator(_validate_decimal_hr)
]


class ActivityBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ActivityOut(ActivityBase):
    id: int
    activity_type: str
    started_at: datetime
    duration_s: int
    moving_duration_s: int | None = None
    distance_m: float
    avg_pace_s_per_km: float | None = None
    best_pace_s_per_km: float | None = None
    avg_hr: int | None = None
    max_hr: int | None = None
    elevation_gain_m: float | None = None
    title: str | None = None
    source_count: int = 0
    sources: list[SourceType] = Field(default_factory=list)
    is_simulated: bool = False
    is_manual_edited: bool = False


class ActivityDetailOut(ActivityOut):
    calories: int | None = None
    elevation_loss_m: float | None = None
    note: str | None = None
    # 来源摘要指标，缺失保持 None。
    avg_cadence_spm: float | None = None
    avg_power_w: float | None = None
    avg_stride_m: float | None = None
    training_load: float | None = None
    training_load_source: Literal["coros_mcp", "garmin_mcp"] | None = None
    moving_avg_pace_s_per_km: float | None = None
    aerobic_te: float | None = None
    anaerobic_te: float | None = None
    training_focus: str | None = None
    performance: str | None = None
    available_fields: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    hr_zones: list[dict] | None = None


class ActivityCreate(BaseModel):
    activity_type: str = Field(min_length=1, max_length=32)
    started_at: datetime
    tz_offset_min: int = 0
    duration_s: int = Field(ge=0)
    distance_m: float = Field(ge=0)
    avg_hr: _ActivityHr | None = Field(
        default=None,
        description=f"活动平均心率，有效范围 {HR_MIN_BPM}–{HR_MAX_BPM} bpm（含边界）",
    )
    max_hr: _ActivityHr | None = Field(
        default=None,
        description=f"活动最高心率，有效范围 {HR_MIN_BPM}–{HR_MAX_BPM} bpm（含边界）",
    )
    title: str | None = Field(default=None, max_length=128)
    note: str | None = None
    moving_duration_s: int | None = Field(default=None, ge=0)
    elevation_gain_m: float | None = None
    elevation_loss_m: float | None = None
    calories: int | None = None
    is_simulated: bool = False

    @field_validator("started_at")
    @classmethod
    def _require_tz(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("started_at 必须是带时区的 ISO 8601 时间")
        return v


class ActivityPatch(BaseModel):
    activity_type: str | None = Field(default=None, min_length=1, max_length=32)
    title: str | None = Field(default=None, max_length=128)
    note: str | None = None
    avg_hr: _ActivityHr | None = Field(
        default=None,
        description=f"活动平均心率，有效范围 {HR_MIN_BPM}–{HR_MAX_BPM} bpm（含边界）",
    )
    max_hr: _ActivityHr | None = Field(
        default=None,
        description=f"活动最高心率，有效范围 {HR_MIN_BPM}–{HR_MAX_BPM} bpm（含边界）",
    )
    distance_m: float | None = Field(default=None, ge=0)
    duration_s: int | None = Field(default=None, ge=0)
    is_simulated: bool | None = None


class ActivityQuery(BaseModel):
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=200)
    start: datetime | None = None
    end: datetime | None = None
    end_exclusive: bool = False
    activity_type: str | None = None
    distance_min: float | None = Field(default=None, ge=0)
    distance_max: float | None = Field(default=None, ge=0)
    pace_min: float | None = Field(default=None, ge=0, description="秒/公里，下界")
    pace_max: float | None = Field(default=None, ge=0, description="秒/公里，上界")
    hr_min: int | None = Field(default=None, ge=0)
    hr_max: int | None = Field(default=None, ge=0)
    q: str | None = Field(default=None, max_length=128)
    include_simulated: bool = False


class LapOut(ActivityBase):
    lap_index: int
    distance_m: float
    duration_s: int
    avg_pace_s_per_km: float | None = None
    avg_hr: int | None = None
    max_hr: int | None = None
