"""Mappings for the Garmin MCP's documented sleep, HRV and threshold tools."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Callable

from app.adapters.base import AdapterError
from app.core.hr import is_valid_hr_bpm
from app.repository.vendor_metrics import VendorMetricInput
from app.services.vendor_health import BATTERY_CODES, HRV_AVG, LTHR, LT_PACE, HealthFetch

RECOVERY_TOOL = "get_recovery_time_remaining"
TOOL_PINS = {
    "get_sleep_data": "7e4605b49de68f1f360fc391875a686332c03950cce7dc087609a256b80cdf06",
    "get_hrv_data": "6f34a4a6e2ca9f436522aa410afef35b1958baf0aacfa56f06d64fda90f23ae1",
    "get_lactate_threshold": "7d6b4cafa3a9a028a561e7b7bfc6cc791bbf968c5b8ec93dd98ef7083cb09342",
    "get_body_battery": "f49216b11d57cb4537c9bc03091bd28aac64099925f79744cb3399836b6950ff",
    RECOVERY_TOOL: "5a91008a12f813c083acf0dbff3776b2f7881c376fc5b964615cd719609659ae",
}


def number(value: object, low: float, high: float, *, integer: bool = False) -> float | None:
    if type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value):
        return None
    return value if not integer or value == int(value) else None


def day_of(raw: object) -> date:
    if isinstance(raw, str) and len(raw) >= 8:
        try:
            return date.fromisoformat(raw[:10] if "-" in raw[:10] else raw[:8])
        except ValueError:
            pass
    raise AdapterError("Vendor health observation has no valid date", code="HEALTH_DATE_INVALID")


def _gmt_millis(value: object) -> datetime | None:
    if number(value, 0, 4_102_444_800_000, integer=True) is None:
        return None
    return datetime.fromtimestamp(value / 1000, UTC).replace(tzinfo=None, microsecond=0)


def _item(tool: str, day: date, code: str, key: str, value: float | str,
          unit: str | None, raw: dict, **timing) -> VendorMetricInput:
    return VendorMetricInput(
        "garmin_mcp", code, "instant" if code in {LTHR, LT_PACE} and timing.get("measured_at") else "daily",
        day, value_num=value if not isinstance(value, str) else None,
        value_text=value if isinstance(value, str) else None,
        unit=unit, source_metric_name=key,
        raw_ref={"tool": tool, "record_date": day.isoformat(), **raw}, **timing,
    )


def _sleep(day: date, payload: dict) -> list[VendorMetricInput]:
    tool = "get_sleep_data"
    if "dailySleepDTO" not in payload:
        raise AdapterError("Missing Garmin main sleep object", code="HEALTH_SHAPE_INVALID")
    dto = payload["dailySleepDTO"]
    if dto is None:
        return []
    if not isinstance(dto, dict) or (dto.get("calendarDate") and day_of(dto["calendarDate"]) != day):
        raise AdapterError("Sleep observation does not match requested date", code="HEALTH_DATE_MISMATCH")
    if not dto:
        return []
    score = ((dto.get("sleepScores") or {}).get("overall") or {})
    resting = payload.get("restingHeartRate", dto.get("restingHeartRate"))
    start = _gmt_millis(dto.get("sleepStartTimestampGMT"))
    end = _gmt_millis(dto.get("sleepEndTimestampGMT"))
    if start and end and end <= start:
        raise AdapterError("Invalid Garmin sleep window", code="HEALTH_SLEEP_WINDOW_INVALID")
    rows = []
    for code, key, value, unit, limit in (
        ("sleep.main_duration", "sleepTimeSeconds", dto.get("sleepTimeSeconds"), "s", 86400),
        ("sleep.deep_duration", "deepSleepSeconds", dto.get("deepSleepSeconds"), "s", 86400),
        ("sleep.light_duration", "lightSleepSeconds", dto.get("lightSleepSeconds"), "s", 86400),
        ("sleep.rem_duration", "remSleepSeconds", dto.get("remSleepSeconds"), "s", 86400),
        ("sleep.awake_duration", "awakeSleepSeconds", dto.get("awakeSleepSeconds"), "s", 86400),
        ("sleep.score", "sleepScores.overall.value", score.get("value"), "score", 100),
        ("heart.resting", "restingHeartRate", resting if is_valid_hr_bpm(resting) else None, "bpm", 240),
    ):
        valid = number(value, 0, limit, integer=True)
        if valid is not None:
            rows.append(_item(tool, day, code, key, valid, unit, {"raw_value": value}))
    if rows:
        rows[0].raw_ref.update(
            dailySleepDTO=dto,
            **{k: payload[k] for k in ("sleepLevels", "sleepMovement", "sleepRestlessMoments") if k in payload},
        )
        # Attach window timestamps to the main sleep fact only.
        if rows[0].metric_code == "sleep.main_duration":
            rows[0] = replace(rows[0], period_start=start, period_end=end)
    return rows


def _hrv(day: date, payload: dict, local_time: Callable[[object], datetime | None]) -> list[VendorMetricInput]:
    if day_of(payload.get("date")) != day:
        raise AdapterError("HRV observation does not match requested date", code="HEALTH_DATE_MISMATCH")
    rows = []
    average = number(payload.get("last_night_avg_hrv_ms"), 0, 3000)
    status = payload.get("status")
    start, end = (local_time(payload.get(k)) for k in ("sleep_start", "sleep_end"))
    if start and end and end <= start:
        start = end = None
    if average is not None:
        rows.append(_item("get_hrv_data", day, HRV_AVG, "last_night_avg_hrv_ms", average, "ms",
                          {"observation": payload}, period_start=start, period_end=end))
    if isinstance(status, str) and 0 < len(status.strip()) <= 128:
        rows.append(_item("get_hrv_data", day, "hrv.sleep_status", "status", status, None,
                          {"raw_value": status} if rows else {"observation": payload},
                          period_start=start, period_end=end))
    return rows


def fetch_health(since: date, until: date, tools: set[str], call: Callable,
                 local_time: Callable[[object], datetime | None], *, latest: bool) -> HealthFetch:
    result = HealthFetch(issues={
        tool: "HEALTH_TOOL_UNAVAILABLE" for tool in TOOL_PINS if tool not in tools and tool != RECOVERY_TOOL
    })

    def fetch(tool: str, args: dict, transform) -> None:
        if tool not in tools or result.issues.get(tool) in {"OWNER_APPROVAL_REQUIRED", "TRANSPORT_ERROR"}:
            return
        try:
            payload = call(tool, args)
            if payload is not None:
                result.observations.extend(transform(payload))
        except (AdapterError, TypeError, ValueError, AttributeError) as exc:
            result.issues[tool] = getattr(exc, "code", "HEALTH_SHAPE_INVALID")

    for offset in range((until - since).days + 1):
        day = since + timedelta(days=offset)
        fetch("get_sleep_data", {"date": day.isoformat()}, lambda data: [_sleep(day, data)])
        fetch("get_hrv_data", {"date": day.isoformat(), "return_timeseries": True},
              lambda data: [_hrv(day, data, local_time)])
    args = {"start_date": since.isoformat(), "end_date": until.isoformat()}
    if latest:
        fetch("get_lactate_threshold", {}, lambda data: _latest_threshold(data, until, local_time))
    else:
        fetch("get_lactate_threshold", args, lambda data: _threshold(data, since, until, local_time))
    fetch("get_body_battery", args, lambda data: _battery(data, since, until))
    fetch(RECOVERY_TOOL, {"date": until.isoformat()}, lambda data: [_recovery(data, until)])
    return result


def _date_in_window(raw: object, since: date, until: date) -> date:
    day = day_of(raw)
    if not since <= day <= until:
        raise AdapterError("Health observation falls outside the requested dates", code="HEALTH_DATE_MISMATCH")
    return day


def _threshold(payload: dict, since: date, until: date, local_time: Callable) -> list[list[VendorMetricInput]]:
    if payload.get("start_date") != since.isoformat() or payload.get("end_date") != until.isoformat():
        raise AdapterError("Threshold response does not match requested dates", code="HEALTH_DATE_MISMATCH")
    groups = []
    for kind, key, code, unit, low, high in (
        ("heart_rate_history", "heart_rate_bpm", LTHR, "bpm", 30, 240),
        ("speed_history", "speed_mps", LT_PACE, "s_per_km", 0.1, 20),
    ):
        for row in payload.get(kind, []):
            day = _date_in_window(row.get("date"), since, until)
            value = number(row.get(key), low, high, integer=code == LTHR)
            if value is not None:
                groups.append([_item(
                    "get_lactate_threshold", day, code, key,
                    value if code == LTHR else round(1000 / value, 3), unit,
                    {"observation": row, "precision": "device_estimate"},
                    measured_at=local_time(row.get("date")),
                )])
    return groups


def _latest_threshold(payload: dict, until: date, local_time: Callable) -> list[list[VendorMetricInput]]:
    keys = ("lactate_threshold_heart_rate_bpm", "lactate_threshold_speed_mps")
    if all(payload.get(key) is None for key in keys):
        return []
    day = day_of(payload.get("speed_hr_date"))
    if day > until:
        raise AdapterError("Garmin threshold is dated after the sync date", code="HEALTH_DATE_MISMATCH")
    rows = []
    for key, code, unit, low, high in zip(keys, (LTHR, LT_PACE), ("bpm", "s_per_km"),
                                         (30, 0.1), (240, 20), strict=True):
        value = number(payload.get(key), low, high, integer=code == LTHR)
        if value is not None:
            rows.append(_item(
                "get_lactate_threshold", day, code, key, value if code == LTHR else round(1000 / value, 3),
                unit, {"raw_value": value, "speed_hr_date": payload["speed_hr_date"], "precision": "device_estimate"},
                measured_at=local_time(payload["speed_hr_date"]),
            ))
    return [rows]


def _recovery(payload: dict, day: date) -> list[VendorMetricInput]:
    if day_of(payload.get("date")) != day:
        raise AdapterError("Recovery observation does not match requested date", code="HEALTH_DATE_MISMATCH")
    if payload.get("value_type") != "snapshot":
        return []
    value = number(payload.get("remaining_hours_at_snapshot"), 0, 336)
    if value is None:
        return []
    raw = {key: payload[key] for key in ("value_type", "source", "as_of", "state", "remaining_hours_at_snapshot")
           if key in payload}
    return [_item(RECOVERY_TOOL, day, "recovery.snapshot_duration", "remaining_hours_at_snapshot",
                  round(value * 3600), "s", {"observation": raw})]


def _battery(payload: list, since: date, until: date) -> list[list[VendorMetricInput]]:
    if not isinstance(payload, list):
        raise AdapterError("Invalid Body Battery response", code="HEALTH_SHAPE_INVALID")
    groups = []
    for row in payload:
        day = _date_in_window(row.get("date"), since, until)
        group = []
        for code, key in zip(BATTERY_CODES, ("body_battery_level", "charged", "drained"), strict=True):
            value = number(row.get(key), 0, 1000 if key != "body_battery_level" else 100)
            if value is not None:
                group.append(_item("get_body_battery", day, code, key, value, "score",
                                   {"raw_value": value} if group else {"observation": row}))
        groups.append(group)
    return groups
