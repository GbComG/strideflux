"""仓储层公共约束（D-21）。

规则：所有仓储方法的第一个位置参数必须是 `user_id: int`。
`tests/test_repository_signature.py` 与 `scripts/scan_repository_user_id.py`
会静态扫描本包内全部公开函数，缺 user_id 即失败。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import Select


def scoped(user_id: int, select_stmt: Select[Any], model: Any) -> Select[Any]:
    """给查询加 user_id 作用域；模型没有 user_id 列时显式报错，避免漏 scope。"""
    column = getattr(model, "user_id", None)
    if column is None:
        raise TypeError(f"{model.__name__} 没有 user_id 列，需显式指定作用域列")
    return select_stmt.where(column == user_id)
