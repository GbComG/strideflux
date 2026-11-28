"""Dedicated parser for the real ``querySportRecords`` text response.

This module intentionally does not alter the shared MCP JSON envelope gate.  It
accepts only the observed, human-readable records format and fails closed on
unknown fields, invalid units, incomplete records, or duplicate activity keys.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import hashlib
import json
import re
from typing import Any, Mapping

HEADER_RE = re.compile(
    r"^Sport Records — (?P<start>[0-9]{4}-[0-9]{2}-[0-9]{2}) to "
    r"(?P<end>[0-9]{4}-[0-9]{2}-[0-9]{2}) \((?P<count>[0-9]+) records\)$"
)
SEPARATOR = "========================"
RECORD_RE = re.compile(r"^(?P<index>[0-9]+)\. (?P<sport>.+) — (?P<day>[0-9]{4}-[0-9]{2}-[0-9]{2})$")
FIELD_RE = re.compile(r"^   (?P<key>[A-Za-z][A-Za-z ]*): (?P<value>.+)$")
DURATION_RE = re.compile(r"^(?P<minutes>[0-9]+):(?P<seconds>[0-9]{2})$")
DURATION_HMS_RE = re.compile(
    r"^(?P<hours>[0-9]+):(?P<minutes>[0-9]{2}):(?P<seconds>[0-9]{2})$"
)
DISTANCE_RE = re.compile(r"^(?P<km>[0-9]+(?:\.[0-9]{1,3})?) km$")
PACE_RE = re.compile(r"^(?P<minutes>[0-9]{1,2}):(?P<seconds>[0-9]{2}) /km$")
HR_RE = re.compile(r"^(?P<bpm>[0-9]{1,3}) bpm$")
CALORIES_RE = re.compile(r"^(?P<kcal>[0-9]+) kcal$")
COORDINATES_RE = re.compile(
    r"^(?P<lat>-?[0-9]+(?:\.[0-9]+)?), (?P<lon>-?[0-9]+(?:\.[0-9]+)?)$"
)
TIMESTAMP_RE = re.compile(r"^(?P<key>startTimestamp|endTimestamp)=(?P<value>[0-9]+)$")

OPTIONAL_FIELDS = frozenset({"Location", "Start Coordinates", "Average Pace", "Avg HR", "Calories"})
KNOWN_FIELDS = frozenset({
    "Location", "Start Coordinates", "Time Window", "Duration", "Distance",
    "Average Pace", "Avg HR", "Calories", "LabelId", "SportType",
})
MAX_DURATION_S = 24 * 60 * 60
MAX_DISTANCE_KM = 1000.0
MAX_PACE_S_PER_KM = 60 * 60


@dataclass(frozen=True, slots=True)
class RecordsTextOutcome:
    """Result of decoding and parsing one records response."""

    ok: bool
    records: tuple[dict[str, Any], ...] = ()
    header: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    source_text_sha256: str | None = None
    decoded_text_sha256: str | None = None
    source_text: str = field(default="", repr=False)
    decoded_text: str = field(default="", repr=False)

    def as_report(self) -> dict[str, Any]:
        result = {
            "parser": "records_text_v1",
            "record_count": len(self.records),
            "header": dict(self.header),
            "source_text_sha256": self.source_text_sha256,
            "decoded_text_sha256": self.decoded_text_sha256,
        }
        if self.error is not None:
            result["error"] = self.error
        return result


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _fail(error: str, *, source_text: str | None = None) -> RecordsTextOutcome:
    return RecordsTextOutcome(
        ok=False,
        error=error,
        source_text=source_text or "",
        source_text_sha256=_sha256(source_text) if source_text is not None else None,
    )


def _failure(error: str, *, source_text: str | None = None, decoded_text: str | None = None) -> RecordsTextOutcome:
    return RecordsTextOutcome(
        ok=False,
        error=error,
        source_text=source_text or "",
        decoded_text=decoded_text or "",
        source_text_sha256=_sha256(source_text) if source_text is not None else None,
        decoded_text_sha256=_sha256(decoded_text) if decoded_text is not None else None,
    )


def _decode_saved_text(value: Any) -> tuple[str | None, str | None]:
    """Decode the observed JSON-string wrapper around the records text.

    The real COROS response stores the summary as a quoted JSON string inside
    ``result.content[0].text``.  A plain text block is also accepted because MCP
    content text is normally plain; anything else is rejected.
    """
    if not isinstance(value, str) or not value.strip():
        return None, "EMPTY_TEXT"
    stripped = value.strip()
    if stripped.startswith('"') or stripped.endswith('"'):
        if not (stripped.startswith('"') and stripped.endswith('"')):
            return None, "TEXT_ENCODING_INVALID"
        try:
            decoded = json.loads(stripped)
        except (ValueError, TypeError, RecursionError):
            return None, "TEXT_ENCODING_INVALID"
        if not isinstance(decoded, str):
            return None, "TEXT_ENCODING_INVALID"
        return decoded, None
    return value, None


def _parse_duration(text: Any) -> tuple[int | None, str | None, str | None]:
    if text is None:
        return None, None, None
    if not isinstance(text, str):
        return None, None, "DURATION_INVALID"
    hms = DURATION_HMS_RE.fullmatch(text)
    ms = DURATION_RE.fullmatch(text)
    if hms:
        hours, minutes, seconds = (int(hms.group("hours")), int(hms.group("minutes")),
                                   int(hms.group("seconds")))
        if minutes > 59 or seconds > 59:
            return None, text, "DURATION_INVALID"
        total = hours * 3600 + minutes * 60 + seconds
    elif ms:
        minutes, seconds = int(ms.group("minutes")), int(ms.group("seconds"))
        if seconds > 59:
            return None, text, "DURATION_INVALID"
        total = minutes * 60 + seconds
    else:
        return None, text, "DURATION_INVALID"
    if not 0 < total <= MAX_DURATION_S:
        return None, text, "DURATION_INVALID"
    return total, text, None


def _parse_distance(text: Any) -> tuple[float | None, int | None, str | None, str | None]:
    if text is None:
        return None, None, None, None
    if not isinstance(text, str):
        return None, None, None, "DISTANCE_INVALID"
    match = DISTANCE_RE.fullmatch(text)
    if not match:
        return None, None, text, "DISTANCE_INVALID"
    try:
        km = float(match.group("km"))
    except ValueError:
        return None, None, text, "DISTANCE_INVALID"
    if not 0 < km <= MAX_DISTANCE_KM:
        return None, None, text, "DISTANCE_INVALID"
    return round(km, 3), round(km * 1000), text, None


def _parse_pace(text: Any) -> tuple[int | None, str | None, str | None]:
    if text is None:
        return None, None, None
    if not isinstance(text, str):
        return None, None, "PACE_INVALID"
    match = PACE_RE.fullmatch(text)
    if not match:
        return None, text, "PACE_INVALID"
    minutes, seconds = int(match.group("minutes")), int(match.group("seconds"))
    if seconds > 59:
        return None, text, "PACE_INVALID"
    total = minutes * 60 + seconds
    if not 0 < total <= MAX_PACE_S_PER_KM:
        return None, text, "PACE_INVALID"
    return total, text, None


def _parse_int_field(text: Any, pattern: re.Pattern[str], value_name: str,
                     minimum: int, maximum: int, error: str) -> tuple[int | None, str | None]:
    if text is None:
        return None, None
    if not isinstance(text, str):
        return None, error
    match = pattern.fullmatch(text)
    if not match:
        return None, error
    try:
        value = int(match.group(value_name))
    except (TypeError, ValueError):
        return None, error
    if not minimum <= value <= maximum:
        return None, error
    return value, None


def _pipe_segments(value: str) -> tuple[dict[str, str], str | None]:
    """Parse ``Key: value | Key: value`` without relying on field order."""
    fields: dict[str, str] = {}
    for raw in value.split(" | "):
        key, separator, item = raw.partition(": ")
        if not separator or not key or not item:
            return {}, "UNKNOWN_FORMAT"
        if key in fields:
            return {}, "DUPLICATE_FIELD"
        fields[key] = item
    return fields, None


def _parse_block(fields: Mapping[str, str]) -> tuple[dict[str, Any] | None, str | None]:
    segments: dict[str, str] = {}

    def add_segments(mapping: Mapping[str, str]) -> str | None:
        if segments.keys() & mapping.keys():
            return "DUPLICATE_FIELD"
        segments.update(mapping)
        return None

    for key, value in fields.items():
        if key in {"Location", "Start Coordinates"}:
            continue
        if key == "Time Window":
            parsed: dict[str, str] = {}
            for part in value.split(" | "):
                match = TIMESTAMP_RE.fullmatch(part)
                if not match:
                    return None, "TIMESTAMP_INVALID"
                subkey, subvalue = match.group("key"), match.group("value")
                if subkey in parsed:
                    return None, "DUPLICATE_FIELD"
                parsed[subkey] = subvalue
            if set(parsed) - {"startTimestamp", "endTimestamp"}:
                return None, "TIMESTAMP_INVALID"
            issue = add_segments(parsed)
            if issue:
                return None, issue
            continue
        allowed = {
            "Duration": {"Duration", "Distance"},
            "Distance": {"Duration", "Distance"},
            "Average Pace": {"Average Pace", "Avg HR", "Calories"},
            "Avg HR": {"Average Pace", "Avg HR", "Calories"},
            "Calories": {"Average Pace", "Avg HR", "Calories"},
            "LabelId": {"LabelId", "SportType"},
            "SportType": {"LabelId", "SportType"},
        }.get(key)
        if allowed is None:
            return None, "UNKNOWN_FIELD"
        parsed, issue = _pipe_segments(f"{key}: {value}")
        if issue:
            return None, issue
        if set(parsed) - allowed:
            return None, "UNKNOWN_FORMAT"
        issue = add_segments(parsed)
        if issue:
            return None, issue

    required = {"startTimestamp", "endTimestamp", "Duration", "Distance", "LabelId", "SportType"}
    if required - segments.keys():
        return None, "RECORD_INCOMPLETE"

    record: dict[str, Any] = {
        "location": fields.get("Location"),
        "start_latitude": None,
        "start_longitude": None,
        "start_timestamp": None,
        "end_timestamp": None,
        "duration_text": None,
        "duration_s": None,
        "distance_text": None,
        "distance_km": None,
        "distance_m": None,
        "avg_pace_text": None,
        "avg_pace_s_per_km": None,
        "avg_hr_bpm": None,
        "calories_kcal": None,
        "label_id": None,
        "sport_type": None,
        "source_record_id": None,
    }

    coordinates = fields.get("Start Coordinates")
    if coordinates is not None:
        match = COORDINATES_RE.fullmatch(coordinates)
        if not match:
            return None, "COORDINATES_INVALID"
        lat, lon = float(match.group("lat")), float(match.group("lon"))
        if not -90 <= lat <= 90 or not -180 <= lon <= 180:
            return None, "COORDINATES_INVALID"
        record["start_latitude"], record["start_longitude"] = lat, lon

    for key, target in (("startTimestamp", "start_timestamp"), ("endTimestamp", "end_timestamp")):
        value = segments[key]
        if not re.fullmatch(r"[0-9]+", value):
            return None, "TIMESTAMP_INVALID"
        number = int(value)
        if number <= 0 or number > 10_000_000_000:
            return None, "TIMESTAMP_INVALID"
        record[target] = number
    if record["end_timestamp"] <= record["start_timestamp"]:
        return None, "TIMESTAMP_INVALID"

    duration_s, duration_text, duration_issue = _parse_duration(segments["Duration"])
    if duration_issue:
        return None, "DURATION_INVALID"
    distance_km, distance_m, distance_text, distance_issue = _parse_distance(segments["Distance"])
    if distance_issue:
        return None, "DISTANCE_INVALID"
    record["duration_s"], record["duration_text"] = duration_s, duration_text
    record["distance_km"], record["distance_m"], record["distance_text"] = distance_km, distance_m, distance_text

    if "Average Pace" in segments:
        pace, pace_text, issue = _parse_pace(segments["Average Pace"])
        if issue:
            return None, "PACE_INVALID"
        record["avg_pace_s_per_km"], record["avg_pace_text"] = pace, pace_text
    if "Avg HR" in segments:
        hr, issue = _parse_int_field(segments["Avg HR"], HR_RE, "bpm", 1, 300, "HR_INVALID")
        if issue:
            return None, "HR_INVALID"
        record["avg_hr_bpm"] = hr
    if "Calories" in segments:
        calories, issue = _parse_int_field(
            segments["Calories"], CALORIES_RE, "kcal", 0, 100_000, "CALORIES_INVALID")
        if issue:
            return None, "CALORIES_INVALID"
        record["calories_kcal"] = calories

    label = segments["LabelId"]
    if not re.fullmatch(r"[0-9]{1,32}", label):
        return None, "LABEL_INVALID"
    if not re.fullmatch(r"[0-9]{1,5}", segments["SportType"]):
        return None, "SPORT_INVALID"
    sport = int(segments["SportType"])
    if not 1 <= sport <= 65535:
        return None, "SPORT_INVALID"
    record["label_id"], record["sport_type"] = label, sport
    record["source_record_id"] = f"{label}:{sport}"
    return record, None


def parse_records_text(text: str, *, source_text: str | None = None) -> RecordsTextOutcome:
    """Parse the observed human-readable records summary, fail-closed."""
    source_text = source_text if source_text is not None else text
    decoded = text
    if not isinstance(decoded, str) or not decoded.strip():
        return _failure("EMPTY_TEXT", source_text=source_text, decoded_text=decoded)
    lines = decoded.splitlines()
    if len(lines) < 3:
        return _failure("HEADER_INVALID", source_text=source_text, decoded_text=decoded)
    header = HEADER_RE.fullmatch(lines[0])
    if not header:
        return _failure("HEADER_INVALID", source_text=source_text, decoded_text=decoded)
    try:
        window_start = date.fromisoformat(header.group("start"))
        window_end = date.fromisoformat(header.group("end"))
    except ValueError:
        return _failure("HEADER_RANGE_INVALID", source_text=source_text, decoded_text=decoded)
    if window_start > window_end:
        return _failure("HEADER_RANGE_INVALID", source_text=source_text, decoded_text=decoded)
    if lines[1] != SEPARATOR:
        return _failure("HEADER_INVALID", source_text=source_text, decoded_text=decoded)
    expected_count = int(header.group("count"))

    index = 2
    if index < len(lines) and not lines[index].strip():
        index += 1
    records: list[dict[str, Any]] = []
    expected_record_index = 1
    while index < len(lines):
        if not lines[index].strip():
            index += 1
            continue
        head = RECORD_RE.fullmatch(lines[index])
        if not head:
            return _failure("UNKNOWN_FORMAT", source_text=source_text, decoded_text=decoded)
        position = int(head.group("index"))
        if position != expected_record_index:
            return _failure("RECORD_ORDER", source_text=source_text, decoded_text=decoded)
        try:
            day = date.fromisoformat(head.group("day"))
        except ValueError:
            return _failure("RECORD_DATE_INVALID", source_text=source_text, decoded_text=decoded)
        if day < window_start or day > window_end:
            return _failure("RECORD_DATE_INVALID", source_text=source_text, decoded_text=decoded)
        sport_name = head.group("sport").strip()
        if not sport_name:
            return _failure("RECORD_INCOMPLETE", source_text=source_text, decoded_text=decoded)
        index += 1
        raw_fields: dict[str, str] = {}
        while index < len(lines) and lines[index].strip():
            field_match = FIELD_RE.fullmatch(lines[index])
            if not field_match:
                return _failure("UNKNOWN_FORMAT", source_text=source_text, decoded_text=decoded)
            key = field_match.group("key")
            if key not in KNOWN_FIELDS:
                return _failure("UNKNOWN_FIELD", source_text=source_text, decoded_text=decoded)
            if key in raw_fields:
                return _failure("DUPLICATE_FIELD", source_text=source_text, decoded_text=decoded)
            raw_fields[key] = field_match.group("value")
            index += 1
        record, issue = _parse_block(raw_fields)
        if issue is not None or record is None:
            return _failure(issue or "RECORD_INCOMPLETE", source_text=source_text, decoded_text=decoded)
        record.update({
            "index": position,
            "sport_name": sport_name,
            "date": day.isoformat(),
        })
        records.append(record)
        expected_record_index += 1

    if len(records) != expected_count:
        return _failure("COUNT_MISMATCH", source_text=source_text, decoded_text=decoded)
    keys = [record["source_record_id"] for record in records]
    if len(set(keys)) != len(keys):
        return _failure("DUPLICATE_RECORD", source_text=source_text, decoded_text=decoded)
    return RecordsTextOutcome(
        ok=True,
        records=tuple(records),
        header={
            "window_start": window_start.isoformat(),
            "window_end": window_end.isoformat(),
            "declared_count": expected_count,
        },
        source_text=source_text,
        decoded_text=decoded,
        source_text_sha256=_sha256(source_text),
        decoded_text_sha256=_sha256(decoded),
    )


def parse_records_response(body: Any) -> RecordsTextOutcome:
    """Decode the real MCP result envelope, then parse the records text."""
    if not isinstance(body, dict):
        return _failure("NOT_OBJECT_BODY")
    if body.get("error"):
        return _failure("BODY_ERROR")
    result = body.get("result")
    if not isinstance(result, dict):
        return _failure("NO_RESULT")
    if result.get("isError", False) is not False or result.get("structuredContent") is not None:
        return _failure("TOOL_ERROR")
    content = result.get("content")
    if not isinstance(content, list) or not content:
        return _failure("NO_CONTENT")
    if len(content) != 1:
        return _failure("EXTRA_CONTENT")
    entry = content[0]
    if not isinstance(entry, dict) or entry.get("type") != "text":
        return _failure("NON_TEXT_CONTENT")
    source_text = entry.get("text")
    if not isinstance(source_text, str):
        return _failure("NON_TEXT_CONTENT")
    decoded, issue = _decode_saved_text(source_text)
    if issue is not None or decoded is None:
        return _failure(issue or "TEXT_ENCODING_INVALID", source_text=source_text)
    return parse_records_text(decoded, source_text=source_text)


def find_record(records: tuple[dict[str, Any], ...] | list[dict[str, Any]],
                label_id: str, sport_type: int) -> dict[str, Any] | None:
    for record in records:
        if record.get("label_id") == label_id and record.get("sport_type") == sport_type:
            return record
    return None
