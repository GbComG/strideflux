"""Training plan proposal, action and progress contracts."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictInt, StringConstraints, field_validator, model_validator

from app.schemas.date_types import IsoDate
from app.services.normalization import ACTIVITY_TYPES

_SESSION_TYPES = (*ACTIVITY_TYPES, "rest", "race")
_Id = Annotated[StrictInt, Field(ge=1, le=2**63 - 1)]
_Count = Annotated[StrictInt, Field(ge=1, le=2**31 - 1)]
_Title = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=128)]
_Note = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=512)]


class PlanSessionDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_date: IsoDate
    session_type: Annotated[str, Field(json_schema_extra={"enum": list(_SESSION_TYPES)})]
    target_distance_m: _Count | None = None
    target_duration_s: _Count | None = None
    target_pace_s_per_km: _Count | None = None
    target_hr_zone: Literal["Z1", "Z2", "Z3", "Z4", "Z5"] | None = None
    content: _Note | None = None

    @field_validator("session_type")
    @classmethod
    def validate_session_type(cls, value: str) -> str:
        if value not in _SESSION_TYPES:
            raise ValueError("不支持该课次类型")
        return value

    @model_validator(mode="after")
    def validate_rest(self) -> Self:
        if self.session_type == "rest" and any(value is not None for value in (
            self.target_distance_m, self.target_duration_s, self.target_pace_s_per_km, self.target_hr_zone,
        )):
            raise ValueError("休息课次不能包含训练目标")
        return self


class PlanWeekDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    week_start: IsoDate
    week_end: IsoDate
    volume_target_m: _Count | None = None
    focus: _Title | None = None
    sessions: Annotated[list[PlanSessionDraft], Field(max_length=21)]

    @model_validator(mode="after")
    def validate_week(self) -> Self:
        if not 0 <= (self.week_end - self.week_start).days < 7:
            raise ValueError("每周必须覆盖一至七天")
        if any(not self.week_start <= s.session_date <= self.week_end for s in self.sessions):
            raise ValueError("课次日期必须位于所属周内")
        return self


class PlanPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: _Title
    goal_id: _Id | None = None
    cycle_phase: Literal["base", "build", "peak", "race", "transition"] | None = None
    weeks: Annotated[list[PlanWeekDraft], Field(min_length=1, max_length=52)]

    @model_validator(mode="after")
    def validate_week_sequence(self) -> Self:
        for previous, current in zip(self.weeks, self.weeks[1:]):
            if (current.week_start - previous.week_end).days != 1:
                raise ValueError("计划周必须按日期连续排列")
        return self


class PlanWeekPreview(BaseModel):
    week_index: int
    week_start: date
    week_end: date
    scheduled_sessions: int
    rest_sessions: int
    volume_target_m: int | None
    planned_running_distance_m: int | None
    difference_to_volume_target_m: int | None


class PlanPreviewResponse(BaseModel):
    state: Literal["draft"] = "draft"
    draft: PlanPreviewRequest
    goal_version: int | None
    start_date: date
    end_date: date
    weeks: list[PlanWeekPreview]


class SavePlanAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["save"]
    request_key: UUID
    draft: PlanPreviewRequest


class ChangePlanAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["confirm", "activate"]
    plan_id: _Id


class MatchPlanAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["match", "unmatch"]
    plan_id: _Id
    session_id: _Id
    match_revision: Annotated[StrictInt, Field(ge=0, le=2**31 - 1)]
    activity_id: _Id | None = None

    @model_validator(mode="after")
    def validate_activity(self) -> Self:
        if (self.action == "match") != (self.activity_id is not None):
            raise ValueError("仅确认匹配时需要活动 ID")
        return self


PlanAction = Annotated[SavePlanAction | ChangePlanAction | MatchPlanAction, Field(discriminator="action")]


class ApplyPlanAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent: PlanAction
    approval_token: Annotated[SecretStr, Field(min_length=43, max_length=43)]


class PlanApproval(BaseModel):
    approval_token: str
    expires_at: datetime


PlanState = Literal["draft", "confirmed", "active", "completed", "archived", "superseded"]


class PlanSummary(BaseModel):
    id: int
    plan_group_key: str
    version: int
    goal_id: int | None
    goal_version: int | None
    title: str
    cycle_phase: str | None
    status: PlanState
    start_date: date
    end_date: date
    created_at: datetime
    confirmed_at: datetime | None
    activated_at: datetime | None


class SavedPlanSession(PlanSessionDraft):
    id: int
    session_index: int
    matched_activity_id: int | None
    match_evidence: MatchEvidence | None
    match_revision: int


class SavedPlanWeek(PlanWeekDraft):
    id: int
    week_index: int
    sessions: list[SavedPlanSession]


class PlanDetail(PlanSummary):
    weeks: list[SavedPlanWeek]


class PlanPage(BaseModel):
    items: list[PlanSummary]
    next_before_id: int | None



class MatchCandidate(BaseModel):
    activity_id: int
    local_date: date
    activity_type: str
    score: int
    date_points: int
    type_points: int
    distance_points: int
    duration_points: int
    pace_points: int


class SessionMatchPreview(BaseModel):
    session_id: int
    status: Literal["candidate", "ambiguous", "unmatched"]
    candidates: list[MatchCandidate]


class PlanMatchPreview(BaseModel):
    plan_id: int
    week_index: int
    sessions: list[SessionMatchPreview]



class MatchEvidence(BaseModel):
    candidate: MatchCandidate
    distance_m: float
    duration_s: int
    avg_pace_s_per_km: float | None
    scoring_version: Literal[1] = 1


class SessionProgress(BaseModel):
    session_id: int
    session_date: date
    status: Literal["rest", "pending", "completed", "adjusted", "missed"]
    matched_activity_id: int | None
    match_revision: int
    activity_available: bool
    match_evidence: MatchEvidence | None


class WeekProgress(BaseModel):
    week_index: int
    as_of_date: date
    planned_sessions: int
    completed_sessions: int
    adjusted_sessions: int
    missed_sessions: int
    pending_sessions: int
    completion_rate: float | None
    confirmed_running_distance_m: float
    volume_target_m: int | None
    volume_attainment_rate: float | None
    sessions: list[SessionProgress]

