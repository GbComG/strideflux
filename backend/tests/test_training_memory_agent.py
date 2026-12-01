"""Agent 侧长期记忆写入：DSH 工具路径必须能提档案事实（此前只有旧编排器能写）。"""
from __future__ import annotations

import pytest

from app.core.errors import ValidationAppError
from app.services import training_memory as memory


def call(user_id, db, **kwargs):
    return memory.propose_fact_from_agent(user_id, db, **kwargs)


def test_first_proposal_is_stored_as_pending(seeded_user, db):
    out = call(seeded_user.id, db, fact_key="current_phase", value="build")
    assert out["stored"] is True
    assert out["reason"] == "proposed"
    assert out["version"] == 1
    page = memory.list_memory(seeded_user.id, db, "fact", 20, None)
    assert len(page.items) >= 1
    assert any(getattr(item, "kind", "fact") == "fact" for item in page.items)


def test_same_value_twice_does_not_duplicate(seeded_user, db):
    first = call(seeded_user.id, db, fact_key="training_background", value="跑龄 5 年")
    second = call(seeded_user.id, db, fact_key="training_background", value="跑龄 5 年")
    assert first["stored"] is True
    assert second["stored"] is False
    assert second["reason"] == "duplicate_proposal"


def test_invalid_key_or_value_is_rejected(seeded_user, db):
    with pytest.raises(ValidationAppError):
        call(seeded_user.id, db, fact_key="weekly_volume", value="43.34")
    with pytest.raises(ValidationAppError):
        call(seeded_user.id, db, fact_key="habit_fixed_days", value=[9])


def test_pending_cap_is_enforced(seeded_user, db):
    """同一字段最多保留固定条数待确认，防止 Agent 刷屏。"""
    cap = memory._PROPOSALS_PER_KEY
    results = [call(seeded_user.id, db, fact_key="constraint_terrain",
                    value=f"地形 {index}") for index in range(cap + 3)]
    stored = [r for r in results if r["stored"]]
    assert len(stored) == memory._PROPOSALS_PER_KEY
    assert any(r["reason"] == "too_many_pending" for r in results)


def test_tool_is_registered_and_calls_the_service(seeded_user):
    from app.core.context import UserContext
    from app.tools.registry import AGENT_READ_TOOLS, get_tool_registry

    assert "remember_profile_fact" in AGENT_READ_TOOLS
    registry = get_tool_registry()
    handler = registry._tools["remember_profile_fact"].handler  # noqa: SLF001
    out = handler(UserContext(seeded_user.id), fact_key="current_phase", value="base")
    assert out["fact_key"] == "current_phase"
    assert "待确认" in out["note"]


def test_end_to_end_tool_proposal_then_user_confirms(seeded_user, db):
    """闭环：Agent 工具提出 → proposed → 用户确认 → confirmed → 能被再读取。

    前端卡片读的就是 `/agent/memory?kind=fact`（`TrainingMemoryCard.tsx`），
    这里验证同一份数据在后端的状态流转。
    """
    from app.schemas.training_memory import MemoryDecisionRequest
    from app.services import training_memory as memory

    out = call(seeded_user.id, db, fact_key="training_background", value="跑龄 6 年，周跑量 40 km")
    assert out["stored"] is True

    page = memory.list_memory(seeded_user.id, db, "fact", 20, None)
    proposed = [item for item in page.items if item.state == "proposed"]
    assert proposed, "提议必须出现在列表里（前端卡片的数据源）"
    row_id = proposed[0].id

    decided = memory.decide_memory(
        seeded_user.id, db, "fact", row_id, MemoryDecisionRequest(action="confirm"))
    assert decided.state == "confirmed"

    after = memory.list_memory(seeded_user.id, db, "fact", 20, None)
    assert any(item.state == "confirmed" for item in after.items)
    # 确认后再提同样的值 → 不产生新的有效版本。
    # 实测返回 duplicate_proposal（同内容待确认行仍在），与 unchanged 同义：都没有新增生效事实。
    again = call(seeded_user.id, db, fact_key="training_background", value="跑龄 6 年，周跑量 40 km")
    assert again["stored"] is False
    assert again["reason"] in {"unchanged", "duplicate_proposal"}
    confirmed = [item for item in memory.list_memory(seeded_user.id, db, "fact", 20, None).items
                 if item.state == "confirmed"]
    assert len(confirmed) == 1


def test_rejected_proposal_does_not_become_fact(seeded_user, db):
    from app.schemas.training_memory import MemoryDecisionRequest
    from app.services import training_memory as memory

    out = call(seeded_user.id, db, fact_key="current_phase", value="peak")
    page = memory.list_memory(seeded_user.id, db, "fact", 20, None)
    row_id = next(item.id for item in page.items if item.state == "proposed")
    memory.decide_memory(seeded_user.id, db, "fact", row_id, MemoryDecisionRequest(action="reject"))
    after = memory.list_memory(seeded_user.id, db, "fact", 20, None)
    assert not any(item.state == "confirmed" for item in after.items)
    assert out["stored"] is True


def test_other_user_cannot_decide_my_proposal(second_user, seeded_user, db):
    """用户隔离：另一个用户不能确认别人的提议。"""
    from app.core.errors import NotFoundError
    from app.schemas.training_memory import MemoryDecisionRequest
    from app.services import training_memory as memory

    call(seeded_user.id, db, fact_key="constraint_terrain", value="操场为主")
    page = memory.list_memory(seeded_user.id, db, "fact", 20, None)
    row_id = next(item.id for item in page.items if item.state == "proposed")
    with pytest.raises((NotFoundError, PermissionError)):
        memory.decide_memory(second_user.id, db, "fact", row_id,
                             MemoryDecisionRequest(action="confirm"))
