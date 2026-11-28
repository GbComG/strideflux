"""COROS sleep overview text as documented by the official MCP guide."""

from __future__ import annotations

import re
from datetime import date

from app.adapters.base import AdapterError
from app.adapters.coros_records_text import _decode_saved_text
from app.repository.vendor_metrics import VendorMetricInput
from app.services.vendor_health import STAGE_RATIOS

_DURATION = re.compile(r"(?:(\d+)h(?: )?)?(?:(\d+)\s*min)?")
_PERCENTAGE = re.compile(r"(\d+(?:\.\d+)?)%")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_FIELDS = (
    ("Main Sleep (asleep)", "sleep.main_duration", "s"),
    ("Awake Time", "sleep.awake_duration", "s"),
    ("Sleep Score", "sleep.score", "score"),
    *zip(("Deep Sleep Ratio", "Light Sleep Ratio", "REM Ratio"), STAGE_RATIOS, ("pct",) * 3, strict=True),
)


def parse_sleep_response(body: dict, since: date, until: date) -> list[list[VendorMetricInput]]:
    result = body.get("result")
    if body.get("error") or not isinstance(result, dict) or result.get("isError", False) is not False:
        raise AdapterError("Invalid COROS sleep tool result", code="HEALTH_SHAPE_INVALID")
    content = result.get("content")
    if (result.get("structuredContent") is not None or not isinstance(content, list) or len(content) != 1
            or not isinstance(content[0], dict) or content[0].get("type") != "text"):
        raise AdapterError("Invalid COROS sleep content", code="HEALTH_SHAPE_INVALID")
    text, error = _decode_saved_text(content[0].get("text"))
    if error or text is None:
        raise AdapterError("Invalid COROS sleep text", code="HEALTH_SHAPE_INVALID")

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or lines[0] != "Sleep Overview":
        raise AdapterError("Unknown COROS sleep response", code="HEALTH_SHAPE_UNVERIFIED")
    days: dict[date, list[str]] = {}
    day = None
    for line in lines[1:]:
        # 真实响应在首条记录前带分隔线与 "Note: ..." 说明行（2026-11-26 实拍）。
        if set(line) <= {"="} or line.startswith("Note:"):
            continue
        if _DATE.fullmatch(line):
            try:
                day = date.fromisoformat(line)
            except ValueError:
                raise AdapterError("Invalid COROS sleep date", code="HEALTH_DATE_INVALID") from None
            if not since <= day <= until or day in days:
                raise AdapterError("COROS sleep date outside window or repeated", code="HEALTH_DATE_MISMATCH")
            days[day] = []
        elif day is not None:
            days[day].append(line)
        else:
            raise AdapterError("Unknown COROS sleep record", code="HEALTH_SHAPE_UNVERIFIED")
    if not days:
        raise AdapterError("COROS sleep result has no dated observations", code="HEALTH_NO_VERIFIED_DATA")

    groups = []
    for day, block in days.items():
        fields = {}
        for line in block:
            key, sep, value = line.partition(": ")
            if sep and key in fields and key in {item[0] for item in _FIELDS}:
                raise AdapterError("Duplicate COROS sleep field", code="HEALTH_SHAPE_INVALID")
            if sep:
                fields[key] = value
        group = []
        for key, code, unit in _FIELDS:
            raw = fields.get(key)
            if raw is None:
                continue
            if unit == "s":
                found = _DURATION.fullmatch(raw)
                value = (int(found[1] or 0) * 3600 + int(found[2] or 0) * 60
                         if found and any(found.groups()) else None)
                limit = 86400
            elif unit == "pct":
                found = _PERCENTAGE.fullmatch(raw)
                value = float(found[1]) if found else None
                limit = 100
            else:
                value = int(raw) if re.fullmatch(r"[0-9]{1,3}", raw) else None
                limit = 100
            if value is None or not 0 <= value <= limit:
                raise AdapterError("Invalid COROS sleep field", code="HEALTH_SHAPE_INVALID")
            group.append(VendorMetricInput(
                "coros_mcp", code, "daily", day, value_num=value, unit=unit, source_metric_name=key,
                raw_ref={"tool": "querySleepOverview", "record_date": day.isoformat(), "raw_value": raw,
                         **({"observation": block} if not group else {})},
            ))
        if group:
            groups.append(group)
    if not groups:
        raise AdapterError("COROS sleep fields are unavailable", code="HEALTH_NO_VERIFIED_DATA")
    return groups
