"""Training-memory candidate contract, independent of transport and storage."""

import pytest
from pydantic import ValidationError

from app.agent.training_memory import classify_memory_draft, parse_memory_draft


@pytest.mark.parametrize("payload", [
    {"fact_key": "current_phase", "value": "unknown"},
    {"fact_key": "training_background", "value": " "},
    {"fact_key": "training_background", "value": "a" * 513},
    {"fact_key": "habit_fixed_days", "value": [2, 2]},
    {"fact_key": "habit_fixed_days", "value": [0, 7]},
    {"fact_key": "habit_fixed_days", "value": [True, 7]},
    {"fact_key": "habit_fixed_days", "value": ["2", 7]},
    {"fact_key": "hr_max", "value": 190},
    {"fact_key": "training_background", "value": "跑步", "status": "confirmed"},
    {"fact_key": "training_background", "value": "跑步", "source": "user"},
    {"fact_key": "training_background", "value": "跑步", "user_id": 42},
])
def test_rejects_untyped_or_overprivileged_suggestions(payload):
    with pytest.raises(ValidationError):
        parse_memory_draft(payload)


def test_classifies_canonical_values_within_the_same_fact():
    first = parse_memory_draft({"fact_key": "habit_fixed_days", "value": [5, 2]})
    same = parse_memory_draft({"fact_key": "habit_fixed_days", "value": [2, 5]})
    different = parse_memory_draft({"fact_key": "habit_fixed_days", "value": [3, 5]})
    assert first.value == (2, 5)
    assert classify_memory_draft(first, None) == "new"
    assert classify_memory_draft(first, same) == "unchanged"
    assert classify_memory_draft(first, different) == "conflict"


def test_text_is_trimmed_and_different_keys_cannot_be_compared():
    fact = parse_memory_draft({"fact_key": "constraint_terrain", "value": " 避免陡坡 "})
    assert fact.value == "避免陡坡"
    equipment = parse_memory_draft({"fact_key": "constraint_equipment", "value": "避免陡坡"})
    with pytest.raises(ValueError, match="同一档案字段"):
        classify_memory_draft(fact, equipment)

