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
from pydantic import BaseModel, Field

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
    "LLM_ROUTE_MISSING": "模型配置已启用，但尚未分配为全局默认模型",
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
    q: Annotated[str | None, Query(max_length=64)] = None,
) -> ConversationPage:
    before = _read_cursor(cursor)
    rows = repo.conversations(user.user_id, db, limit + 1, before, query=(q or None))
    if service.recover_visible(user.user_id, db, rows[:limit]):
        rows = repo.conversations(user.user_id, db, limit + 1, before)
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = f"{last.updated_at.isoformat()}~{last.id}"
    return ConversationPage(items=[_conversation(row) for row in rows[:limit]], next_cursor=next_cursor)


class ConversationRename(BaseModel):
    title: str = Field(min_length=1, max_length=128)


@router.patch("/agent/conversations/{conversation_id}", response_model=ConversationOut,
              summary="重命名会话")
def rename_conversation(
    conversation_id: RecordId, user: CurrentUser, db: DbSession, payload: ConversationRename,
) -> ConversationOut:
    row = repo.rename_conversation(user.user_id, db, conversation_id, payload.title.strip())
    if row is None:
        raise NotFoundError("会话不存在")
    db.commit()
    return _conversation(row)


@router.delete("/agent/conversations/{conversation_id}", status_code=204, summary="删除会话及其消息")
def delete_conversation(conversation_id: RecordId, user: CurrentUser, db: DbSession) -> Response:
    if not repo.delete_conversation(user.user_id, db, conversation_id):
        raise NotFoundError("会话不存在")
    db.commit()
    return Response(status_code=204)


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
    return {"items": tools, "total": len(tools), "phase": "白名单工具：训练数据只读 + 训练资产（草稿写入，不自动生效）"}


# ---------------------------------------------------------------------------
# DSH 驱动的 Agent runs（Stage 3 收尾）
# 旧编排器（/agent/chat、/agent/conversations/*）保持可用，作为降级路径；
# 新产品路径走这两个端点：运行时事件逐条透传，状态全部来自真实事件。
# ---------------------------------------------------------------------------

from pydantic import BaseModel as _BaseModel  # noqa: E402


class AgentRunIn(_BaseModel):
    prompt: str
    session_id: str | None = None
    conversation_id: int | None = None
    time_zone: str | None = "Asia/Shanghai"


class AgentRunOut(_BaseModel):
    run_id: str
    session_id: str
    status: str
    finish_reason: str | None = None
    final_text: str = ""
    error: str | None = None
    events: list[dict] = []


def _facade_dep():
    from app.services.agent_facade import get_agent_facade

    return get_agent_facade()


@router.post("/agent/runs", response_model=AgentRunOut, status_code=202,
             summary="启动一次 DSH Agent 任务（自主规划 + 多轮工具调用）")
def start_run(user: CurrentUser, db: DbSession, payload: AgentRunIn) -> AgentRunOut:
    """提交任务并立即返回 run；执行状态通过 `/agent/runs/{run_id}/events` 订阅。"""
    from app.services.agent_runtime import ensure_runtime

    if not payload.prompt.strip():
        raise ValidationAppError("prompt 不能为空")
    try:
        ensure_runtime(user_id=user.user_id, db=db)
    except Exception as exc:  # noqa: BLE001 - 运行时不可用必须显式失败
        code = getattr(exc, "code", "DSH_RUNTIME_UNAVAILABLE")
        raise ValidationAppError("Agent 运行时不可用", detail={"code": code}) from exc
    run = _facade_dep().start_run(
        prompt=payload.prompt, session_id=payload.session_id,
        time_zone=payload.time_zone or "Asia/Shanghai",
        conversation_id=payload.conversation_id,
    )
    snapshot = run.snapshot()
    return AgentRunOut(**{key: snapshot[key] for key in (
        "run_id", "session_id", "status", "finish_reason", "final_text", "error")},
        events=snapshot["events"])


@router.get("/agent/runs/{run_id}", response_model=AgentRunOut, summary="查询任务状态与已完成事件")
def get_run(user: CurrentUser, run_id: str) -> AgentRunOut:
    run = _facade_dep().get(run_id)
    if run is None:
        raise NotFoundError("任务不存在")
    snapshot = run.snapshot()
    return AgentRunOut(**{key: snapshot[key] for key in (
        "run_id", "session_id", "status", "finish_reason", "final_text", "error")},
        events=snapshot["events"])


@router.get("/agent/runs/{run_id}/events", summary="订阅执行事件（SSE）", response_class=StreamingResponse)
async def stream_run_events(user: CurrentUser, run_id: str) -> StreamingResponse:
    facade = _facade_dep()
    if facade.get(run_id) is None:
        raise NotFoundError("任务不存在")

    def generate():
        for event in facade.iter_events(run_id):
            yield _sse("run", event)

    return StreamingResponse(generate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


class AgentRunList(_BaseModel):
    items: list[AgentRunOut] = []


# ---------------------------------------------------------------------------
# 权限模式与审批（第二阶段）
#
# 权限本身由 DSH 原生 permission-presets / fs-sandbox / user-approval 执行，
# 这两个端点只做：读当前模式、写模式（下一个任务生效）、应答一次审批。
# ---------------------------------------------------------------------------

class PermissionModeOut(_BaseModel):
    mode: str
    preset: str
    sandbox: str
    approval: str
    label: str
    description: str
    modes: list[dict] = []
    workspace: str
    workspace_is_default: bool = True
    pending_approvals: list[dict] = []
    restart_required: bool = False
    #: 本运行时是否存在"把审批送到前端"的通道；False 时界面不显示审批入口。
    approval_channel: bool = False
    #: 完全授权是否可发布（原生 danger-full-access 无法保护重要文件时为 False）。
    full_access_enabled: bool = False


class PermissionModeIn(_BaseModel):
    mode: str
    #: 可选：把授权目录换到用户选定的位置（绝对路径，必须已存在）。
    #: 传空字符串表示回到产品默认工作区（``<data-root>/dsh/workspace``）。
    workspace: str | None = None


def _permission_payload(user_id: int, db: DbSession) -> dict:
    from app.services import agent_permission as perm
    from app.services.agent_runtime import agent_workspace, data_root

    root = data_root()
    settings = perm.read_settings(root)
    mode = perm.normalize_mode(settings.get("mode"))
    spec = perm.MODES[mode]
    workspace = agent_workspace(root)
    default_workspace = root / "dsh" / "workspace"
    available = set(perm.release_modes())
    return {
        "mode": mode,
        "preset": spec["preset"],
        "sandbox": spec["sandbox"],
        "approval": spec["approval"],
        "label": spec["label"],
        "description": spec["description"],
        "modes": [item for item in perm.describe_modes() if item["mode"] in available],
        "workspace": str(workspace),
        "workspace_is_default": workspace == default_workspace,
        "pending_approvals": perm.get_broker().pending(),
        "approval_channel": bool(getattr(perm, "APPROVAL_CHANNEL_AVAILABLE", False)),
        "full_access_enabled": perm.full_access_enabled(),
    }


@router.get("/agent/permission", response_model=PermissionModeOut,
            summary="当前权限模式、授权范围与待审批请求")
def get_permission(user: CurrentUser, db: DbSession) -> PermissionModeOut:
    return PermissionModeOut(**_permission_payload(user.user_id, db))


@router.put("/agent/permission", response_model=PermissionModeOut,
            summary="切换权限模式（下一个任务生效）")
def set_permission(user: CurrentUser, db: DbSession, payload: PermissionModeIn) -> PermissionModeOut:
    """写入模式；引擎侧在下次启动/执行时按原生组合重建运行时。

    本运行时没有权限 RPC，Agent 创建时固化权限，所以这里返回
    ``restart_required`` 让界面明确告诉用户"下一个任务生效"，而不是假装即时生效。
    """
    from app.services import agent_permission as perm
    from app.services.agent_facade import get_agent_facade
    from app.services.agent_runtime import data_root

    if payload.mode not in perm.MODES:
        raise ValidationAppError("未知的权限模式", detail={"allowed": sorted(perm.MODES)})
    if payload.mode not in perm.release_modes():
        # 原生 danger-full-access 不围栏，而宿主拿不到每次写入的目的地 →
        # 数据库/密钥无法被可靠保护，因此该档位不对外发布。
        raise ValidationAppError(
            "完全授权模式未发布：当前运行时无法保护重要文件",
            detail={"code": "FULL_ACCESS_NOT_RELEASED"},
        )
    root = data_root()
    previous = perm.read_mode(root)
    previous_workspace = str(perm.read_settings(root).get("workspace") or "")
    chosen: str | None = None
    if payload.workspace is not None:
        chosen = _validate_workspace(payload.workspace.strip(), root)
    perm.write_mode(root, payload.mode,
                    workspace=chosen if chosen is not None else previous_workspace or None)
    running = None
    try:
        running = get_agent_facade().runtime()
    except Exception:  # noqa: BLE001 - 未启动时无需判断
        running = None
    mode_changed = previous != payload.mode
    workspace_changed = bool(chosen is not None and chosen != previous_workspace)
    restart = running is not None and (
        getattr(running, "permission_mode", None) != payload.mode or workspace_changed)
    body = _permission_payload(user.user_id, db)
    body["restart_required"] = bool(restart and (mode_changed or workspace_changed))
    return PermissionModeOut(**body)


def _validate_workspace(raw: str, root) -> str:
    """校验用户选定的授权目录。

    规则（与 `agent_permission`/`file_tools` 的保护名单一致，避免"换目录"变成扩权）：
    - 必须绝对路径且已存在、是目录；
    - 不能落在数据根（数据库、密钥、DSH home）或备份目录里；
    - 不能是 Windows 系统目录；
    - 空字符串 = 回到默认工作区。
    """
    from pathlib import Path as _Path

    from app.tools import file_tools

    if not raw:
        return ""
    path = _Path(raw).expanduser()
    if not path.is_absolute():
        raise ValidationAppError("授权目录必须是绝对路径")
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValidationAppError("授权目录不存在") from exc
    if not resolved.is_dir():
        raise ValidationAppError("授权目录不是文件夹")
    lowered = str(resolved).lower()
    guarded = [str(root / "dsh").lower(), str(root / "secure").lower(),
               str(root / "backups").lower()]
    if any(lowered == item or lowered.startswith(item + "\\") for item in guarded):
        raise ValidationAppError("不能把 RunnerData 自己的数据目录设为授权目录")
    if file_tools.is_protected(resolved / "probe.txt"):
        raise ValidationAppError("该位置属于受保护目录（系统目录/安装目录），不能作为授权目录")
    return str(resolved)


class WorkspacePickOut(_BaseModel):
    path: str
    valid: bool = True
    reason: str | None = None


_PICKER_SCRIPT = (
    "Add-Type -AssemblyName System.Windows.Forms;"
    "$f = New-Object System.Windows.Forms.FolderBrowserDialog;"
    "$f.Description = '选择 Agent 授权目录';"
    "$f.ShowNewFolderButton = $true;"
    "if ($f.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) "
    "{ [Console]::Out.Write($f.SelectedPath) }"
)


@router.post("/agent/workspace/pick", response_model=WorkspacePickOut,
             summary="打开 Windows 原生目录选择对话框（桌面本地调用）")
def pick_workspace(user: CurrentUser) -> WorkspacePickOut:
    """用系统原生文件夹对话框选目录，而不是让用户手打路径。

    对话框由后端在自己所在的桌面会话里弹出；无交互会话（服务/无头）下会超时，
    此时返回 409 `PICKER_UNAVAILABLE`，界面回退到手动输入——不假装选到了路径。
    """
    import os
    import subprocess
    import sys

    from app.core.errors import ConflictError

    if sys.platform != "win32" or os.environ.get("RUNNERDATA_DISABLE_PICKER"):
        raise ConflictError("当前环境无法弹出目录选择框", code="PICKER_UNAVAILABLE")
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", _PICKER_SCRIPT],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=180, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise ConflictError("目录选择框未在时限内返回", code="PICKER_UNAVAILABLE") from exc
    chosen = (done.stdout or "").strip()
    if not chosen:
        raise ConflictError("未选择目录", code="PICKER_CANCELLED")
    return WorkspacePickOut(path=chosen)


class ArtifactOpenIn(_BaseModel):
    path: str


@router.post("/agent/artifacts/open", summary="在资源管理器中定位 Agent 产出的文件")
def open_artifact(user: CurrentUser, payload: ArtifactOpenIn) -> dict:
    """只允许打开授权工作区内的真实文件，避免 Agent 产出的任意路径被当成"打开任意位置"的后门。"""
    import subprocess
    import sys
    from pathlib import Path as _Path

    from app.core.errors import ValidationAppError
    from app.services.agent_runtime import agent_workspace, data_root

    target = _Path(payload.path).expanduser()
    workspace = agent_workspace(data_root())
    try:
        resolved = target.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise NotFoundError("文件不存在") from exc
    try:
        resolved.relative_to(workspace.resolve(strict=False))
    except ValueError as exc:
        raise ValidationAppError("只能打开授权工作区内的文件") from exc
    if not resolved.is_file():
        raise ValidationAppError("目标不是文件")
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", str(resolved)],
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return {"opened": str(resolved), "directory": str(resolved.parent)}


class ApprovalDecisionIn(_BaseModel):
    decision: str = Field(default="deny", pattern="^(allow|deny)$")


@router.post("/agent/runs/{run_id}/approvals/{request_id}",
             summary="应答一次 Agent 审批请求（只覆盖本次操作）")
def decide_approval(user: CurrentUser, run_id: str, request_id: str,
                    payload: ApprovalDecisionIn) -> dict:
    from app.services import agent_permission as perm

    ok = perm.get_broker().decide(request_id, payload.decision)
    if not ok:
        raise NotFoundError("审批请求不存在或已结束")
    return {"request_id": request_id, "decision": payload.decision, "run_id": run_id}


@router.get("/agent/runs", response_model=AgentRunList, summary="最近的 Agent 任务（含重启前的历史记录）")
def list_runs(user: CurrentUser, limit: int = 20, conversation_id: int | None = None) -> AgentRunList:
    """按时间倒序列出最近任务；重启后仍可读到已落盘的执行记录。

    进程重启时未结束的任务会被标记为 `interrupted`——不伪装成"仍在运行"。
    """
    facade = _facade_dep()
    items = []
    for snapshot in facade.recent_runs(max(1, min(limit, 50)), conversation_id=conversation_id):
        items.append(AgentRunOut(**{key: snapshot.get(key) for key in (
            "run_id", "session_id", "status", "finish_reason", "final_text", "error")},
            events=[event for event in (snapshot.get("events") or []) if isinstance(event, dict)]))
    return AgentRunList(items=items)


# ---------------------------------------------------------------------------
# 预算与用量（工作台右栏用）：只读，直接读既有台账，不新增表。
# ---------------------------------------------------------------------------

class BudgetSummaryOut(_BaseModel):
    day_used: str
    day_limit: str
    day_reserved: str
    month_used: str
    month_limit: str
    month_reserved: str
    currency: str
    recent_requests: int


@router.get("/agent/budget", response_model=BudgetSummaryOut, summary="当日/当月预算与最近用量")
def budget_summary(user: CurrentUser, db: DbSession) -> BudgetSummaryOut:
    from datetime import UTC, datetime
    from decimal import Decimal

    from sqlalchemy import func, select

    from app.models.agent_budget import AgentBudgetCounter, AgentUsage
    from app.services.agent_budget_policy import from_units

    now = datetime.now(UTC).replace(tzinfo=None)
    day_key = now.date().isoformat()
    month_key = day_key[:7]
    rows = db.scalars(select(AgentBudgetCounter).where(
        AgentBudgetCounter.user_id == user.user_id,
        AgentBudgetCounter.period_key.in_([day_key, month_key]),
    )).all()
    by_period = {(row.period_type, row.period_key): row for row in rows}

    def amount(period_type: str, field: str) -> str:
        row = by_period.get((period_type, day_key if period_type == "day" else month_key))
        if row is None:
            return "0"
        value = getattr(row, field)
        return str(from_units(int(value))) if value else "0"

    recent = db.scalar(select(func.count(AgentUsage.id)).where(
        AgentUsage.user_id == user.user_id,
        AgentUsage.created_at >= datetime(now.year, now.month, now.day),
    )) or 0
    currency_row = next((row for row in rows if getattr(row, "budget_currency", None)), None)
    return BudgetSummaryOut(
        day_used=amount("day", "spent_units"), day_limit=amount("day", "limit_units"),
        day_reserved=amount("day", "reserved_units"),
        month_used=amount("month", "spent_units"), month_limit=amount("month", "limit_units"),
        month_reserved=amount("month", "reserved_units"),
        currency=getattr(currency_row, "budget_currency", None) or "CNY",
        recent_requests=int(recent),
    )
