"""Training memory request and response contracts."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, model_validator

from app.agent.training_memory import TrainingMemoryDraft
from app.schemas.date_types import IsoDate

MemoryKind = Literal["fact", "goal", "review"]
MemoryState = Literal["proposed", "confirmed", "rejected", "superseded", "deleted"]
MemorySource = Literal["user", "device", "computed", "agent_inferred"]
MemoryAction = Literal["confirm", "reject", "edit", "delete"]
_PositiveInt = Annotated[StrictInt, Field(ge=1, le=2**31 - 1)]




class GoalDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=128)]
    goal_type: Literal["race", "performance", "volume", "habit", "other"]
    target_distance_m: _PositiveInt | None = None
    target_time_s: _PositiveInt | None = None
    target_date: IsoDate | None = None
    priority: Annotated[StrictInt, Field(ge=1, le=5)] = 3


class ReviewDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    period_type: Literal["week", "month", "cycle"]
    period_start: IsoDate
    period_end: IsoDate
    summary: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=1024)]

    @model_validator(mode="after")
    def check_period(self) -> "ReviewDraft":
        if self.period_end < self.period_start:
            raise ValueError("复盘结束日期不得早于开始日期")
        return self


MemoryDraft = TrainingMemoryDraft | GoalDraft | ReviewDraft


class _CreateMemory(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateFact(_CreateMemory):
    kind: Literal["fact"]
    draft: TrainingMemoryDraft


class CreateGoal(_CreateMemory):
    kind: Literal["goal"]
    draft: GoalDraft


class CreateReview(_CreateMemory):
    kind: Literal["review"]
    draft: ReviewDraft


CreateMemoryRequest = Annotated[CreateFact | CreateGoal | CreateReview, Field(discriminator="kind")]


class MemoryDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: MemoryAction
    draft: MemoryDraft | None = None

    @model_validator(mode="after")
    def check_draft(self) -> "MemoryDecisionRequest":
        if (self.action == "edit") != (self.draft is not None):
            raise ValueError("仅编辑操作要求提供修改后的记忆")
        return self


class MemoryItem(BaseModel):
    id: int
    kind: MemoryKind
    key: str
    version: int
    state: MemoryState
    source: MemorySource
    source_conversation_id: int | None
    source_message_id: int | None
    created_at: datetime
    decided_at: datetime | None
    draft: MemoryDraft


class MemoryPage(BaseModel):
    items: list[MemoryItem]
    next_before_id: int | None
