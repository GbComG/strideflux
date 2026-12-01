"""COROS ``queryActivityLapData`` JSON parser and unit normalizer.

The real V1 response is a JSON object inside the MCP content string.  Only
units demonstrated by the target activity are converted; ambiguous fields
remain raw with an explicit ``UNVERIFIED`` marker.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import re
from typing import Any, Mapping

TOP_KEYS = frozenset({
    "source", "labelId", "sportType", "mode", "subMode", "columns",
    "lapGroups", "sportDataDetails",
})
GROUP_KEYS = frozenset({"type", "lapDistance", "fastLapIndexList", "laps"})
LAP_REQUIRED = frozenset({"lapIndex", "distance", "time", "totalLength"})
INT_RE = re.compile(r"^-?[0-9]+$")


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class LapDataOutcome:
    ok: bool
    error: str | None = None
    data: dict[str, Any] | None = None
    source_text: str | None = None
    decoded_text: str | None = None
    source_text_sha256: str | None = None
    decoded_text_sha256: str | None = None

    def as_report(self) -> dict[str, Any]:
        return {
            "parser": "activity_lap_json_v1",
            "ok": self.ok,
            "error": self.error,
            "source_text_sha256": self.source_text_sha256,
            "decoded_text_sha256": self.decoded_text_sha256,
            "source_text_length": len(self.source_text) if self.source_text else 0,
            "decoded_text_length": len(self.decoded_text) if self.decoded_text else 0,
            "data": self.data,
        }


def _failure(error: str, *, source_text: str | None = None,
             decoded_text: str | None = None) -> LapDataOutcome:
    return LapDataOutcome(
        ok=False,
        error=error,
        source_text=source_text,
        decoded_text=decoded_text,
        source_text_sha256=_sha256(source_text) if source_text is not None else None,
        decoded_text_sha256=_sha256(decoded_text) if decoded_text is not None else None,
    )


def _int(value: Any) -> int | None:
    if type(value) is int:
        return value
    if isinstance(value, str) and INT_RE.fullmatch(value):
        return int(value)
    return None


def _float(value: Any) -> float | None:
    if type(value) not in (int, float, str):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _group_key(group_type: int, distance_cm: int) -> str:
    """分组名只由**单圈距离**决定。

    实测同一 ``type`` 会配不同 ``lapDistance``（出现过 (2, 40000) 与 (2, 100000)），
    所以 ``type`` 不是单位、不能用来命名分组；它只作为原始元数据保留。
    """
    if group_type == -1:
        return "full"
    if distance_cm > 0:
        return f"{round(distance_cm / 100)}m"
    return f"group_type_{group_type}"


def _normalize_lap(lap: Mapping[str, Any]) -> dict[str, Any]:
    if not LAP_REQUIRED <= lap.keys():
        raise ValueError("LAP_FIELDS_INCOMPLETE")
    lap_index = _int(lap.get("lapIndex"))
    distance_cm = _int(lap.get("distance"))
    duration_s = _float(lap.get("time"))
    cumulative_s = _float(lap.get("totalLength"))
    if lap_index is None or lap_index < 1:
        raise ValueError("LAP_INDEX_INVALID")
    if distance_cm is None or distance_cm < 0:
        raise ValueError("LAP_DISTANCE_INVALID")
    if duration_s is None or duration_s <= 0 or cumulative_s is None or cumulative_s < 0:
        raise ValueError("LAP_DURATION_INVALID")
    distance_m = round(distance_cm / 100.0, 2)
    pace = _float(lap.get("avgPace"))
    pace_derived = False
    if pace is None and distance_m > 0:
        # 时间型圈（实测 distance=0、time>0）没有距离可除，绝不用 0 距离硬算配速。
        pace = round(duration_s / (distance_m / 1000.0), 2)
        pace_derived = True
    if pace is not None and pace <= 0:
        if distance_m > 0:
            raise ValueError("LAP_PACE_INVALID")
        # 时间型圈（distance=0）厂商给 avgPace=0：这是"没有配速"，不是坏数据。
        pace = None
    stride_cm = _float(lap.get("avgStrideLength"))
    speed_raw = _float(lap.get("avgSpeedV2"))
    result = {
        "lap_index": lap_index,
        "distance_cm": distance_cm,
        "distance_m": distance_m,
        "duration_s": round(duration_s, 2),
        "cumulative_s": round(cumulative_s, 2),
        "avg_pace_s_per_km": round(pace, 2) if pace is not None else None,
        "pace_derived": pace_derived,
        "avg_speed_v2_raw": speed_raw,
        "avg_speed_kmh_inferred": round(speed_raw / 100.0, 4) if speed_raw is not None else None,
        "avg_power_w": _int(lap.get("avgPower")),
        "avg_hr_bpm": _int(lap.get("avgHr")),
        "max_hr_bpm": _int(lap.get("maxHr")),
        "avg_cadence_spm": _int(lap.get("avgCadence")),
        "max_cadence_spm": _int(lap.get("maxCadence")),
        "avg_stride_cm": stride_cm,
        "avg_stride_m": round(stride_cm / 100.0, 3) if stride_cm is not None else None,
        "ground_time_raw": _float(lap.get("groundTime")),
        "ground_time_unit": "UNVERIFIED",
        "stride_height_raw": _float(lap.get("strideHeight")),
        "stride_height_unit": "UNVERIFIED",
        "stride_ratio_raw": _float(lap.get("strideRatio")),
        "stride_ratio_unit": "UNVERIFIED",
        "ground_balance_raw": _float(lap.get("groundBalance")),
        "ground_balance_unit": "UNVERIFIED",
        "form_power_raw": _float(lap.get("formPower")),
        "form_power_unit": "UNVERIFIED",
        "leg_stiffness_raw": _float(lap.get("legStiffness")),
        "leg_stiffness_unit": "UNVERIFIED",
        "elevation_gain_m": _float(lap.get("elevGain")),
        "elevation_loss_m": _float(lap.get("totalDescent")),
        "body_temperature_raw": _float(lap.get("bodyTemperature")),
        "body_temperature_unit": "UNVERIFIED",
        "fast_lap": False,
    }
    return result


def parse_lap_data(data: Any, *, expected_label_id: str,
                   expected_sport_type: int) -> LapDataOutcome:
    """Validate the observed lap JSON shape and normalize known units."""
    if not isinstance(data, Mapping):
        return _failure("LAP_DATA_NOT_OBJECT")
    missing = sorted(TOP_KEYS - data.keys())
    if missing:
        return _failure("LAP_TOP_LEVEL_INCOMPLETE")
    if data.get("source") != "activityDetail":
        return _failure("LAP_SOURCE_INVALID")
    if str(data.get("labelId")) != str(expected_label_id):
        return _failure("LAP_LABEL_MISMATCH")
    sport_type = _int(data.get("sportType"))
    if sport_type != expected_sport_type:
        return _failure("LAP_SPORT_MISMATCH")
    columns = data.get("columns")
    groups = data.get("lapGroups")
    details = data.get("sportDataDetails")
    if not isinstance(columns, list) or not columns:
        return _failure("LAP_COLUMNS_INVALID")
    column_names = []
    for column in columns:
        if not isinstance(column, Mapping) or not isinstance(column.get("name"), str):
            return _failure("LAP_COLUMNS_INVALID")
        column_names.append(column["name"])
    if len(column_names) != len(set(column_names)):
        return _failure("LAP_COLUMNS_DUPLICATE")
    if not isinstance(groups, list) or not groups:
        return _failure("LAP_GROUPS_INVALID")
    if not isinstance(details, list):
        return _failure("LAP_SPORT_DATA_DETAILS_INVALID")

    normalized_groups: list[dict[str, Any]] = []
    total_laps = 0
    for group in groups:
        if not isinstance(group, Mapping) or not GROUP_KEYS <= group.keys():
            return _failure("LAP_GROUP_INCOMPLETE")
        group_type = _int(group.get("type"))
        lap_distance_cm = _int(group.get("lapDistance"))
        fast_indices = group.get("fastLapIndexList")
        rows = group.get("laps")
        if group_type is None:
            return _failure("LAP_GROUP_TYPE_INVALID")
        # 不按 type 白名单拒绝：实测 (10,100000)/(11,500000)/(12,1000000)/(2,40000)/(2,100000)
        # 都存在，type 只是原始元数据。真正的结构约束是"单圈距离必须为正"（full 组除外）。
        if lap_distance_cm is None or lap_distance_cm <= 0:
            if group_type != -1:
                return _failure("LAP_GROUP_DISTANCE_INVALID")
        if (not isinstance(fast_indices, list)
                or any(_int(index) is None for index in fast_indices)):
            return _failure("LAP_FAST_INDEX_INVALID")
        if not isinstance(rows, list) or not rows:
            return _failure("LAP_ROWS_INVALID")
        normalized_rows = []
        seen_indices = set()
        for row in rows:
            if not isinstance(row, Mapping):
                return _failure("LAP_ROW_INVALID")
            try:
                normalized = _normalize_lap(row)
            except ValueError as exc:
                return _failure(str(exc))
            if normalized["lap_index"] in seen_indices:
                return _failure("LAP_INDEX_DUPLICATE")
            seen_indices.add(normalized["lap_index"])
            normalized["fast_lap"] = normalized["lap_index"] in {
                int(index) for index in fast_indices
            }
            normalized_rows.append(normalized)
        total_laps += len(normalized_rows)
        key = _group_key(group_type, lap_distance_cm)
        if any(group["group_key"] == key for group in normalized_groups):
            # 同一单圈距离可能出现不同 type（实测同时有 (10,100000) 与 (2,100000)）：
            # 用 type 消歧，绝不合并两个不同分组。
            key = f"{key}__type{group_type}"
        normalized_groups.append({
            "group_key": key,
            "type": group_type,
            "lap_distance_cm": lap_distance_cm,
            "lap_distance_m": round(lap_distance_cm / 100.0, 2) if lap_distance_cm else None,
            "fast_lap_index_list": [int(index) for index in fast_indices],
            "lap_count": len(normalized_rows),
            "distance_sum_m": round(sum(row["distance_m"] for row in normalized_rows), 2),
            "duration_sum_s": round(sum(row["duration_s"] for row in normalized_rows), 2),
            "laps": normalized_rows,
        })
    return LapDataOutcome(
        ok=True,
        data={
            "source": data["source"],
            "label_id": str(data["labelId"]),
            "sport_type": sport_type,
            "mode": _int(data.get("mode")),
            "sub_mode": _int(data.get("subMode")),
            "column_names": column_names,
            "sport_data_details": details,
            "group_count": len(normalized_groups),
            "lap_count_total": total_laps,
            "groups": normalized_groups,
        },
    )


def parse_laps_response(body: Any, *, expected_label_id: str,
                        expected_sport_type: int) -> LapDataOutcome:
    """Decode the MCP JSON-string envelope around the lap object."""
    if not isinstance(body, Mapping):
        return _failure("LAP_ENVELOPE_INVALID")
    result = body.get("result")
    if not isinstance(result, Mapping) or result.get("isError") is True:
        return _failure("LAP_ENVELOPE_INVALID")
    entries = result.get("content")
    if not isinstance(entries, list) or len(entries) != 1:
        return _failure("LAP_CONTENT_INVALID")
    entry = entries[0]
    if (not isinstance(entry, Mapping) or entry.get("type") != "text"
            or not isinstance(entry.get("text"), str)):
        return _failure("LAP_CONTENT_INVALID")
    source_text = entry["text"]
    try:
        decoded = json.loads(source_text)
    except (json.JSONDecodeError, TypeError, UnicodeError):
        return _failure("LAP_NOT_JSON_STRING", source_text=source_text)
    if not isinstance(decoded, Mapping):
        return _failure("LAP_DATA_NOT_OBJECT", source_text=source_text)
    outcome = parse_lap_data(
        decoded,
        expected_label_id=expected_label_id,
        expected_sport_type=expected_sport_type,
    )
    return LapDataOutcome(
        ok=outcome.ok,
        error=outcome.error,
        data=outcome.data,
        source_text=source_text,
        decoded_text=json.dumps(decoded, ensure_ascii=False, separators=(",", ":")),
        source_text_sha256=_sha256(source_text),
        decoded_text_sha256=_sha256(
            json.dumps(decoded, ensure_ascii=False, separators=(",", ":"))),
    )


__all__ = ["LapDataOutcome", "parse_lap_data", "parse_laps_response"]
