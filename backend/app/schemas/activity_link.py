"""Requests and responses for manually reviewed cross-source activity links."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

LinkAction = Literal["confirm", "reject", "unlink", "restore", "switch_primary"]


class LinkDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    duplicate_id: int = Field(gt=0)
    action: LinkAction
    expected_revision: int = Field(default=0, ge=0)
    primary_source_id: int | None = Field(default=None, gt=0)


class LinkRecord(BaseModel):
    activity_id: int
    source_id: int
    source_type: str
    started_at: datetime
    activity_type: str
    distance_m: float
    duration_s: int


class LinkEvidence(BaseModel):
    start_delta_s: int
    distance_ratio: float
    duration_ratio: float
    fingerprint: Literal["strong", "partial"]
    gps_start_delta_m: float | None = None


class LinkCandidate(BaseModel):
    target: LinkRecord
    duplicate: LinkRecord
    confidence: float
    evidence: LinkEvidence
    ambiguous: bool


class LinkCandidatePage(BaseModel):
    items: list[LinkCandidate]
    next_offset: int | None


class LinkHistoryItem(BaseModel):
    revision: int
    actor_user_id: int
    state: Literal["linked", "rejected", "unlinked"]
    action: LinkAction
    target: LinkRecord
    duplicate: LinkRecord
    primary_source_id: int
    confidence: float
    evidence: LinkEvidence
    created_at: datetime


class LinkHistory(BaseModel):
    items: list[LinkHistoryItem]
    next_offset: int | None
