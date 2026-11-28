"""通用响应结构：分页 + 统一错误体。"""

from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=200)
    total: int = Field(default=0, ge=0)
    items: list[T] = Field(default_factory=list)


class ErrorBody(BaseModel):
    code: str
    message: str
    detail: Any | None = None
    request_id: str | None = None
