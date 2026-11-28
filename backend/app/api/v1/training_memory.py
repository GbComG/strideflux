"""Owner-managed training memory, including review of Agent suggestions."""

from typing import Annotated

from fastapi import APIRouter, Path, Query

from app.api.v1.deps import CurrentUser, DbSession
from app.schemas.training_memory import CreateMemoryRequest, MemoryDecisionRequest, MemoryItem, MemoryKind, MemoryPage
from app.services import training_memory as service

router = APIRouter(prefix="/agent/memory", tags=["agent"])
_MAX_ID = 2**63 - 1


@router.get("", response_model=MemoryPage, summary="列出训练记忆及其历史版本")
def list_training_memory(
    user: CurrentUser, db: DbSession, kind: MemoryKind,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    before_id: Annotated[int | None, Query(ge=1, le=_MAX_ID)] = None,
) -> MemoryPage:
    return service.list_memory(user.user_id, db, kind, limit, before_id)


@router.post("", response_model=MemoryItem, status_code=201, summary="新增用户确认的训练记忆")
def create_training_memory(
    user: CurrentUser, db: DbSession, request: CreateMemoryRequest,
) -> MemoryItem:
    with db.begin():
        return service.create_memory(user.user_id, db, request)


@router.post("/{kind}/{id}/decision", response_model=MemoryItem, summary="确认、拒绝、编辑或删除训练记忆")
def decide_training_memory(
    user: CurrentUser, db: DbSession, kind: MemoryKind,
    id: Annotated[int, Path(ge=1, le=_MAX_ID)], request: MemoryDecisionRequest,
) -> MemoryItem:
    with db.begin():
        return service.decide_memory(user.user_id, db, kind, id, request)
