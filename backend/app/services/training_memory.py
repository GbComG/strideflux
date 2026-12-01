"""Confirm and version durable training memory, without model-written facts."""

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy.orm import Session

from app.agent.training_memory import TrainingMemoryDraft, classify_memory_draft, parse_memory_draft
from app.core.errors import ConflictError, NotFoundError, ValidationAppError
from app.models.training_memory import TrainingProfileFact
from app.repository import agent as agent_repo
from app.repository import training_memory as repo
from app.schemas.training_memory import (
    CreateMemoryRequest,
    GoalDraft,
    MemoryDecisionRequest,
    MemoryDraft,
    MemoryItem,
    MemoryKind,
    MemoryPage,
    ReviewDraft,
)

_CONTEXT_SLOTS: tuple[tuple[MemoryKind, int], ...] = (("fact", 4), ("goal", 2), ("review", 2))
_CONTEXT_LIMIT_BYTES = 800
_PROPOSALS_PER_KEY = 10
_MAX_SUGGESTIONS_PER_TURN = 5
_CONFLICT = "AGENT_MEMORY_CONFLICT"
_STALE = "AGENT_MEMORY_STALE"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def _require_owner_lock(user_id: int, db: Session) -> None:
    if not repo.lock_owner(user_id, db):
        raise NotFoundError("记忆不存在")


def _draft_kind(draft: MemoryDraft) -> MemoryKind:
    if isinstance(draft, GoalDraft):
        return "goal"
    if isinstance(draft, ReviewDraft):
        return "review"
    return "fact"


def _review_key(draft: ReviewDraft) -> str:
    return f"{draft.period_type}:{draft.period_start.isoformat()}:{draft.period_end.isoformat()}"


def _read_draft(kind: MemoryKind, payload: dict) -> MemoryDraft:
    if kind == "goal":
        return GoalDraft.model_validate(payload)
    if kind == "review":
        return ReviewDraft.model_validate(payload)
    return parse_memory_draft(payload)


def _item(kind: MemoryKind, row: repo.MemoryRow) -> MemoryItem:
    return MemoryItem(
        id=row.id,
        kind=kind,
        key=row.memory_key,
        version=row.version,
        state=row.status,
        source=row.source,
        source_conversation_id=row.source_conversation_id,
        source_message_id=row.source_message_id,
        created_at=row.created_at.replace(tzinfo=UTC),
        decided_at=row.decided_at.replace(tzinfo=UTC) if row.decided_at else None,
        draft=_read_draft(kind, row.value_json),
    )


def list_memory(
    user_id: int, db: Session, kind: MemoryKind, limit: int, before_id: int | None,
) -> MemoryPage:
    rows = repo.page(user_id, db, kind, limit + 1, before_id)
    return MemoryPage(
        items=[_item(kind, row) for row in rows[:limit]],
        next_before_id=rows[limit - 1].id if len(rows) > limit else None,
    )


def _accepted_version(user_id: int, db: Session, kind: MemoryKind, key: str) -> int | None:
    # Include deleted versions so an intervening create/delete cannot make a proposal current again.
    row = repo.latest_accepted_for_update(user_id, db, kind, key)
    return row.version if row is not None else None


def _next_version(user_id: int, db: Session, kind: MemoryKind, key: str) -> int:
    return (repo.last_version_for_update(user_id, db, kind, key) or 0) + 1


def _replace_active(db: Session, row: repo.MemoryRow | None) -> None:
    if row is not None:
        row.status = "superseded"
        row.active_slot = None
        # Free the unique active slot before inserting or activating its replacement.
        db.flush()


def _new_user_version(
    user_id: int, db: Session, kind: MemoryKind, key: str, draft: MemoryDraft, base_version: int | None,
    *, status: Literal["confirmed", "deleted"] = "confirmed",
) -> repo.MemoryRow:
    now = _now()
    row = repo.new_row(
        user_id, kind,
        memory_key=key, version=_next_version(user_id, db, kind, key), status=status,
        source="user", value_json=draft.model_dump(mode="json"),
        active_slot=1 if status == "confirmed" else None, base_version=base_version,
        created_at=now, decided_at=now,
    )
    db.add(row)
    db.flush()
    return row


def create_memory(user_id: int, db: Session, request: CreateMemoryRequest) -> MemoryItem:
    _require_owner_lock(user_id, db)
    kind, draft = request.kind, request.draft
    if isinstance(draft, GoalDraft):
        key = uuid4().hex
    elif isinstance(draft, ReviewDraft):
        key = _review_key(draft)
    else:
        key = draft.fact_key
    current = repo.active_for_update(user_id, db, kind, key)
    if current is not None:
        raise ConflictError("该记忆已有确认版本，请从现有条目编辑", code=_CONFLICT)
    row = _new_user_version(user_id, db, kind, key, draft, _accepted_version(user_id, db, kind, key))
    return _item(kind, row)


def _verify_edit(kind: MemoryKind, key: str, draft: MemoryDraft) -> None:
    if _draft_kind(draft) != kind:
        raise ValidationAppError("编辑内容与记忆类别不符")
    if isinstance(draft, ReviewDraft) and _review_key(draft) != key:
        raise ValidationAppError("复盘周期不可修改，请为新周期新增复盘")
    if kind == "fact" and getattr(draft, "fact_key", None) != key:
        raise ValidationAppError("档案事实字段不可修改")


def _delete_memory(user_id: int, db: Session, kind: MemoryKind, row: repo.MemoryRow) -> MemoryItem:
    latest = repo.latest_accepted_for_update(user_id, db, kind, row.memory_key)
    if latest is not None and latest.status == "deleted" and (
        latest.id == row.id or latest.base_version == row.version
    ):
        return _item(kind, latest)
    if row.status != "confirmed" or latest is None or latest.id != row.id:
        raise ConflictError("记忆状态已变化，请刷新后再操作", code=_STALE)
    draft = _read_draft(kind, row.value_json)
    _replace_active(db, row)
    tombstone = _new_user_version(user_id, db, kind, row.memory_key, draft, row.version, status="deleted")
    return _item(kind, tombstone)


def decide_memory(
    user_id: int, db: Session, kind: MemoryKind, row_id: int, request: MemoryDecisionRequest,
) -> MemoryItem:
    _require_owner_lock(user_id, db)
    row = repo.record_for_update(user_id, db, kind, row_id)
    if row is None:
        raise NotFoundError("记忆不存在")
    action = request.action
    if action == "delete":
        return _delete_memory(user_id, db, kind, row)
    terminal_for_action = {"confirm": "confirmed", "reject": "rejected"}
    if row.status == terminal_for_action.get(action):
        return _item(kind, row)
    if action == "reject" and row.status == "proposed":
        row.status, row.decided_at = "rejected", _now()
        return _item(kind, row)
    if row.status != "proposed" and (row.status != "confirmed" or action != "edit"):
        raise ConflictError("记忆状态已变化，请刷新后再操作", code=_STALE)
    if action not in ("confirm", "edit"):
        raise ConflictError("当前记忆无法执行该操作", code=_CONFLICT)

    key = row.memory_key
    base_version = _accepted_version(user_id, db, kind, key)
    expected = row.base_version if row.status == "proposed" else row.version
    if base_version != expected:
        raise ConflictError("建议或档案版本已过期，请刷新后再操作", code=_STALE)
    if request.draft is not None:
        _verify_edit(kind, key, request.draft)
    active = repo.active_for_update(user_id, db, kind, key)

    if action == "confirm":
        _replace_active(db, active)
        row.status, row.active_slot, row.decided_at = "confirmed", 1, _now()
        return _item(kind, row)
    assert request.draft is not None
    if row.status == "proposed":
        row.status, row.decided_at = "rejected", _now()
    _replace_active(db, active)
    return _item(kind, _new_user_version(user_id, db, kind, key, request.draft, base_version))


def accepted_fact_versions(user_id: int, db: Session) -> dict[str, int]:
    """Capture the user's fact lineage before the model reads memory context."""
    return repo.accepted_fact_versions(user_id, db)


def confirmed_context(user_id: int, db: Session) -> list[dict[str, Any]]:
    """Read a bounded set of current, user-confirmed values without audit metadata."""
    items: list[dict[str, Any]] = []
    remaining = _CONTEXT_LIMIT_BYTES - 2
    for kind, limit in _CONTEXT_SLOTS:
        for row in repo.confirmed_rows(user_id, db, kind, limit):
            item = {
                "kind": kind, "key": row.memory_key,
                "draft": _read_draft(kind, row.value_json).model_dump(mode="json"),
            }
            if kind == "goal":
                item["goal_id"] = row.id
            size = len(json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            if size + bool(items) <= remaining:
                remaining -= size + bool(items)
                items.append(item)
    return items


def store_model_suggestions(
    user_id: int, db: Session, conversation_id: int, assistant_id: int,
    drafts: Sequence[TrainingMemoryDraft], expected_versions: Mapping[str, int],
) -> int:
    """Stage proposals on the caller's current turn transaction, never committing independently."""
    if not drafts:
        return 0
    assistant = agent_repo.assistant(user_id, db, assistant_id, conversation_id=conversation_id)
    if assistant is None:
        raise NotFoundError("消息不存在")
    if assistant.state != "completed" or not assistant.content:
        raise ConflictError("仅已完成的回答可提出记忆建议", code=_CONFLICT)
    _require_owner_lock(user_id, db)
    count = 0
    seen: set[str] = set()
    for draft in drafts[:_MAX_SUGGESTIONS_PER_TURN]:
        key = draft.fact_key
        if key in seen:
            continue
        seen.add(key)
        base_version = _accepted_version(user_id, db, "fact", key)
        if base_version != expected_versions.get(key):
            continue
        active = repo.active_for_update(user_id, db, "fact", key)
        confirmed = parse_memory_draft(active.value_json) if active is not None else None
        if classify_memory_draft(draft, confirmed) == "unchanged":
            continue
        pending = repo.pending_facts_for_update(user_id, db, key, base_version, _PROPOSALS_PER_KEY)
        payload = draft.model_dump(mode="json")
        if len(pending) == _PROPOSALS_PER_KEY or any(row.value_json == payload for row in pending):
            continue
        db.add(TrainingProfileFact(
            user_id=user_id, memory_key=key, version=_next_version(user_id, db, "fact", key),
            base_version=base_version, status="proposed", source="agent_inferred", value_json=payload,
            source_conversation_id=conversation_id, source_message_id=assistant_id, created_at=_now(),
        ))
        count += 1
    if count:
        db.flush()
    return count


def propose_fact_from_agent(
    user_id: int, db: Session, *, fact_key: str, value: object,
) -> dict:
    """让 **DSH 侧 Agent** 通过工具调用提出一条档案事实（proposed，不生效）。

    为什么需要这个入口（2026-11-30 审计）：历史实现里记忆建议是走
    `/agent/conversations` 的 JSON 旁路（模型在回答里塞 `memory_suggestions`），
    而产品现在跑在 DSH runtime 的 `/agent/runs` 上——那条链路**从不解析**这个旁路，
    所以 `training_profile_facts` 一直是 0 行。DSH Agent 只会用工具，不会塞 JSON。

    语义与 `store_model_suggestions` 保持一致：
    - 只写 `status="proposed"` + `source="agent_inferred"`，**必须用户确认才生效**；
    - 与已确认值相同则忽略（返回 `unchanged`）；
    - 同一字段最多保留 `_PROPOSALS_PER_KEY` 条待确认，重复内容不重复写。

    返回：`{"stored": bool, "reason": str, "fact_key": str, "version": int|None}`
    """
    from app.agent.training_memory import classify_memory_draft, parse_memory_draft

    _require_owner_lock(user_id, db)
    try:
        draft = parse_memory_draft({"fact_key": fact_key, "value": value})
    except Exception as exc:  # noqa: BLE001 - 校验失败要变成可读错误
        raise ValidationAppError(f"档案事实不合法：{exc}") from exc

    key = draft.fact_key
    base_version = _accepted_version(user_id, db, "fact", key)
    active = repo.active_for_update(user_id, db, "fact", key)
    confirmed = parse_memory_draft(active.value_json) if active is not None else None
    if classify_memory_draft(draft, confirmed) == "unchanged":
        return {"stored": False, "reason": "unchanged", "fact_key": key, "version": None}

    pending = repo.pending_facts_for_update(user_id, db, key, base_version, _PROPOSALS_PER_KEY)
    payload = draft.model_dump(mode="json")
    if any(row.value_json == payload for row in pending):
        return {"stored": False, "reason": "duplicate_proposal", "fact_key": key, "version": None}
    if len(pending) >= _PROPOSALS_PER_KEY:
        return {"stored": False, "reason": "too_many_pending", "fact_key": key, "version": None}

    version = _next_version(user_id, db, "fact", key)
    db.add(TrainingProfileFact(
        user_id=user_id, memory_key=key, version=version, base_version=base_version,
        status="proposed", source="agent_inferred", value_json=payload, created_at=_now(),
    ))
    db.flush()
    return {"stored": True, "reason": "proposed", "fact_key": key, "version": version}
