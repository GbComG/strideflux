"""Public model profile representations. Credentials are write-only."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, field_validator

from app.schemas.user import LlmSettingsUpdate

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
Provider = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")]


class ProfileCreate(LlmSettingsUpdate):
    model_config = ConfigDict(extra="forbid")
    name: Name
    provider_key: Provider
    api_key: SecretStr | None = Field(default=None, max_length=480)
    enabled: bool = True


class ProfilePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name | None = None
    provider_key: Provider | None = None
    base_url: str | None = Field(default=None, max_length=512)
    model: str | None = Field(default=None, max_length=128)
    api_key: SecretStr | None = Field(default=None, max_length=480)
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1, le=128000)
    enabled: bool | None = None

    @field_validator("base_url", "model")
    @classmethod
    def validate_connection_field(cls, value: str | None, info) -> str | None:
        if value is None:
            return None
        if info.field_name == "base_url":
            return LlmSettingsUpdate._valid_base_url(value)
        return LlmSettingsUpdate._valid_model(value)


class ProfileOut(BaseModel):
    id: int
    name: str
    provider_key: str
    base_url: str | None
    model: str | None
    api_key_configured: bool
    api_key_masked: str | None
    temperature: float | None
    max_tokens: int | None
    enabled: bool
    connection_status: str | None
    tested_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ProfileLibrary(BaseModel):
    profiles: list[ProfileOut]
    default_profile_id: int | None


class DefaultProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_id: int = Field(gt=0)
