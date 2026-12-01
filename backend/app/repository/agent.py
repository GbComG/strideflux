"""Owner-scoped queries for the three Agent tables."""

from datetime import datetime

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session, aliased

from app.models.agent import AgentConversation, AgentMessage, AgentToolCall
from app.repository.base import scoped


def conversation(user_id: int, db: Session, conversation_id: int) -> AgentConversation | None:
    return db.scalar(scoped(user_id, select(AgentConversation), AgentConversation).where(
        AgentConversation.id == conversation_id,
    ))


def lock_conversation(user_id: int, db: Session, conversation_id: int) -> AgentConversation | None:
    # Write first: SQLite has no row-level FOR UPDATE and read-to-write upgrades can fail immediately.
    # On MySQL the matching UPDATE takes the InnoDB lock until the short transaction ends.
    matched = db.execute(update(AgentConversation).where(
        AgentConversation.user_id == user_id, AgentConversation.id == conversation_id,
    ).values(updated_at=AgentConversation.updated_at)).rowcount
    return conversation(user_id, db, conversation_id) if matched else None


def rename_conversation(user_id: int, db: Session, conversation_id: int, title: str) -> AgentConversation | None:
    row = conversation(user_id, db, conversation_id)
    if row is None:
        return None
    row.title = title[:128]
    db.flush()
    return row


def delete_conversation(user_id: int, db: Session, conversation_id: int) -> bool:
    row = conversation(user_id, db, conversation_id)
    if row is None:
        return False
    db.delete(row)          # messages/tool_calls 由 ORM 级联删除
    db.flush()
    return True


def conversations(
    user_id: int, db: Session, limit: int, before: tuple[datetime, int] | None,
    *, query: str | None = None,
) -> list[AgentConversation]:
    stmt = scoped(user_id, select(AgentConversation), AgentConversation)
    if query:
        stmt = stmt.where(AgentConversation.title.ilike(f"%{query}%"))
    if before:
        timestamp, row_id = before
        stmt = stmt.where(or_(
            AgentConversation.updated_at < timestamp,
            and_(AgentConversation.updated_at == timestamp, AgentConversation.id < row_id),
        ))
    return list(db.scalars(stmt.order_by(AgentConversation.updated_at.desc(), AgentConversation.id.desc()).limit(limit)))


def messages(
    user_id: int, db: Session, conversation_id: int, limit: int,
    *, before_id: int | None = None, request_key: str | None = None,
) -> list[AgentMessage]:
    stmt = select(AgentMessage).join(AgentConversation).where(
        AgentConversation.user_id == user_id, AgentConversation.id == conversation_id,
        AgentMessage.role.in_(("user", "assistant")),
    )
    if before_id is not None:
        stmt = stmt.where(AgentMessage.id < before_id)
    if request_key is not None:
        stmt = stmt.where(AgentMessage.request_key == request_key)
    return list(db.scalars(stmt.order_by(AgentMessage.id.desc()).limit(limit)))


def assistant(
    user_id: int, db: Session, message_id: int, *, conversation_id: int | None = None,
) -> AgentMessage | None:
    stmt = select(AgentMessage).join(AgentConversation).where(
        AgentConversation.user_id == user_id,
        AgentMessage.id == message_id,
        AgentMessage.role == "assistant",
    )
    if conversation_id is not None:
        stmt = stmt.where(AgentConversation.id == conversation_id)
    return db.scalar(stmt)


def completed_turns(
    user_id: int, db: Session, conversation_id: int, before_id: int, limit: int,
) -> list[tuple[str, str]]:
    question = aliased(AgentMessage)
    answer = aliased(AgentMessage)
    stmt = select(question.content, answer.content).select_from(answer).join(
        AgentConversation, AgentConversation.id == answer.conversation_id,
    ).join(question, and_(
        question.conversation_id == answer.conversation_id,
        question.request_key == answer.request_key,
    )).where(
        AgentConversation.user_id == user_id,
        AgentConversation.id == conversation_id,
        answer.id < before_id,
        answer.role == "assistant",
        answer.state == "completed",
        func.trim(answer.content) != "",
        question.id < answer.id,
        question.role == "user",
        question.state == "completed",
        question.content.is_not(None),
    ).order_by(answer.id.desc()).limit(limit)
    return [(row[0], row[1]) for row in db.execute(stmt)]


def tool_calls(
    user_id: int, db: Session, conversation_id: int, assistant_id: int,
    *, audit_id: int | None = None, before_id: int | None = None, logical_key: str | None = None,
) -> list[AgentToolCall]:
    stmt = select(AgentToolCall).join(AgentMessage).join(AgentConversation).where(
        AgentConversation.user_id == user_id,
        AgentConversation.id == conversation_id,
        AgentMessage.id == assistant_id,
        AgentMessage.role == "assistant",
    )
    if audit_id is not None:
        stmt = stmt.where(AgentToolCall.id == audit_id)
    if before_id is not None:
        stmt = stmt.where(AgentToolCall.id < before_id)
    if logical_key is not None:
        stmt = stmt.where(AgentToolCall.args_json["logical_key"].as_string() == logical_key)
    return list(db.scalars(stmt.order_by(AgentToolCall.id.desc()).limit(51)))
