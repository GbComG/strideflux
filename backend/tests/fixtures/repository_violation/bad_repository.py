"""扫描器自测样例：故意缺少 user_id 首参，用于证明静态扫描有效（不被运行时导入）。"""

from __future__ import annotations


def list_everything(limit: int = 10) -> list[int]:
    return list(range(limit))


def get_one(activity_id: int) -> int:
    return activity_id


def list_scoped(user_id: int, limit: int = 10) -> list[int]:
    return list(range(limit))
