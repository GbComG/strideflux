"""Agent 单轮问答、持久会话与审计的请求和响应。"""

from __future__ import annotations

from datetime import datetime, UTC
from typing import Annotated, Any, Literal
from uuid import UUID

from app.schemas.training_plans import PlanPreviewResponse

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class AgentChatRequest(BaseModel):
    message: str = Field(
        min_length=1,
        max_length=500,
        description="用户自然语言问题；不包含 user_id 等身份字段",
    )


class AgentToolCallOut(BaseModel):
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    ok: bool
    status: str
    duration_ms: int
    error_code: str | None = None
    error_message: str | None = None


class AgentVerificationItemOut(BaseModel):
    figure_id: str
    label: str
    status: Literal["verified", "unverified"]
    reason: str | None = None
    display: str | None = None


class AgentVerificationOut(BaseModel):
    status: Literal["verified", "partial", "failed", "not_applicable"]
    figures_total: int = 0
    figures_verified: int = 0
    figures_unverified: int = 0
    items: list[AgentVerificationItemOut] = Field(default_factory=list)
    message: str | None = None


class AgentChatResponse(BaseModel):
    answer: str
    tool_calls: list[AgentToolCallOut] = Field(default_factory=list)
    model: str
    rounds: int = Field(description="模型调用轮次（含最终回答，最多 3）")
    truncated_tool_calls: int = 0
    tool_call_limit: int = 2
    data_source: str = "database"
    persisted: bool = False
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    verification: AgentVerificationOut = Field(default_factory=AgentVerificationOut)


class CreateConversationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)] | None = None


class SendConversationMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    request_key: UUID


class ConversationOut(BaseModel):
    id: int
    title: str | None
    created_at: datetime
    updated_at: datetime
    busy: bool


class ConversationPage(BaseModel):
    items: list[ConversationOut]
    next_cursor: str | None


class ConversationMessageOut(BaseModel):
    id: int
    conversation_id: int
    request_key: UUID | None
    role: Literal["user", "assistant"]
    state: Literal["legacy", "pending", "running", "completed", "failed", "unknown"]
    content: str | None
    created_at: datetime
    verification_status: Literal["verified", "partial", "failed", "not_applicable"] | None
    error_code: str | None
    error_message: str | None
    plan_preview: PlanPreviewResponse | None = None


class ConversationMessagePage(BaseModel):
    items: list[ConversationMessageOut]
    next_before_id: int | None


class ConversationTurnOut(BaseModel):
    user_message_id: int
    assistant: ConversationMessageOut


class ToolAuditSummary(BaseModel):
    items_shown: int
    truncated: bool


class ToolAuditOut(BaseModel):
    id: int
    assistant_message_id: int
    tool_name: str
    state: Literal["pending", "running", "ok", "error", "unknown", "denied", "rejected", "cancelled"]
    error_code: str | None
    duration_ms: int | None
    created_at: datetime
    started_at: datetime | None
    summary: ToolAuditSummary | None


class ToolAuditPage(BaseModel):
    items: list[ToolAuditOut]
    next_before_id: int | None


__all__ = [
    "AgentChatRequest",
    "AgentChatResponse",
    "AgentToolCallOut",
    "AgentVerificationItemOut",
    "AgentVerificationOut",
]
