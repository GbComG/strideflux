"""COROS ``getActivityDetail`` human-readable text parser.

The real V1 response is a plain-text activity card wrapped in a JSON string,
not the JSON object shape expected by the generic gate.  This parser is
deliberately restricted to the observed detail card and fails closed on
unknown fields, duplicate keys, or missing required metrics.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any, Mapping

#: 卡片首行的徽标随运动类型变化（跑步/骑行各自的 emoji），不能钉死某一个。
#: 只剥掉开头那段非 ASCII 徽标；运动名本身仍要求非空。
HEADER_RE = re.compile(r"^(?:[^\x00-\x7f]+\s+)?(?P<sport>[^\n]+?)\s+Activity Details$")
SEPARATOR_LEN = 40
LINE_RE = re.compile(r"^(?P<key>[A-Za-z][A-Za-z0-9 /]*): (?P<value>[^\n]+)$")
DURATION_RE = re.compile(r"^(?:(?P<h>[0-9]+):)?(?P<m>[0-5]?[0-9]):(?P<s>[0-5][0-9])$")
PACE_RE = re.compile(r"^(?P<m>[0-9]+):(?P<s>[0-5][0-9]) /km$")
DISTANCE_RE = re.compile(r"^(?P<value>[0-9]+(?:\.[0-9]+)?) km$")
HR_RE = re.compile(r"^(?P<value>[0-9]+) bpm$")
CADENCE_RE = re.compile(r"^(?P<value>[0-9]+) spm$")
STRIDE_RE = re.compile(r"^(?P<value>[0-9]+(?:\.[0-9]+)?) m$")
POWER_RE = re.compile(r"^(?P<value>[0-9]+) W$")
CALORIES_RE = re.compile(r"^(?P<value>[0-9]+) kcal$")
ELEVATION_RE = re.compile(
    r"^(?P<gain>[0-9]+(?:\.[0-9]+)?) m / (?P<loss>[0-9]+(?:\.[0-9]+)?) m$")
NUMBER_RE = re.compile(r"^(?P<value>[0-9]+(?:\.[0-9]+)?)$")
#: 骑行等卡片只给速度（实测 ``Average Speed`` / ``Moving Average Speed`` / ``Max Speed``）。
SPEED_RE = re.compile(r"^(?P<value>[0-9]+(?:\.[0-9]{1,3})?) km/h$")
#: 不足 1 公里时距离用米。
DISTANCE_METRES_RE = re.compile(r"^(?P<value>[0-9]{1,6}) m$")
#: ``Performance`` 实测既有词（Good/Poor）也有数字哨兵（-1）。
PERFORMANCE_RE = re.compile(r"^(?:[A-Za-z][A-Za-z ]*|-?[0-9]+)$")

FIELDS = frozenset({
    "Workout Time", "Distance", "Total Time", "Average Pace", "Adjusted Pace",
    "Moving Average Pace", "Best Kilometer", "Average Heart Rate",
    "Average Cadence", "Average Stride Length", "Average Power",
    "Average Speed", "Moving Average Speed", "Max Speed",
    "Elevation Gain / Loss", "Calories", "Training Load", "Aerobic TE",
    "Anaerobic TE", "Training Focus", "Performance", "Perceived Effort",
})
REQUIRED = frozenset({"Workout Time", "Total Time", "Calories"})


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class DetailTextOutcome:
    ok: bool
    error: str | None = None
    detail: dict[str, Any] | None = None
    source_text: str | None = None
    decoded_text: str | None = None
    source_text_sha256: str | None = None
    decoded_text_sha256: str | None = None

    def as_report(self) -> dict[str, Any]:
        return {
            "parser": "activity_detail_text_v1",
            "ok": self.ok,
            "error": self.error,
            "source_text_sha256": self.source_text_sha256,
            "decoded_text_sha256": self.decoded_text_sha256,
            "source_text_length": len(self.source_text) if self.source_text else 0,
            "decoded_text_length": len(self.decoded_text) if self.decoded_text else 0,
            "detail": self.detail,
        }


def _failure(error: str, *, source_text: str | None = None,
             decoded_text: str | None = None) -> DetailTextOutcome:
    return DetailTextOutcome(
        ok=False,
        error=error,
        source_text=source_text,
        decoded_text=decoded_text,
        source_text_sha256=_sha256(source_text) if source_text is not None else None,
        decoded_text_sha256=_sha256(decoded_text) if decoded_text is not None else None,
    )


def _seconds(value: str) -> int | None:
    match = DURATION_RE.fullmatch(value)
    if not match:
        return None
    hours = int(match.group("h") or 0)
    minutes = int(match.group("m"))
    seconds = int(match.group("s"))
    return hours * 3600 + minutes * 60 + seconds


def _pace(value: str) -> int | None:
    match = PACE_RE.fullmatch(value)
    if not match:
        return None
    return int(match.group("m")) * 60 + int(match.group("s"))


def _number(value: str, unit_pattern: re.Pattern[str]) -> float | int | None:
    match = unit_pattern.fullmatch(value)
    if not match:
        return None
    raw = match.group("value")
    return float(raw) if "." in raw else int(raw)


def _float(value: str) -> float | None:
    match = NUMBER_RE.fullmatch(value)
    return float(match.group("value")) if match else None


def parse_detail_text(text: str) -> DetailTextOutcome:
    """Parse the observed activity detail card without inventing fields.

    真实卡片随运动类型差异很大（跑步有配速/步频，骑行只有速度，力量可能连距离都没有），
    因此：必填项只保留每张卡片都有的三项；其余"有则严格校验、无则留 None"，
    绝不把缺失值填成 0，也不丢弃未知字段的诊断信息。
    """
    if not isinstance(text, str) or not text.strip():
        return _failure("DETAIL_TEXT_EMPTY")
    lines = text.splitlines()
    header = HEADER_RE.fullmatch(lines[0]) if lines else None
    if len(lines) < 4 or header is None:
        return _failure("DETAIL_HEADER_INVALID", decoded_text=text)
    sport = header.group("sport").strip()
    if set(lines[1]) != {"="} or len(lines[1]) != SEPARATOR_LEN:
        return _failure("DETAIL_SEPARATOR_INVALID", decoded_text=text)

    fields: dict[str, str] = {}
    for line in lines[2:]:
        if not line.strip():
            continue
        if set(line) == {"="}:
            # 实测有的卡片在末尾再补一条分隔线；它不是字段，忽略但不影响其它校验。
            continue
        match = LINE_RE.fullmatch(line)
        if not match:
            return _failure("DETAIL_LINE_INVALID", decoded_text=text)
        key, value = match.group("key"), match.group("value")
        if key not in FIELDS:
            return _failure("DETAIL_UNKNOWN_FIELD", decoded_text=text)
        if key in fields:
            return _failure("DETAIL_DUPLICATE_FIELD", decoded_text=text)
        fields[key] = value
    missing = sorted(REQUIRED - fields.keys())
    if missing:
        return _failure("DETAIL_INCOMPLETE", decoded_text=text)

    detail: dict[str, Any] = {
        "sport_name": sport,
        "workout_time_text": fields["Workout Time"],
        "workout_time_s": _seconds(fields["Workout Time"]),
        "total_time_text": fields["Total Time"],
        "total_time_s": _seconds(fields["Total Time"]),
        "distance_text": fields.get("Distance"),
        "distance_km": None,
        "distance_m": None,
        "avg_pace_text": fields.get("Average Pace"),
        "avg_pace_s_per_km": None,
        "adjusted_pace_text": fields.get("Adjusted Pace"),
        "adjusted_pace_s_per_km": None,
        "moving_avg_pace_text": fields.get("Moving Average Pace"),
        "moving_avg_pace_s_per_km": None,
        "best_kilometer_text": fields.get("Best Kilometer"),
        "best_kilometer_s_per_km": None,
        "avg_speed_text": fields.get("Average Speed"),
        "avg_speed_kph": None,
        "moving_avg_speed_text": fields.get("Moving Average Speed"),
        "moving_avg_speed_kph": None,
        "max_speed_text": fields.get("Max Speed"),
        "max_speed_kph": None,
        "avg_hr_bpm": _number(fields["Average Heart Rate"], HR_RE) if "Average Heart Rate" in fields else None,
        "calories_kcal": _number(fields["Calories"], CALORIES_RE),
        "avg_cadence_spm": None,
        "avg_stride_m": None,
        "avg_power_w": None,
        "elevation_gain_m": None,
        "elevation_loss_m": None,
        "training_load": None,
        "aerobic_te": None,
        "anaerobic_te": None,
        "training_focus": fields.get("Training Focus"),
        "performance": fields.get("Performance"),
        "perceived_effort": fields.get("Perceived Effort"),
    }

    if detail["workout_time_s"] is None:
        return _failure("DETAIL_DURATION_INVALID", decoded_text=text)
    if detail["total_time_s"] is None:
        return _failure("DETAIL_DURATION_INVALID", decoded_text=text)
    if detail["calories_kcal"] is None:
        return _failure("DETAIL_CALORIES_INVALID", decoded_text=text)

    if "Average Heart Rate" in fields:
        if detail["avg_hr_bpm"] is None:
            return _failure("DETAIL_HR_INVALID", decoded_text=text)

    if "Distance" in fields:
        raw_distance = fields["Distance"]
        km_match = DISTANCE_RE.fullmatch(raw_distance)
        metres_match = DISTANCE_METRES_RE.fullmatch(raw_distance)
        if km_match:
            km = float(km_match.group("value"))
            detail["distance_km"] = km
            detail["distance_m"] = round(km * 1000, 2)
        elif metres_match:
            metres = int(metres_match.group("value"))
            detail["distance_km"] = round(metres / 1000, 3)
            detail["distance_m"] = float(metres)
        else:
            return _failure("DETAIL_DISTANCE_INVALID", decoded_text=text)

    for key, target in (
        ("Average Pace", "avg_pace_s_per_km"),
        ("Adjusted Pace", "adjusted_pace_s_per_km"),
        ("Moving Average Pace", "moving_avg_pace_s_per_km"),
        ("Best Kilometer", "best_kilometer_s_per_km"),
    ):
        if key in fields:
            value = _pace(fields[key])
            if value is None:
                return _failure("DETAIL_PACE_INVALID", decoded_text=text)
            detail[target] = value

    for key, target in (
        ("Average Speed", "avg_speed_kph"),
        ("Moving Average Speed", "moving_avg_speed_kph"),
        ("Max Speed", "max_speed_kph"),
    ):
        if key in fields:
            value = _number(fields[key], SPEED_RE)
            if value is None:
                return _failure("DETAIL_SPEED_INVALID", decoded_text=text)
            detail[target] = float(value)

    if "Average Cadence" in fields:
        detail["avg_cadence_spm"] = _number(fields["Average Cadence"], CADENCE_RE)
        if detail["avg_cadence_spm"] is None:
            return _failure("DETAIL_CADENCE_INVALID", decoded_text=text)
    if "Average Stride Length" in fields:
        detail["avg_stride_m"] = _number(fields["Average Stride Length"], STRIDE_RE)
        if detail["avg_stride_m"] is None:
            return _failure("DETAIL_STRIDE_INVALID", decoded_text=text)
    if "Average Power" in fields:
        detail["avg_power_w"] = _number(fields["Average Power"], POWER_RE)
        if detail["avg_power_w"] is None:
            return _failure("DETAIL_POWER_INVALID", decoded_text=text)
    if "Elevation Gain / Loss" in fields:
        elevation = ELEVATION_RE.fullmatch(fields["Elevation Gain / Loss"])
        if not elevation:
            return _failure("DETAIL_ELEVATION_INVALID", decoded_text=text)
        detail["elevation_gain_m"] = float(elevation.group("gain"))
        detail["elevation_loss_m"] = float(elevation.group("loss"))
    if "Training Load" in fields:
        detail["training_load"] = _float(fields["Training Load"])
        if detail["training_load"] is None:
            return _failure("DETAIL_TRAINING_LOAD_INVALID", decoded_text=text)
    if "Aerobic TE" in fields:
        detail["aerobic_te"] = _float(fields["Aerobic TE"])
        if detail["aerobic_te"] is None:
            return _failure("DETAIL_TE_INVALID", decoded_text=text)
    if "Anaerobic TE" in fields:
        detail["anaerobic_te"] = _float(fields["Anaerobic TE"])
        if detail["anaerobic_te"] is None:
            return _failure("DETAIL_TE_INVALID", decoded_text=text)
    if "Performance" in fields:
        if not PERFORMANCE_RE.fullmatch(fields["Performance"]):
            return _failure("DETAIL_PERFORMANCE_INVALID", decoded_text=text)
    if "Perceived Effort" in fields:
        if not PERFORMANCE_RE.fullmatch(fields["Perceived Effort"]):
            return _failure("DETAIL_EFFORT_INVALID", decoded_text=text)

    detail["workout_total_consistent"] = (
        detail["workout_time_s"] == detail["total_time_s"])
    return DetailTextOutcome(
        ok=True,
        detail=detail,
        decoded_text=text,
        decoded_text_sha256=_sha256(text),
    )


def parse_detail_response(body: Any) -> DetailTextOutcome:
    """Decode the MCP JSON string envelope around the detail card."""
    if not isinstance(body, Mapping) or "error" in body:
        return _failure("DETAIL_ENVELOPE_INVALID")
    result = body.get("result")
    if not isinstance(result, Mapping) or result.get("isError", False) is not False or result.get("structuredContent") is not None:
        return _failure("DETAIL_ENVELOPE_INVALID")
    entries = result.get("content")
    if not isinstance(entries, list) or len(entries) != 1:
        return _failure("DETAIL_CONTENT_INVALID")
    entry = entries[0]
    if (not isinstance(entry, Mapping) or entry.get("type") != "text"
            or not isinstance(entry.get("text"), str)):
        return _failure("DETAIL_CONTENT_INVALID")
    source_text = entry["text"]
    try:
        decoded = json.loads(source_text)
    except (json.JSONDecodeError, TypeError, UnicodeError):
        return _failure("DETAIL_NOT_JSON_STRING", source_text=source_text)
    if not isinstance(decoded, str):
        return _failure("DETAIL_TEXT_NOT_STRING", source_text=source_text)
    outcome = parse_detail_text(decoded)
    if not outcome.ok:
        return DetailTextOutcome(
            ok=False, error=outcome.error, detail=None,
            source_text=source_text, decoded_text=decoded,
            source_text_sha256=_sha256(source_text),
            decoded_text_sha256=_sha256(decoded),
        )
    return DetailTextOutcome(
        ok=True, error=None, detail=outcome.detail,
        source_text=source_text, decoded_text=decoded,
        source_text_sha256=_sha256(source_text),
        decoded_text_sha256=_sha256(decoded),
    )


__all__ = ["DetailTextOutcome", "parse_detail_response", "parse_detail_text"]
