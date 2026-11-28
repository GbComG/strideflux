"""首次启动初始化：默认用户 + 身体指标档案（幂等，不写任何训练数据）。

背景（2026-11-20 实测）：全新本地库迁移后 users 表为空，而导入 / 分析链路
全链路带 `user_id`，外键约束导致第一次导入直接 500（FOREIGN KEY constraint
failed on data_sources.user_id）。本模块在启动门禁完成迁移后补建默认用户，
让「装好就能导入」成立；已存在时不做任何改动。
"""

from __future__ import annotations

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.logging import get_logger
from app.repository import users as users_repo
from app.services import metric_registry

logger = get_logger("runnerdata.bootstrap")

_DEFAULT_PROFILE: dict[str, object] = {
    "display_name": "Runner",
    "timezone": "Asia/Shanghai",
    "hr_zone_model": "percent_max",
    "preferred_units": "metric",
    "week_start": 1,
    "exclude_simulated": 1,
}


def ensure_default_user(user_id: int | None = None) -> str:
    """确保默认用户与档案存在；返回 created / exists。"""
    target_id = user_id if user_id is not None else get_settings().DEFAULT_USER_ID
    with SessionLocal() as db:
        existed = users_repo.get_user(target_id, db) is not None
        users_repo.ensure_default_user(target_id, db, username="runner")
        if users_repo.get_profile(target_id, db) is None:
            users_repo.upsert_profile(target_id, db, dict(_DEFAULT_PROFILE))
        db.commit()
    state = "exists" if existed else "created"
    logger.info(
        "bootstrap_default_user",
        extra={"extra_fields": {"user_id": target_id, "state": state}},
    )
    return state


def ensure_metric_definitions() -> dict[str, str]:
    """注册正式指标定义（幂等，T09-R1）。

    冲突（同一 code+version 元数据不一致）会抛 ``MetricDefinitionConflict``，
    由调用方决定是否阻断；本函数只对自身初始化事务 commit，不触碰业务事务。
    """
    with SessionLocal() as db:
        outcomes = metric_registry.ensure_registered_definitions(db)
        db.commit()
    logger.info(
        "bootstrap_metric_definitions",
        extra={"extra_fields": {"outcomes": outcomes}},
    )
    return outcomes


__all__ = ["ensure_default_user", "ensure_metric_definitions"]
