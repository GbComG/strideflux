"""Validate training-profile candidates before they reach memory persistence."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, TypeAdapter, field_validator


class _Fact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


_ProfileText = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=512)]
_Weekday = Annotated[StrictInt, Field(ge=1, le=7)]


class CurrentPhase(_Fact):
    fact_key: Literal["current_phase"]
    value: Literal["base", "build", "peak", "race", "transition"]


class TrainingBackground(_Fact):
    fact_key: Literal["training_background"]
    value: _ProfileText


class FixedTrainingDays(_Fact):
    fact_key: Literal["habit_fixed_days"]
    value: Annotated[tuple[_Weekday, ...], Field(min_length=1, max_length=7)]

    @field_validator("value")
    @classmethod
    def canonical_days(cls, days: tuple[int, ...]) -> tuple[int, ...]:
        if len(days) != len(set(days)):
            raise ValueError("训练日不能重复")
        return tuple(sorted(days))


class TerrainConstraint(_Fact):
    fact_key: Literal["constraint_terrain"]
    value: _ProfileText


class EquipmentConstraint(_Fact):
    fact_key: Literal["constraint_equipment"]
    value: _ProfileText


TrainingMemoryDraft = Annotated[
    CurrentPhase | TrainingBackground | FixedTrainingDays | TerrainConstraint | EquipmentConstraint,
    Field(discriminator="fact_key"),
]
_draft_adapter = TypeAdapter(TrainingMemoryDraft)


def parse_memory_draft(payload: object) -> TrainingMemoryDraft:
    """Parse only the fact key and value from a user or model suggestion."""
    return _draft_adapter.validate_python(payload)


def classify_memory_draft(
    draft: TrainingMemoryDraft, confirmed: TrainingMemoryDraft | None,
) -> Literal["new", "unchanged", "conflict"]:
    """Compare a draft with the caller's current confirmed fact for the same key."""
    if confirmed is None:
        return "new"
    if draft.fact_key != confirmed.fact_key:
        raise ValueError("只能比较同一档案字段")
    return "unchanged" if draft.value == confirmed.value else "conflict"

