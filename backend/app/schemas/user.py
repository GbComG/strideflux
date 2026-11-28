"""身体指标档案与用户设置 Schema（契约 openapi.yaml → Profile）。"""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

HrZoneModel = Literal["percent_max", "karvonen", "lthr", "manual"]


class HrZone(BaseModel):
    zone: str
    lower_bpm: int
    upper_bpm: int


class ProfileIn(BaseModel):
    display_name: str | None = None
    weight_kg: float | None = Field(default=None, ge=0, le=500)
    height_cm: int | None = Field(default=None, ge=50, le=260)
    birth_year: int | None = Field(default=None, ge=1900, le=2100)
    hr_max: int | None = Field(default=None, ge=60, le=260)
    hr_rest: int | None = Field(default=None, ge=25, le=150)
    hr_lthr: int | None = Field(default=None, ge=60, le=260)
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    hr_zone_model: HrZoneModel = "percent_max"
    hr_zones: list[HrZone] | None = None
    preferred_units: Literal["metric", "imperial"] = "metric"
    week_start: int = Field(default=1, ge=0, le=6)
    exclude_simulated: bool = True
    custom_activity_types: dict | None = None

    def needs_hr_baseline(self) -> bool:
        """心率区间是否具备计算前置条件（D-18）。"""
        from app.services.hr_zones import can_compute_hr_zones

        return can_compute_hr_zones(self)


class ProfileOut(ProfileIn):
    model_config = ConfigDict(from_attributes=True)


class LlmSettingsUpdate(BaseModel):
    """契约 components.schemas.LLMSettingsUpdate"""

    base_url: str = Field(max_length=512)
    model: str = Field(max_length=128)
    api_key: str | None = Field(
        default=None,
        max_length=480,
        description="仅写入加密存储，不得回显或记录日志",
        json_schema_extra={"writeOnly": True},
    )
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1, le=128000)

    @field_validator("base_url")
    @classmethod
    def _valid_base_url(cls, value: str) -> str:
        """在写入前拦住错误地址，失败原因直接可展示，不留到调用时才炸。"""
        candidate = value.strip()
        if not candidate:
            raise ValueError("模型服务地址不能为空")
        parts = urlsplit(candidate)
        if parts.port == 0 or chr(92) in candidate or any(ord(ch) < 33 for ch in candidate):
            raise ValueError("模型服务地址包含无效字符或端口")
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("模型服务地址必须是 http(s) 地址")
        if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
            raise ValueError("模型服务地址不能包含账号、查询串或片段")
        if parts.scheme == "http" and parts.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("远程模型服务必须使用 HTTPS")
        return candidate

    @field_validator("model")
    @classmethod
    def _valid_model(cls, value: str) -> str:
        candidate = value.strip()
        if not candidate:
            raise ValueError("模型名称不能为空")
        return candidate


class LlmSettingsStatus(BaseModel):
    """契约 components.schemas.LLMSettingsStatus"""

    base_url: str | None = None
    model: str | None = None
    api_key_configured: bool = False
    temperature: float | None = None
    max_tokens: int | None = None
    # 本机根密钥（AES-GCM）状态：只暴露来源与保护方式，不暴露任何密钥材料。
    root_key_configured: bool = False
    root_key_source: str = "none"
    has_model_profiles: bool = False


class LlmProviderPreset(BaseModel):
    """契约 components.schemas.LLMProviderPreset"""

    id: str
    label: str
    base_url: str
    models: list[str] = Field(default_factory=list)
    note: str = ""
    local: bool = False
    compatibility: str = "openai_compatible_documented"


class LlmProviderPresetList(BaseModel):
    """契约 components.schemas.LLMProviderPresetList"""

    presets: list[LlmProviderPreset] = Field(default_factory=list)


class LlmConnectionTestResult(BaseModel):
    """契约 components.schemas.LLMConnectionTestResult

    失败也是正常结果（HTTP 200 + status），便于界面区分错误类型；
    任何字段都不得包含明文 API Key。
    """

    status: str
    error_type: str | None = None
    message: str = ""
    latency_ms: int = 0
    model: str | None = None
    http_status: int | None = None


class SettingsUpdate(BaseModel):
    """契约 components.schemas.SettingsUpdate"""

    preferences: dict | None = None


class SettingsOut(BaseModel):
    """契约 components.schemas.Settings"""

    preferences: dict = Field(default_factory=dict)
    llm: LlmSettingsStatus = Field(default_factory=LlmSettingsStatus)
