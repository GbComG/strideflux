"""Durable turn admission and publication in short database transactions."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agent.orchestrator import AgentChatResult, AgentOrchestrator, ToolAttempt, ToolCallTrace
from app.core.context import UserContext
from app.core.db import SessionLocal
from app.core.errors import AppError, ConflictError, DatabaseUnavailableError, ErrorCode, NotFoundError
from app.core.logging import get_logger
from app.models.agent import AgentConversation, AgentMessage, AgentToolCall
from app.repository import agent as repo
from app.services import training_memory
from app.services.training_plans import preview_training_plan
from app.tools.registry import AGENT_READ_TOOLS

LEASE = timedelta(minutes=5)
LEASE_RENEWAL_SECONDS = 30
HISTORY_TURNS = 6
HISTORY_CHARS = 6_000
IN_FLIGHT = {"pending", "running"}
TOOL_NAMES = AGENT_READ_TOOLS
TOOL_TERMINAL = {"ok", "error", "denied", "rejected", "cancelled"}
TOOL_ERRORS = {
    "FORBIDDEN", "NOT_FOUND", "UNAUTHORIZED", "VALIDATION_ERROR", "INPUT_LIMIT_EXCEEDED",
    "OUTPUT_LIMIT_EXCEEDED", "RATE_LIMITED", "TOOL_CLOSED", "TOOL_CONFIGURATION_CHANGED",
    "TOOL_EXECUTOR_LOST", "TOOL_EXECUTION_NOT_ADMITTED", "TOOL_OUTCOME_UNKNOWN", "TOOL_CANCELLED", "TOOL_TIMEOUT",
    "TOOL_WAIT_INTERRUPTED", "INTERNAL_ERROR",
}
logger = get_logger("runnerdata.agent")


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def _owned(
    user_id: int, db: Session, conversation_id: int, *, lock: bool = False,
) -> AgentConversation:
    query = repo.lock_conversation if lock else repo.conversation
    row = query(user_id, db, conversation_id)
    if row is None:
        raise NotFoundError("会话不存在")
    return row


def create_conversation(user_id: int, title: str | None) -> AgentConversation:
    now = utc_now()
    try:
        with SessionLocal.begin() as db:
            row = AgentConversation(user_id=user_id, title=title, created_at=now, updated_at=now)
            db.add(row)
        return row
    except SQLAlchemyError:
        raise DatabaseUnavailableError("暂时无法保存会话") from None


@dataclass(frozen=True)
class Turn:
    user_id: int
    conversation_id: int
    request_key: str
    user_message_id: int
    assistant_message_id: int


def _recover(db: Session, row: AgentConversation, now: datetime) -> None:
    if row.active_request_key is None or (row.lease_until is not None and row.lease_until > now):
        return
    for message in repo.messages(row.user_id, db, row.id, 2, request_key=row.active_request_key):
        if message.role == "assistant" and message.state in IN_FLIGHT:
            _mark_unknown(message)
            _settle_open_audits(db, row.user_id, row.id, message.id)
    row.active_request_key = None
    row.lease_until = None
    row.updated_at = AgentConversation.updated_at


def _mark_unknown(message: AgentMessage) -> None:
    message.state = "unknown"
    message.meta_json = {"error_code": "AGENT_OUTCOME_UNKNOWN"}


def recover_visible(user_id: int, db: Session, conversations: list[AgentConversation]) -> bool:
    """Persist expired executions on owner-scoped reads without turning an old snapshot into a writer."""
    now = utc_now()
    candidates = sorted(
        row.id for row in conversations
        if row.active_request_key is not None and (row.lease_until is None or row.lease_until <= now)
    )
    if not candidates:
        return False
    db.rollback()
    try:
        for conversation_id in candidates:
            with SessionLocal.begin() as transaction:
                row = repo.lock_conversation(user_id, transaction, conversation_id)
                if row is not None:
                    _recover(transaction, row, utc_now())
    except SQLAlchemyError:
        raise DatabaseUnavailableError("暂时无法恢复会话执行状态") from None
    return True


def _admit(
    user_id: int, conversation_id: int, request_key: str, content: str,
) -> tuple[Turn, AgentMessage | None]:
    with SessionLocal.begin() as db:
        row = _owned(user_id, db, conversation_id, lock=True)
        now = utc_now()
        _recover(db, row, now)
        existing = repo.messages(user_id, db, conversation_id, 2, request_key=request_key)
        if existing:
            messages = {message.role: message for message in existing}
            user, assistant = messages.get("user"), messages.get("assistant")
            if user is not None and user.content != content:
                raise ConflictError("该请求标识已用于其他消息", code="AGENT_REQUEST_CONFLICT")
            if user is None or assistant is None or user.id >= assistant.id:
                raise ConflictError("原请求的消息记录不完整，无法确认执行结果", code="AGENT_TURN_INCOMPLETE")
            if visible_state(assistant, row) == "unknown" and assistant.state != "unknown":
                _mark_unknown(assistant)
                _settle_open_audits(db, user_id, conversation_id, assistant.id)
                if row.active_request_key == request_key:
                    row.active_request_key = None
                    row.lease_until = None
                    row.updated_at = AgentConversation.updated_at
            return Turn(user_id, conversation_id, request_key, user.id, assistant.id), assistant
        if row.active_request_key is not None:
            raise ConflictError("该会话已有提问正在执行", code="AGENT_CONVERSATION_BUSY")
        row.active_request_key = request_key
        row.lease_until = now + LEASE
        row.updated_at = now
        user = AgentMessage(
            conversation_id=conversation_id, request_key=request_key, role="user",
            content=content, state="completed", created_at=now,
        )
        db.add(user)
        db.flush()
        assistant = AgentMessage(
            conversation_id=conversation_id, request_key=request_key, role="assistant",
            state="pending", created_at=now,
        )
        db.add(assistant)
        db.flush()
        return Turn(user_id, conversation_id, request_key, user.id, assistant.id), None


def _active(db: Session, turn: Turn) -> tuple[AgentConversation, AgentMessage]:
    row = _owned(turn.user_id, db, turn.conversation_id, lock=True)
    message = repo.assistant(turn.user_id, db, turn.assistant_message_id, conversation_id=turn.conversation_id)
    if (
        message is None or message.request_key != turn.request_key or message.state not in IN_FLIGHT
        or row.active_request_key != turn.request_key or row.lease_until is None or row.lease_until <= utc_now()
    ):
        raise ConflictError("本次执行已失效，请按原请求标识读取记录", code="AGENT_OUTCOME_UNKNOWN")
    return row, message


def _start(turn: Turn) -> None:
    with SessionLocal.begin() as db:
        _, assistant = _active(db, turn)
        assistant.state = "running"


def model_history(turn: Turn) -> list[dict[str, str]]:
    with SessionLocal() as db:
        pairs = repo.completed_turns(turn.user_id, db, turn.conversation_id, turn.user_message_id, HISTORY_TURNS)
    selected = []
    remaining = HISTORY_CHARS
    for question, answer in pairs:
        if not answer.strip():
            continue
        size = len(question) + len(answer)
        if size > remaining:
            break
        selected.append((question, answer))
        remaining -= size
    return [
        message for question, answer in reversed(selected)
        for message in ({"role": "user", "content": question}, {"role": "assistant", "content": answer})
    ]


def history_page(
    user_id: int, db: Session, conversation_id: int, limit: int,
    *, before_id: int | None = None, request_key: str | None = None,
) -> tuple[AgentConversation, list[AgentMessage]]:
    row = _owned(user_id, db, conversation_id)
    if recover_visible(user_id, db, [row]):
        row = _owned(user_id, db, conversation_id)
    return row, repo.messages(
        user_id, db, conversation_id, limit + 1, before_id=before_id, request_key=request_key,
    )


def visible_state(message: AgentMessage, conversation: AgentConversation | None = None) -> str:
    if message.role == "assistant" and message.state == "completed" and not (message.content or "").strip():
        return "unknown"
    if message.state in IN_FLIGHT and conversation is not None:
        if (
            conversation.active_request_key != message.request_key
            or conversation.lease_until is None or conversation.lease_until <= utc_now()
        ):
            return "unknown"
    return message.state or "legacy"


def _settle_open_audits(db: Session, user_id: int, conversation_id: int, assistant_id: int) -> None:
    for audit in repo.tool_calls(user_id, db, conversation_id, assistant_id):
        if audit.execution_state in IN_FLIGHT:
            audit.execution_state = "unknown"
            audit.status = "error"
            audit.error_code = "TOOL_OUTCOME_UNKNOWN"


@dataclass(frozen=True)
class AuditHooks:
    turn: Turn

    def before_model(self) -> None:
        with SessionLocal.begin() as db:
            row, _ = _active(db, self.turn)
            row.lease_until = utc_now() + LEASE
            # Keep list ordering tied to visible state transitions.
            row.updated_at = AgentConversation.updated_at

    def prepare_tool(self, name: str, logical_key: str | None = None) -> ToolAttempt:
        with SessionLocal.begin() as db:
            _, assistant = _active(db, self.turn)
            if logical_key is not None:
                turn = self.turn
                previous = repo.tool_calls(
                    turn.user_id, db, turn.conversation_id, assistant.id, logical_key=logical_key,
                )
                if previous:
                    return ToolAttempt(previous[0].id, previous[0].execution_state or "unknown")
            # All creators and workers acquire the same owner-scoped conversation lock.
            audit = AgentToolCall(
                message_id=assistant.id, tool_name=name if name in TOOL_NAMES else "unknown",
                status="error", execution_state="pending", created_at=utc_now(),
                args_json={"logical_key": logical_key} if logical_key is not None else None,
            )
            db.add(audit)
            db.flush()
            return ToolAttempt(audit.id)

    def _get(self, db: Session, audit_id: int) -> AgentToolCall | None:
        turn = self.turn
        records = repo.tool_calls(turn.user_id, db, turn.conversation_id, turn.assistant_message_id, audit_id=audit_id)
        return records[0] if records else None

    def enter_tool(self, audit_id: int) -> bool:
        try:
            with SessionLocal.begin() as db:
                _active(db, self.turn)
                audit = self._get(db, audit_id)
                if audit is None or audit.execution_state != "pending":
                    return False
                audit.execution_state = "running"
                audit.started_at = utc_now()
            return True
        except (SQLAlchemyError, AppError):
            return False

    def finish_tool(self, audit_id: int, trace: ToolCallTrace, payload: dict) -> None:
        with SessionLocal.begin() as db:
            _active(db, self.turn)
            audit = self._get(db, audit_id)
            if audit is None or audit.execution_state not in IN_FLIGHT:
                raise ConflictError("工具调用记录已失效", code="AGENT_OUTCOME_UNKNOWN")
            audit.execution_state = trace.status if trace.status in TOOL_TERMINAL else "unknown"
            audit.status = trace.status if trace.status in {"ok", "timeout"} else "error"
            audit.error_code = trace.error_code if trace.error_code in TOOL_ERRORS else (
                None if trace.ok else "INTERNAL_ERROR"
            )
            audit.duration_ms = trace.duration_ms
            data = payload.get("data")
            if payload.get("ok") is True and isinstance(data, dict):
                items = data.get("items")
                if isinstance(items, list):
                    audit.result_summary = {
                        "items_shown": len(items), "truncated": data.get("items_truncated") is True,
                    }


_MODEL_ERRORS = {
    ErrorCode.LLM_NOT_CONFIGURED, ErrorCode.LLM_UPSTREAM_ERROR, ErrorCode.LLM_BAD_RESPONSE,
    ErrorCode.LLM_BUDGET_EXCEEDED, ErrorCode.LLM_BUDGET_UNAVAILABLE, ErrorCode.LLM_ATTEMPT_EXISTS,
}


@contextmanager
def _keep_lease(hooks: AuditHooks) -> Iterator[None]:
    """Renew while a live request is waiting on a model, a tool, or local work."""
    stopped = Event()

    def renew() -> None:
        while not stopped.wait(LEASE_RENEWAL_SECONDS):
            try:
                hooks.before_model()
            except AppError:
                # The lease was lost, the turn ended, or its conversation was removed.
                return
            except SQLAlchemyError:
                # Retry on the next tick only while _active still confirms the same valid lease.
                logger.warning("agent_lease_renewal_db_unavailable")

    Thread(target=renew, name="agent-lease-renewal", daemon=True).start()
    try:
        yield
    finally:
        stopped.set()


def _finish(
    turn: Turn, result: AgentChatResult | None, error_code: str | None = None,
    *, memory_versions: dict[str, int] | None = None,
) -> AgentMessage:
    with SessionLocal.begin() as db:
        row, assistant = _active(db, turn)
        if result is None:
            _settle_open_audits(db, turn.user_id, turn.conversation_id, assistant.id)
            assistant.state = "failed"
            assistant.meta_json = {"error_code": error_code}
        else:
            assistant.state = "completed"
            assistant.content = result.answer
            assistant.meta_json = {"verification_status": result.verification.status}
            if result.plan_draft is not None:
                try:
                    preview = preview_training_plan(turn.user_id, db, result.plan_draft)
                except (NotFoundError, ConflictError):
                    # A goal can change while the model is compiling the proposal.
                    pass
                else:
                    assistant.structured_json = {"plan_preview": preview.model_dump(mode="json")}
            if result.memory_suggestions and memory_versions is not None:
                training_memory.store_model_suggestions(
                    turn.user_id, db, turn.conversation_id, assistant.id, result.memory_suggestions, memory_versions,
                )
        row.active_request_key = None
        row.lease_until = None
        row.updated_at = utc_now()
        return assistant


def send_message(
    user: UserContext, conversation_id: int, request_key: str, content: str, orchestrator: AgentOrchestrator,
) -> tuple[Turn, AgentMessage]:
    try:
        turn, existing = _admit(user.user_id, conversation_id, request_key, content)
        if existing is not None:
            return turn, existing
        _start(turn)
        hooks = AuditHooks(turn)
        try:
            with _keep_lease(hooks), SessionLocal() as db:
                # Snapshot versions first. A later context read can only make this comparison conservative.
                memory_versions = training_memory.accepted_fact_versions(user.user_id, db)
                result = orchestrator.chat(
                    user_ctx=user, db=db, message=content, hooks=hooks, history=model_history(turn),
                    training_memory=training_memory.confirmed_context(user.user_id, db),
                    run_id=str(uuid5(NAMESPACE_URL, f"runnerdata:turn:{turn.conversation_id}:{turn.request_key}")),
                    conversation_id=turn.conversation_id, assistant_id=turn.assistant_message_id,
                )
        except AppError as exc:
            if exc.code == "AGENT_OUTCOME_UNKNOWN":
                raise
            code = exc.code if exc.code in _MODEL_ERRORS else ErrorCode.INTERNAL_ERROR
            return turn, _finish(turn, None, code)
        except SQLAlchemyError:
            raise
        except Exception:
            return turn, _finish(turn, None, ErrorCode.INTERNAL_ERROR)
        return turn, _finish(turn, result, memory_versions=memory_versions)
    except SQLAlchemyError:
        raise DatabaseUnavailableError("执行记录暂时无法确认，请使用原请求标识查询") from None
