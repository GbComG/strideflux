"""请求上下文：MVP 单用户，但 user_id 贯穿全链路。

规则（D-16 / D-21）：
- user_id 只能来自鉴权上下文，禁止从请求体/查询参数读取；
- 所有仓储方法首参必须是 user_id。
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Header, HTTPException, status

from app.core.config import get_settings
from app.core.errors import ErrorCode


@dataclass(frozen=True, slots=True)
class UserContext:
    user_id: int
    is_authenticated: bool = True


def get_user_context(x_user_id: str | None = Header(default=None, alias="X-User-Id")) -> UserContext:
    """本地单用户上下文。

    显式声明 X-User-Id 却与当前上下文不一致时直接拒绝，避免"从请求头指定他人身份"
    的越权路径。多用户阶段替换为真实鉴权依赖，签名保持不变。
    """
    settings = get_settings()
    if x_user_id is not None and x_user_id.strip() not in ("", str(settings.DEFAULT_USER_ID)):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": ErrorCode.UNAUTHORIZED, "message": "不能指定其他用户身份"},
        )
    return UserContext(user_id=settings.DEFAULT_USER_ID, is_authenticated=True)


def get_current_user_id(ctx: UserContext = None) -> int:  # type: ignore[assignment]
    """便捷依赖：只取 user_id。"""
    if ctx is None:  # pragma: no cover - 仅防御性分支
        return get_settings().DEFAULT_USER_ID
    return ctx.user_id
