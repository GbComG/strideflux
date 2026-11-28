"""COROS sleep-HRV text parser (observed CN MCP 34-tool inventory, 2026-11-26).

Real shape: ``result.content[0].text`` is a JSON string wrapping a human-readable
report::

    Sleep HRV — 2026-09-22 to 2026-09-27
    ========================
    Note: dates are wake-up days ...

    HRV Assessment — Last 6 days
    ========================

    2026-09-27:
      HRV Avg: 128 ms — Above normal
      Normal Range: 99 - 123 ms
      Baseline: 111 ms

    Sleep HRV Time Series — Last 6 days
    ========================
    2026-09-22:
      timestamp=..., timezone=32, hrv=111 ms, status=4, confidence=100000

Only the assessment block carries daily aggregates; the time series is retained in
``raw_ref`` (sample count + first/last timestamp) and is not projected to daily
metrics. Missing/duplicate/out-of-window days fail closed.
"""

from __future__ import annotations

import re
from datetime import date

from app.adapters.base import AdapterError
from app.adapters.coros_records_text import _decode_saved_text
from app.repository.vendor_metrics import VendorMetricInput
from app.services.vendor_health import HRV_AVG, SLEEP_FIELDS

HEADER = "Sleep HRV"
ASSESSMENT_SECTION = "HRV Assessment — Last 6 days"
TIMESERIES_SECTION = "Sleep HRV Time Series — Last 6 days"
HRV_STATUS = next(code for code, column in SLEEP_FIELDS.items() if column == "hrv_status")

_DAY = re.compile(r"(\d{4}-\d{2}-\d{2}):(.*)")
_AVG = re.compile(r"HRV Avg:\s*(\d+(?:\.\d+)?)\s*ms(?:\s*—\s*(.+))?")
_NORMAL_RANGE = re.compile(r"Normal Range:\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*ms")
_BASELINE = re.compile(r"Baseline:\s*(\d+(?:\.\d+)?)\s*ms")
_SAMPLE = re.compile(
    r"timestamp=(\d+),\s*timezone=(-?\d+),\s*hrv=(\d+(?:\.\d+)?)\s*ms,\s*status=(\d+),\s*confidence=(\d+)"
)
MAX_HRV_MS = 500.0


def _text(body: dict, tool: str) -> str:
    result = body.get("result")
    if body.get("error") or not isinstance(result, dict) or result.get("isError", False) is not False:
        raise AdapterError(f"Invalid COROS {tool} tool result", code="HEALTH_SHAPE_INVALID")
    content = result.get("content")
    if (result.get("structuredContent") is not None or not isinstance(content, list) or len(content) != 1
            or not isinstance(content[0], dict) or content[0].get("type") != "text"):
        raise AdapterError(f"Invalid COROS {tool} content", code="HEALTH_SHAPE_INVALID")
    text, error = _decode_saved_text(content[0].get("text"))
    if error or text is None:
        raise AdapterError(f"Invalid COROS {tool} text", code="HEALTH_SHAPE_INVALID")
    return text


def parse_hrv_response(body: dict, since: date, until: date) -> list[list[VendorMetricInput]]:
    """Parse the HRV assessment block into per-wake-up-day vendor metrics."""
    lines = [line.strip() for line in _text(body, "sleep HRV").splitlines() if line.strip()]
    if not lines or not lines[0].startswith(HEADER):
        raise AdapterError("Unknown COROS sleep HRV response", code="HEALTH_SHAPE_UNVERIFIED")

    section = None
    days: dict[date, dict[str, str]] = {}
    samples: dict[date, list[re.Match]] = {}
    empty_days: set[date] = set()
    day: date | None = None
    for line in lines[1:]:
        if line == ASSESSMENT_SECTION:
            section, day = "assessment", None
            continue
        if line == TIMESERIES_SECTION:
            section, day = "timeseries", None
            continue
        if line.startswith("Note:") or set(line) <= {"="}:
            continue
        day_line = _DAY.match(line)
        if day_line:
            try:
                day = date.fromisoformat(day_line.group(1))
            except ValueError:
                raise AdapterError("Invalid COROS HRV date", code="HEALTH_DATE_INVALID") from None
            if not since <= day <= until:
                raise AdapterError("COROS HRV date outside window", code="HEALTH_DATE_MISMATCH")
            remainder = day_line.group(2).strip()
            if remainder:
                # 真实响应示例：`2026-09-24: no official sleep HRV value ...` → 该日无聚合值。
                if not remainder.lower().startswith("no "):
                    raise AdapterError("Unknown COROS HRV day line", code="HEALTH_SHAPE_UNVERIFIED")
                empty_days.add(day)
                day = None
                continue
            if section == "timeseries":
                samples.setdefault(day, [])
            else:
                if day in days:
                    raise AdapterError("COROS HRV date repeated", code="HEALTH_DATE_MISMATCH")
                days[day] = {}
            continue
        if day is None:
            raise AdapterError("COROS HRV record without date", code="HEALTH_SHAPE_UNVERIFIED")
        if section == "timeseries":
            sample = _SAMPLE.fullmatch(line)
            if not sample:
                raise AdapterError("Unknown COROS HRV sample line", code="HEALTH_SHAPE_UNVERIFIED")
            samples.setdefault(day, []).append(sample)
            continue
        key = line.split(":", 1)[0].strip() if ":" in line else None
        if key not in {"HRV Avg", "Normal Range", "Baseline"}:
            raise AdapterError("Unknown COROS HRV field", code="HEALTH_SHAPE_UNVERIFIED")
        if key in days[day]:
            raise AdapterError("Duplicate COROS HRV field", code="HEALTH_DATE_MISMATCH")
        days[day][key] = line

    if not days:
        raise AdapterError("COROS HRV result has no dated observations", code="HEALTH_NO_VERIFIED_DATA")

    groups: list[list[VendorMetricInput]] = []
    for day in sorted(days):
        fields = days[day]
        avg_line = fields.get("HRV Avg")
        found = _AVG.fullmatch(avg_line) if avg_line else None
        if found is None:
            raise AdapterError("COROS HRV average missing", code="HEALTH_SHAPE_INVALID")
        value = float(found.group(1))
        if not 0 < value <= MAX_HRV_MS:
            raise AdapterError("COROS HRV average out of range", code="HEALTH_SHAPE_INVALID")
        status = (found.group(2) or "").strip() or None
        range_line = fields.get("Normal Range")
        range_found = _NORMAL_RANGE.fullmatch(range_line) if range_line else None
        baseline_line = fields.get("Baseline")
        baseline_found = _BASELINE.fullmatch(baseline_line) if baseline_line else None
        sample_rows = samples.get(day, [])
        raw_ref = {
            "tool": "querySleepHrv",
            "record_date": day.isoformat(),
            "raw_value": avg_line,
            "normal_range_ms": [float(range_found.group(1)), float(range_found.group(2))] if range_found else None,
            "baseline_ms": float(baseline_found.group(1)) if baseline_found else None,
            "timeseries_samples": len(sample_rows),
            "timeseries_first_timestamp": int(sample_rows[0].group(1)) if sample_rows else None,
            "timeseries_last_timestamp": int(sample_rows[-1].group(1)) if sample_rows else None,
        }
        group = [VendorMetricInput(
            "coros_mcp", HRV_AVG, "daily", day, value_num=value, unit="ms",
            source_metric_name="HRV Avg", raw_ref=dict(raw_ref),
        )]
        if status is not None:
            group.append(VendorMetricInput(
                "coros_mcp", HRV_STATUS, "daily", day, value_text=status[:128],
                source_metric_name="HRV Avg status", raw_ref=raw_ref,
            ))
        groups.append(group)
    return groups
