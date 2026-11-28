from __future__ import annotations

import pytest

from app.adapters.base import AdapterError
from app.adapters.coros_mcp_client import validate_records_arguments
from app.adapters.coros_query_devices_audit import (
    DETAIL_CALL,
    LAP_CALL,
    _operation_tool,
    _tool_pin,
    _validate_activity_arguments,
)


def test_records_accepts_exact_authorized_scope() -> None:
    arguments = {
        "startDate": "20260923",
        "endDate": "20260929",
        "sportTypeCodes": [100, 101, 102, 103],
        "limit": 20,
    }
    assert validate_records_arguments(arguments) == arguments


@pytest.mark.parametrize(
    "arguments",
    [
        {"startDate": "20260923", "endDate": "20260929", "limit": 20, "sportTypeCodes": [True]},
        {"startDate": "20260923", "endDate": "20260929", "limit": 20, "sportTypeCodes": [100, 100]},
        {"startDate": "20260923", "endDate": "20260929", "limit": 20, "sportTypeCodes": [0]},
        {"startDate": "20260923", "endDate": "20260929", "limit": 20, "unknown": 1},
    ],
)
def test_records_rejects_expanded_or_invalid_scope(arguments: dict) -> None:
    with pytest.raises(AdapterError):
        validate_records_arguments(arguments)


def test_activity_reference_is_exact_label_and_sport() -> None:
    ref = {"labelId": "480563699665371841", "sportType": 103}
    assert _validate_activity_arguments(ref) == ref
    for bad in (
        {"labelId": "480563699665371841", "sportType": 103, "extra": 1},
        {"labelId": "480563699665371841", "sportType": "103"},
        {"labelId": "abc", "sportType": 103},
        {"labelId": "480563699665371841"},
    ):
        with pytest.raises(ValueError):
            _validate_activity_arguments(bad)


def test_activity_audit_tools_use_existing_activity_pins() -> None:
    assert _operation_tool(DETAIL_CALL) == "getActivityDetail"
    assert _operation_tool(LAP_CALL) == "queryActivityLapData"
    assert _tool_pin("getActivityDetail")
    assert _tool_pin("queryActivityLapData")
