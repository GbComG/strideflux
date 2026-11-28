"""系统端点响应。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    db: Literal["ok", "down"]
    version: str
    migration: str


class VersionResponse(BaseModel):
    name: str
    version: str
    api_version: str
    env: str
    python: str
    contract: str
