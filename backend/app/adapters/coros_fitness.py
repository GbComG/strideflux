"""COROS fitness-assessment text parser (observed CN MCP 34-tool inventory).

Real shape (``queryFitnessAssessmentOverview`` with empty arguments)::

    Fitness Assessment Overview
    ========================

    VO2max: 68
    Running Level: 93
    Threshold Pace: 3:50 /km
    5 km Prediction: 18:17
    10 km Prediction: 37:42
    Half Marathon Prediction: 1:23:11
    Marathon Prediction: 2:52:27

This is a **snapshot**: the response carries no date, so nothing is persisted to
``vendor_metrics`` (a daily key would require inventing a date). The parsed values
are returned for reporting/projection and the caller records the date as
UNVERIFIED. Unknown lines or unparsable values fail closed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.adapters.base import AdapterError
from app.adapters.coros_hrv import _text

HEADER = "Fitness Assessment Overview"
_PACE = re.compile(r"(\d{1,2}):(\d{2})\s*/km")
_DURATION = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})")
_INT = re.compile(r"\d{1,3}")
MAX_VO2MAX = 100
MAX_RUNNING_LEVEL = 200
MAX_PACE_S = 30 * 60
MAX_PREDICTION_S = 6 * 3600
PREDICTIONS = {
    "5 km Prediction": "5k",
    "10 km Prediction": "10k",
    "Half Marathon Prediction": "half_marathon",
    "Marathon Prediction": "marathon",
}


@dataclass(frozen=True, slots=True)
class FitnessAssessmentSnapshot:
    """Parsed snapshot; ``local_date`` is intentionally ``None`` (no date in response)."""

    vo2max: int | None = None
    running_level: int | None = None
    threshold_pace_s_per_km: float | None = None
    predictions_s: dict[str, int] = field(default_factory=dict)
    raw_ref: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "vo2max": self.vo2max,
            "running_level": self.running_level,
            "threshold_pace_s_per_km": self.threshold_pace_s_per_km,
            "predictions_s": dict(self.predictions_s),
            "local_date": None,
            "date_verified": False,
        }


def _duration_seconds(raw: str) -> int:
    found = _DURATION.fullmatch(raw)
    if found is None:
        raise AdapterError("Invalid COROS prediction duration", code="HEALTH_SHAPE_INVALID")
    hours = int(found.group(1) or 0)
    minutes, seconds = int(found.group(2)), int(found.group(3))
    if minutes > 59 or seconds > 59:
        raise AdapterError("Invalid COROS prediction duration", code="HEALTH_SHAPE_INVALID")
    total = hours * 3600 + minutes * 60 + seconds
    if not 0 < total <= MAX_PREDICTION_S:
        raise AdapterError("COROS prediction out of range", code="HEALTH_SHAPE_INVALID")
    return total


def parse_fitness_response(body: dict) -> FitnessAssessmentSnapshot:
    lines = [line.strip() for line in _text(body, "fitness assessment").splitlines() if line.strip()]
    if not lines or lines[0] != HEADER:
        raise AdapterError("Unknown COROS fitness assessment response", code="HEALTH_SHAPE_UNVERIFIED")

    vo2max: int | None = None
    level: int | None = None
    pace: float | None = None
    predictions: dict[str, int] = {}
    seen: set[str] = set()
    for line in lines[1:]:
        if set(line) <= {"="}:
            continue
        key, separator, value = line.partition(": ")
        if not separator:
            raise AdapterError("Unknown COROS fitness line", code="HEALTH_SHAPE_UNVERIFIED")
        if key in seen:
            raise AdapterError("Duplicate COROS fitness field", code="HEALTH_SHAPE_INVALID")
        seen.add(key)
        if key == "VO2max":
            if _INT.fullmatch(value) is None:
                raise AdapterError("Invalid COROS VO2max", code="HEALTH_SHAPE_INVALID")
            vo2max = int(value)
            if not 0 < vo2max <= MAX_VO2MAX:
                raise AdapterError("COROS VO2max out of range", code="HEALTH_SHAPE_INVALID")
        elif key == "Running Level":
            if _INT.fullmatch(value) is None:
                raise AdapterError("Invalid COROS running level", code="HEALTH_SHAPE_INVALID")
            level = int(value)
            if not 0 <= level <= MAX_RUNNING_LEVEL:
                raise AdapterError("COROS running level out of range", code="HEALTH_SHAPE_INVALID")
        elif key == "Threshold Pace":
            found = _PACE.fullmatch(value)
            if found is None:
                raise AdapterError("Invalid COROS threshold pace", code="HEALTH_SHAPE_INVALID")
            minutes, seconds = int(found.group(1)), int(found.group(2))
            if seconds > 59:
                raise AdapterError("Invalid COROS threshold pace", code="HEALTH_SHAPE_INVALID")
            pace = float(minutes * 60 + seconds)
            if not 0 < pace <= MAX_PACE_S:
                raise AdapterError("COROS threshold pace out of range", code="HEALTH_SHAPE_INVALID")
        elif key in PREDICTIONS:
            predictions[PREDICTIONS[key]] = _duration_seconds(value)
        else:
            raise AdapterError("Unknown COROS fitness field", code="HEALTH_SHAPE_UNVERIFIED")

    if vo2max is None and level is None and pace is None and not predictions:
        raise AdapterError("COROS fitness snapshot has no known fields", code="HEALTH_NO_VERIFIED_DATA")
    return FitnessAssessmentSnapshot(
        vo2max=vo2max,
        running_level=level,
        threshold_pace_s_per_km=pace,
        predictions_s=predictions,
        raw_ref={"tool": "queryFitnessAssessmentOverview", "raw_lines": lines},
    )
