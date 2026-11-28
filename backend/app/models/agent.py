"""Agent 会话、消息、工具调用审计（schema.sql §Agent）。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Index, text, func
from sqlalchemy.dialects.mysql import DATETIME, INTEGER, JSON, VARCHAR

from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.types import BIGINT_U, MEDIUMTEXT_P, enum_type

_TS_CREATED = text("CURRENT_TIMESTAMP")
_TS_UPDATED = text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")


class AgentConversation(Base):
    __tablename__ = "agent_conversations"
    __table_args__ = (
        Index("idx_conv_user", "user_id", "updated_at"),
        {"comment": "Agent 会话"},
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BIGINT_U, ForeignKey("users.id", ondelete="CASCADE", name="fk_conv_user"), nullable=False
    )
    title: Mapped[str | None] = mapped_column(VARCHAR(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_CREATED)
    updated_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_UPDATED, onupdate=func.now())
    active_request_key: Mapped[str | None] = mapped_column(VARCHAR(36))
    lease_until: Mapped[datetime | None] = mapped_column(DATETIME)

    messages: Mapped[list["AgentMessage"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan"
    )


class AgentMessage(Base):
    __tablename__ = "agent_messages"
    __table_args__ = (
        Index("idx_msg_conv", "conversation_id", "created_at"),
        Index("idx_agent_msg_page", "conversation_id", "id"),
        Index("ux_agent_msg_request", "conversation_id", "request_key", "role", unique=True),
        {"comment": "Agent 消息"},
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(
        BIGINT_U,
        ForeignKey("agent_conversations.id", ondelete="CASCADE", name="fk_msg_conv"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(enum_type("user", "assistant", "system", "tool"), nullable=False)
    content: Mapped[str | None] = mapped_column(MEDIUMTEXT_P, nullable=True)
    structured_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="表格/图表/指标卡的载荷")
    meta_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="数据范围、记录数、口径、模拟标识")
    token_count: Mapped[int | None] = mapped_column(INTEGER, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_CREATED)
    request_key: Mapped[str | None] = mapped_column(VARCHAR(36))
    state: Mapped[str | None] = mapped_column(VARCHAR(16))

    conversation: Mapped[AgentConversation] = relationship(back_populates="messages")
    tool_calls: Mapped[list["AgentToolCall"]] = relationship(back_populates="message", cascade="all, delete-orphan")


class AgentToolCall(Base):
    __tablename__ = "agent_tool_calls"
    __table_args__ = (
        Index("idx_tool_msg", "message_id", "created_at"),
        {"comment": "工具调用审计"},
    )

    id: Mapped[int] = mapped_column(BIGINT_U, primary_key=True, autoincrement=True)
    message_id: Mapped[int] = mapped_column(
        BIGINT_U, ForeignKey("agent_messages.id", ondelete="CASCADE", name="fk_tool_msg"), nullable=False
    )
    tool_name: Mapped[str] = mapped_column(VARCHAR(64), nullable=False)
    args_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="脱敏")
    result_summary: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    result_refs: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="涉及的 activity_id 列表")
    status: Mapped[str] = mapped_column(enum_type("ok", "error", "timeout"), nullable=False)
    error_code: Mapped[str | None] = mapped_column(VARCHAR(64), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(INTEGER, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DATETIME, nullable=False, server_default=_TS_CREATED)
    execution_state: Mapped[str | None] = mapped_column(VARCHAR(16))
    started_at: Mapped[datetime | None] = mapped_column(DATETIME)

    message: Mapped[AgentMessage] = relationship(back_populates="tool_calls")


__all__ = ["AgentConversation", "AgentMessage", "AgentToolCall"]
