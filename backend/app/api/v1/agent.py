"""Agent 单轮问答、持久会话及工具审计。"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from time import monotonic
from typing import Annotated
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import APIRouter, Depends, Header, Path, Query, Request, Response
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from app.agent.orchestrator import MAX_TOOL_CALLS, AgentOrchestrator, get_agent_orchestrator
from app.api.v1.deps import CurrentUser, DbSession
from app.core.db import SessionLocal
from app.core.errors import NotFoundError, ValidationAppError
from app.models.agent import AgentConversation, AgentMessage
from app.repository import agent as repo
from app.schemas.agent import (
    AgentChatRequest,
    AgentChatResponse,
    AgentToolCallOut,
    AgentVerificationItemOut,
    AgentVerificationOut,
    ConversationMessageOut,
    ConversationMessagePage,
    ConversationOut,
    ConversationPage,
    ConversationTurnOut,
    CreateConversationRequest,
    SendConversationMessageRequest,
    ToolAuditOut,
    ToolAuditPage,
    ToolAuditSummary,
)
from app.services import agent_conversations as service
from app.tools.registry import get_tool_registry

router = APIRouter(tags=["agent"])

OrchestratorDep = Annotated[AgentOrchestrator, Depends(get_agent_orchestrator)]

MAX_ID = 2**63 - 1
RecordId = Annotated[int, Path(ge=1, le=MAX_ID)]
BeforeId = Annotated[int | None, Query(ge=1, le=MAX_ID)]
PageLimit = Annotated[int, Query(ge=1, le=50)]
TURN_ERRORS = {
    "LLM_NOT_CONFIGURED": "尚未配置可用模型",
    "LLM_PROFILE_DISABLED": "当前路由的模型配置已停用",
    "LLM_PROFILE_NOT_FOUND": "当前路由的模型配置已不存在",
    "LLM_CAPABILITY_UNSUPPORTED": "当前模型缺少已验证的任务能力",
    "LLM_CONTEXT_EXCEEDED": "请求超出模型上下文或输出限制",
    "LLM_UPSTREAM_ERROR": "模型服务暂未返回可用回答",
    "LLM_BAD_RESPONSE": "模型返回的回答无法使用",
    "LLM_BUDGET_EXCEEDED": "日预算或月预算不足，模型调用已阻止",
    "LLM_BUDGET_UNAVAILABLE": "模型计价或预算台账暂不可用",
    "LLM_ATTEMPT_EXISTS": "该次模型请求已登记，请查询原请求",
    "INTERNAL_ERROR": "本次提问未能完成",
    "AGENT_OUTCOME_UNKNOWN": "本次提问的执行结果无法确认",
}


@router.post("/agent/chat", response_model=AgentChatResponse, summary="单轮只读问答（真实训练数据）")
def chat(
    user: CurrentUser, db: DbSession, payload: AgentChatRequest, orchestrator: OrchestratorDep,
    idempotency_key: Annotated[UUID | None, Header()] = None,
) -> AgentChatResponse:
    if idempotency_key is None:
        result = orchestrator.chat(user_ctx=user, db=db, message=payload.message)
    else:
        run_id = str(uuid5(NAMESPACE_URL, f"runnerdata:single:{idempotency_key}"))
        result = orchestrator.chat(user_ctx=user, db=db, message=payload.message, run_id=run_id)
    return AgentChatResponse(
        answer=result.answer,
        tool_calls=[
            AgentToolCallOut(
                name=trace.name,
                arguments=trace.arguments,
                ok=trace.ok,
                status=trace.status,
                duration_ms=trace.duration_ms,
                error_code=trace.error_code,
                error_message=trace.error_message,
            )
            for trace in result.tool_calls
        ],
        model=result.model,
        rounds=result.rounds,
        truncated_tool_calls=result.truncated_tool_calls,
        tool_call_limit=MAX_TOOL_CALLS,
        verification=AgentVerificationOut(
            status=result.verification.status,  # type: ignore[arg-type]
            figures_total=result.verification.figures_total,
            figures_verified=result.verification.figures_verified,
            figures_unverified=result.verification.figures_unverified,
            items=[
                AgentVerificationItemOut(
                    figure_id=item.figure_id,
                    label=item.label,
                    status=item.status,  # type: ignore[arg-type]
                    reason=item.reason,
                    display=item.display,
                )
                for item in result.verification.items
            ],
            message=result.verification.message,
        ),
    )


def _conversation(row: AgentConversation) -> ConversationOut:
    return ConversationOut(
        id=row.id, title=row.title, created_at=row.created_at.replace(tzinfo=UTC),
        updated_at=row.updated_at.replace(tzinfo=UTC),
        busy=row.active_request_key is not None and row.lease_until is not None and row.lease_until > service.utc_now(),
    )


def _message(row: AgentMessage, conversation: AgentConversation | None = None) -> ConversationMessageOut:
    state = service.visible_state(row, conversation)
    meta = row.meta_json if row.request_key and isinstance(row.meta_json, dict) else {}
    code = "AGENT_OUTCOME_UNKNOWN" if state == "unknown" else meta.get("error_code")
    code = code if isinstance(code, str) and code in TURN_ERRORS else None
    verification = meta.get("verification_status")
    structured = row.structured_json
    preview = structured.get("plan_preview") if state == "completed" and row.role == "assistant" \
        and isinstance(structured, dict) else None
    return ConversationMessageOut(
        id=row.id, conversation_id=row.conversation_id, request_key=row.request_key, role=row.role,
        state=state, content=row.content, created_at=row.created_at.replace(tzinfo=UTC),
        verification_status=verification if verification in ("verified", "partial", "failed", "not_applicable") else None,
        error_code=code, error_message=TURN_ERRORS.get(code) if code else None, plan_preview=preview,
    )


@router.post("/agent/conversations", status_code=201, response_model=ConversationOut)
def create_conversation(user: CurrentUser, payload: CreateConversationRequest | None = None) -> ConversationOut:
    return _conversation(service.create_conversation(user.user_id, payload.title if payload else None))


def _read_cursor(cursor: str | None) -> tuple[datetime, int] | None:
    if cursor is None:
        return None
    try:
        timestamp, raw_id = cursor.split("~")
        parsed = datetime.fromisoformat(timestamp)
        row_id = int(raw_id)
        if parsed.tzinfo is not None or not 1 <= row_id <= MAX_ID or parsed.isoformat() != timestamp:
            raise ValueError()
        return parsed, row_id
    except ValueError:
        raise ValidationAppError("会话分页游标无效") from None


@router.get("/agent/conversations", response_model=ConversationPage)
def list_conversations(
    user: CurrentUser, db: DbSession, limit: PageLimit = 20,
    cursor: Annotated[str | None, Query(max_length=64)] = None,
) -> ConversationPage:
    before = _read_cursor(cursor)
    rows = repo.conversations(user.user_id, db, limit + 1, before)
    if service.recover_visible(user.user_id, db, rows[:limit]):
        rows = repo.conversations(user.user_id, db, limit + 1, before)
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = f"{last.updated_at.isoformat()}~{last.id}"
    return ConversationPage(items=[_conversation(row) for row in rows[:limit]], next_cursor=next_cursor)


@router.get("/agent/conversations/{conversation_id}/messages", response_model=ConversationMessagePage)
def list_messages(
    conversation_id: RecordId, user: CurrentUser, db: DbSession, limit: PageLimit = 20,
    before_id: BeforeId = None, request_key: UUID | None = None,
) -> ConversationMessagePage:
    conversation, rows = service.history_page(
        user.user_id, db, conversation_id, limit, before_id=before_id,
        request_key=str(request_key) if request_key is not None else None,
    )
    next_id = rows[limit - 1].id if len(rows) > limit else None
    return ConversationMessagePage(
        items=[_message(row, conversation) for row in reversed(rows[:limit])], next_before_id=next_id,
    )


@router.post(
    "/agent/conversations/{conversation_id}/messages", response_model=ConversationTurnOut,
    responses={202: {"model": ConversationTurnOut, "description": "同一请求仍在执行"}},
)
def post_message(
    conversation_id: RecordId, payload: SendConversationMessageRequest, user: CurrentUser,
    orchestrator: OrchestratorDep, response: Response,
) -> ConversationTurnOut:
    turn, assistant = service.send_message(user, conversation_id, str(payload.request_key), payload.content, orchestrator)
    if assistant.state in service.IN_FLIGHT:
        response.status_code = 202
    return ConversationTurnOut(user_message_id=turn.user_message_id, assistant=_message(assistant))


_EVENT_POLL_SECONDS = 0.5
_EVENT_WINDOW_SECONDS = 30


def _turn_snapshot(user_id: int, conversation_id: int, request_key: str) -> dict:
    with SessionLocal() as db:
        conversation, rows = service.history_page(user_id, db, conversation_id, 2, request_key=request_key)
        assistant = next((row for row in rows if row.role == "assistant"), None)
        if assistant is None:
            raise NotFoundError("执行记录不存在")
        question = next((row for row in rows if row.role == "user"), None)
        message = _message(assistant, conversation)
        audits = repo.tool_calls(user_id, db, conversation_id, assistant.id)
        tools = [
            {
                "id": row.id,
                "tool_name": row.tool_name if row.tool_name in service.TOOL_NAMES else "unknown",
                "state": (
                    "unknown" if message.state == "unknown" and row.execution_state in service.IN_FLIGHT
                    else row.execution_state or ("unknown" if row.status == "timeout" else row.status)
                ),
            }
            for row in reversed(audits[:50])
        ]
        return {
            "assistant": message.model_dump(mode="json"),
            "user": _message(question).model_dump(mode="json") if question is not None else None,
            "tools": tools,
        }


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"


@router.get("/agent/conversations/{conversation_id}/turn-events", response_class=StreamingResponse)
async def turn_events(
    conversation_id: RecordId, request_key: UUID, user: CurrentUser, request: Request,
) -> StreamingResponse:
    """Observe an existing paid turn. Attaching or reconnecting never starts a model request."""
    args = (user.user_id, conversation_id, str(request_key))
    initial = await run_in_threadpool(_turn_snapshot, *args)

    async def events():
        snapshot = initial
        previous = None
        deadline = monotonic() + _EVENT_WINDOW_SECONDS
        while not await request.is_disconnected():
            if snapshot != previous:
                yield _sse("snapshot", snapshot)
                previous = snapshot
            if snapshot["assistant"]["state"] not in service.IN_FLIGHT:
                yield _sse("done", {"state": snapshot["assistant"]["state"]})
                return
            if monotonic() >= deadline:
                yield _sse("reconnect", {"request_key": str(request_key)})
                return
            await asyncio.sleep(_EVENT_POLL_SECONDS)
            try:
                snapshot = await run_in_threadpool(_turn_snapshot, *args)
            except NotFoundError:
                yield _sse("done", {"state": "unavailable"})
                return

    return StreamingResponse(events(), media_type="text/event-stream", headers={
        "Cache-Control": "no-store", "X-Accel-Buffering": "no",
    })


@router.get("/agent/messages/{message_id}/tool-calls", response_model=ToolAuditPage)
def tool_calls(
    message_id: RecordId, user: CurrentUser, db: DbSession,
    conversation_id: Annotated[int | None, Query(ge=1, le=MAX_ID)] = None,
    before_id: BeforeId = None,
) -> ToolAuditPage:
    assistant = repo.assistant(user.user_id, db, message_id, conversation_id=conversation_id)
    if assistant is None:
        raise NotFoundError("回答不存在")
    owner_session = repo.conversation(user.user_id, db, assistant.conversation_id)
    if owner_session is not None and service.recover_visible(user.user_id, db, [owner_session]):
        assistant = repo.assistant(user.user_id, db, message_id, conversation_id=conversation_id)
        if assistant is None:
            raise NotFoundError("回答不存在")
        owner_session = repo.conversation(user.user_id, db, assistant.conversation_id)
    rows = repo.tool_calls(user.user_id, db, assistant.conversation_id, assistant.id, before_id=before_id)
    items = []
    for row in reversed(rows[:50]):
        state = row.execution_state or ("unknown" if row.status == "timeout" else row.status)
        if state in service.IN_FLIGHT and service.visible_state(assistant, owner_session) == "unknown":
            state = "unknown"
        summary = None
        data = row.result_summary
        if row.execution_state and isinstance(data, dict):
            count = data.get("items_shown")
            if type(count) is int and count >= 0:
                summary = ToolAuditSummary(items_shown=count, truncated=data.get("truncated") is True)
        items.append(ToolAuditOut(
            id=row.id, assistant_message_id=assistant.id,
            tool_name=row.tool_name if row.tool_name in service.TOOL_NAMES else "unknown",
            state=state, duration_ms=row.duration_ms,
            error_code=row.error_code if row.error_code in service.TOOL_ERRORS else None,
            created_at=row.created_at.replace(tzinfo=UTC),
            started_at=row.started_at.replace(tzinfo=UTC) if row.started_at else None, summary=summary,
        ))
    return ToolAuditPage(items=items, next_before_id=rows[49].id if len(rows) > 50 else None)


@router.get("/agent/tools", summary="已注册工具清单（ToolRegistry 只读视图）")
def list_tools(user: CurrentUser) -> dict:
    registry = get_tool_registry()
    tools = registry.list_tools()
    return {"items": tools, "total": len(tools), "phase": "Agent MVP：白名单只读工具（无写入工具）"}
