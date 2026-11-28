"""API 依赖：会话、用户上下文。"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from app.core.context import UserContext, get_user_context
from app.core.db import get_db

DbSession = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[UserContext, Depends(get_user_context)]


def user_id_of(ctx: UserContext) -> int:
    return ctx.user_id


def get_db_session() -> Iterator[Session]:  # pragma: no cover - 兼容旧引用
    yield from get_db()


__all__ = ["DbSession", "CurrentUser", "user_id_of"]
