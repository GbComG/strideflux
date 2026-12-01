"""回归：API 创建的计划，Agent 工具必须读得到（此前计划双存储，工具只看文件资产）。"""
from __future__ import annotations

from datetime import date

import pytest

from app.core.context import UserContext
from app.schemas.training_plans import PlanPreviewRequest, SavePlanAction
from app.services.training_plans import apply_plan_action, issue_plan_approval, preview_training_plan
from app.tools.registry import get_tool_registry

DRAFT = {
    "title": "双存储回归计划",
    "cycle_phase": "build",
    "weeks": [{
        "week_start": "2026-11-23", "week_end": "2026-11-29", "volume_target_m": 45000,
        "sessions": [
            {"session_date": "2026-11-24", "session_type": "running", "target_distance_m": 10000},
            {"session_date": "2026-11-29", "session_type": "running", "target_distance_m": 16000},
        ],
    }],
}


def _create_plan(user_id, db) -> int:
    from uuid import uuid4

    draft = PlanPreviewRequest(**DRAFT)
    preview_training_plan(user_id, db, draft)
    intent = SavePlanAction(action="save", request_key=uuid4(), draft=draft)
    approval = issue_plan_approval(user_id, db, intent)
    db.flush()                     # 与路由里的 commit 等价：授权行必须对后续查询可见
    plan = apply_plan_action(user_id, db, intent, getattr(approval.approval_token, "get_secret_value", lambda: approval.approval_token)())
    return plan.id


def test_plan_read_falls_back_to_database(db, seeded_user):
    plan_id = _create_plan(seeded_user.id, db)
    db.commit()

    registry = get_tool_registry()
    result = registry.execute("plan_read", UserContext(seeded_user.id), plan_id=str(plan_id))
    assert result.ok, result.error_message
    assert result.data["source"] == "database"
    assert result.data["plan_id"] == plan_id
    assert result.data["title"] == DRAFT["title"]
    assert len(result.data["weeks"]) == 1
    assert len(result.data["weeks"][0]["sessions"]) == 2


def test_plan_read_unknown_id_reports_clearly(db, seeded_user):
    registry = get_tool_registry()
    result = registry.execute("plan_read", UserContext(seeded_user.id), plan_id="999999")
    assert not result.ok
    assert result.error_code in {"NOT_FOUND", "VALIDATION_ERROR", "ASSET_ERROR", "INTERNAL_ERROR"}


def test_plan_read_does_not_leak_other_users_plan(db, seeded_user, second_user):
    plan_id = _create_plan(seeded_user.id, db)
    db.commit()
    registry = get_tool_registry()
    result = registry.execute("plan_read", UserContext(second_user.id), plan_id=str(plan_id))
    assert not result.ok
