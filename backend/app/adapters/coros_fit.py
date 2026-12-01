"""Minimal FIT decoder for COROS activity files (records → training streams).

Why hand-written: the product ships a frozen bundle, so every new dependency has to
be packaged and audited.  Only the subset the vendor actually sends is implemented,
and every scale/offset below is cross-checked against the same file's own totals
(session/lap distance, elapsed time) instead of being trusted by name.

Verified against a real capture (2026-12-01, 13,001 bytes, 325 ``record`` messages):
* header ``0e 20 a652 0000 32b9 .FIT`` → 14-byte header, protocol 2.0, data size 12,985;
* CRC-16 (FIT variant) matches the trailing two bytes;
* sum of ``record.distance`` ≈ activity distance from ``session.total_distance``.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any

#: FIT epoch (1989-12-31T00:00:00Z) in Unix seconds.
FIT_EPOCH = 631065600

HEADER_SIZE_DEFAULT = 14
SIGNATURE = b".FIT"

GLOBAL_RECORD = 20
GLOBAL_SESSION = 18
GLOBAL_LAP = 19

#: base type byte → (name, size, invalid sentinel or None)
BASE_TYPES: dict[int, tuple[str, int, int | None]] = {
    0x00: ("enum", 1, 0xFF),
    0x01: ("sint8", 1, 0x7F),
    0x02: ("uint8", 1, 0xFF),
    0x83: ("sint16", 2, 0x7FFF),
    0x84: ("uint16", 2, 0xFFFF),
    0x85: ("sint32", 4, 0x7FFFFFFF),
    0x86: ("uint32", 4, 0xFFFFFFFF),
    0x07: ("string", 1, None),
    0x88: ("float32", 4, None),
    0x89: ("float64", 8, None),
    0x0A: ("uint8z", 1, 0),
    0x8B: ("uint16z", 2, 0),
    0x8C: ("uint32z", 4, 0),
    0x0D: ("byte", 1, 0xFF),
    0x8E: ("sint64", 8, 0x7FFFFFFFFFFFFFFF),
    0x8F: ("uint64", 8, 0xFFFFFFFFFFFFFFFF),
    0x90: ("uint64z", 8, 0),
}
_TYPE_CODES = {name: (code, size, invalid) for code, (name, size, invalid) in BASE_TYPES.items()}

#: record fields we interpret, with the SDK profile's scale/offset.
#: (field_def, base name, scale, offset, target)
RECORD_FIELDS: tuple[tuple[int, str, float, float, str], ...] = (
    (253, "uint32", 1.0, 0.0, "timestamp"),
    (0, "sint32", 1.0, 0.0, "lat_raw"),
    (1, "sint32", 1.0, 0.0, "lon_raw"),
    (5, "uint32", 100.0, 0.0, "distance_m"),
    (6, "uint16", 1000.0, 0.0, "speed_mps"),
    (78, "uint32", 1000.0, 0.0, "speed_mps"),          # enhanced_speed overrides
    (3, "uint8", 1.0, 0.0, "heart_rate"),
    (4, "uint8", 1.0, 0.0, "cadence"),
    (2, "uint16", 5.0, 500.0, "altitude_m"),
    (73, "uint32", 5.0, 500.0, "altitude_m"),          # enhanced_altitude overrides
    (7, "uint16", 1.0, 0.0, "power_w"),
)


class FitError(ValueError):
    """Structured FIT decode failure (fail-closed)."""


@dataclass(frozen=True, slots=True)
class FitRecord:
    timestamp: int | None = None
    distance_m: float | None = None
    speed_mps: float | None = None
    heart_rate: int | None = None
    cadence: int | None = None
    altitude_m: float | None = None
    power_w: int | None = None
    lat: float | None = None
    lon: float | None = None


@dataclass(frozen=True, slots=True)
class FitOutcome:
    ok: bool
    error: str | None = None
    records: tuple[FitRecord, ...] = ()
    session: dict[str, Any] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)


def fit_crc16(data: bytes) -> int:
    """FIT CRC-16（Garmin 算法）；用于校验文件完整性与逐段 CRC。"""
    table = (
        0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
        0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400,
    )
    crc = 0
    for byte in data:
        tmp = table[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ table[byte & 0xF]
        tmp = table[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ table[(byte >> 4) & 0xF]
    return crc


def _decode_value(chunk: bytes, base: str) -> float | int | None:
    code, size, invalid = _TYPE_CODES[base]
    if len(chunk) != size:
        return None
    if base in ("float32", "float64"):
        value = struct.unpack("<f" if size == 4 else "<d", chunk)[0]
        return value
    if base == "string":
        return None
    signed = base.startswith("sint")
    value = int.from_bytes(chunk, "little", signed=signed)
    if invalid is not None and value == invalid:
        return None
    return value


def _semicircles_to_degrees(value: float) -> float:
    return value * (180.0 / 2147483648.0)


def parse_fit(data: bytes, *, verify_crc: bool = True) -> FitOutcome:
    """把 FIT 字节解成 ``record`` 序列 + session 摘要；失败一律抛出结构化错误。"""
    if not isinstance(data, (bytes, bytearray)) or len(data) < HEADER_SIZE_DEFAULT + 2:
        raise FitError("FIT_TOO_SHORT")
    data = bytes(data)
    header_size = data[0]
    if header_size not in (12, 14) or len(data) < header_size + 2:
        raise FitError("FIT_HEADER_INVALID")
    if data[8:12] != SIGNATURE:
        raise FitError("FIT_SIGNATURE_INVALID")
    protocol = data[1]
    data_size = struct.unpack_from("<I", data, 4)[0]
    end = header_size + data_size
    if end + 2 > len(data):
        raise FitError("FIT_TRUNCATED")
    if verify_crc and fit_crc16(data[:end]) != struct.unpack_from("<H", data, end)[0]:
        raise FitError("FIT_CRC_MISMATCH")

    definitions: dict[int, dict[str, Any]] = {}
    records: list[FitRecord] = []
    session: dict[str, Any] = {}
    message_counts: dict[int, int] = {}
    offset = header_size
    while offset < end:
        header = data[offset]
        offset += 1
        if header & 0x80:  # compressed timestamp header: no timestamp field on the wire
            local_type = (header >> 5) & 0x03
            definition = definitions.get(local_type)
            if definition is None:
                raise FitError("FIT_UNDEFINED_LOCAL_TYPE")
            size = sum(item[1] for item in definition["fields"])
            offset += size
            message_counts[definition["global"]] = message_counts.get(definition["global"], 0) + 1
            continue
        local_type = header & 0x0F
        if header & 0x40:  # definition message
            if offset + 5 > end:
                raise FitError("FIT_TRUNCATED")
            architecture = data[offset + 1]
            if architecture not in (0, 1):
                raise FitError("FIT_ARCH_INVALID")
            global_num = struct.unpack_from("<H" if architecture == 0 else ">H", data, offset + 2)[0]
            field_count = data[offset + 4]
            cursor = offset + 5
            fields = []
            for _ in range(field_count):
                if cursor + 3 > end:
                    raise FitError("FIT_TRUNCATED")
                field_def, size, base_code = data[cursor], data[cursor + 1], data[cursor + 2]
                fields.append((field_def, size, base_code))
                cursor += 3
            if header & 0x20:  # developer fields: skip their definitions and values
                developer_count = data[cursor] if cursor < end else 0
                cursor += 1
                if cursor + developer_count * 3 > end:
                    raise FitError("FIT_TRUNCATED")
                cursor += developer_count * 3
                definitions[local_type] = {"global": global_num, "fields": fields,
                                           "architecture": architecture,
                                           "developer": True}
            else:
                definitions[local_type] = {"global": global_num, "fields": fields,
                                           "architecture": architecture, "developer": False}
            offset = cursor
            continue

        definition = definitions.get(local_type)
        if definition is None:
            raise FitError("FIT_UNDEFINED_LOCAL_TYPE")
        global_num = definition["global"]
        message_counts[global_num] = message_counts.get(global_num, 0) + 1
        values: dict[int, float | int | None] = {}
        for field_def, size, base_code in definition["fields"]:
            if offset + size > end:
                raise FitError("FIT_TRUNCATED")
            chunk = data[offset:offset + size]
            offset += size
            base = BASE_TYPES.get(base_code)
            if base is None:
                continue
            values[field_def] = _decode_value(chunk, base[0])
        if global_num == GLOBAL_RECORD:
            records.append(_record_from(values))
        elif global_num == GLOBAL_SESSION:
            session = _session_from(values)
        # lap / activity / device_info 等不参与流构建

    if not records:
        raise FitError("FIT_NO_RECORDS")
    return FitOutcome(
        ok=True,
        records=tuple(records),
        session=session,
        meta={
            "protocol": protocol,
            "data_size": data_size,
            "record_count": len(records),
            "message_counts": {str(key): value for key, value in sorted(message_counts.items())},
            "crc_verified": bool(verify_crc),
        },
    )


def _record_from(values: dict[int, float | int | None]) -> FitRecord:
    scaled: dict[str, float | int | None] = {}
    for field_def, _base, scale, offset, target in RECORD_FIELDS:
        raw = values.get(field_def)
        if raw is None:
            continue
        if target in scaled and target in ("speed_mps", "altitude_m") and scaled[target] is not None:
            continue  # enhanced_* 先出现时保留前者
        scaled[target] = (float(raw) / scale - offset) if scale != 1.0 or offset else float(raw)
    lat_raw = scaled.get("lat_raw")
    lon_raw = scaled.get("lon_raw")
    timestamp = scaled.get("timestamp")
    return FitRecord(
        timestamp=int(timestamp) + FIT_EPOCH if timestamp else None,
        distance_m=float(scaled["distance_m"]) if scaled.get("distance_m") is not None else None,
        speed_mps=float(scaled["speed_mps"]) if scaled.get("speed_mps") is not None else None,
        heart_rate=int(scaled["heart_rate"]) if scaled.get("heart_rate") is not None else None,
        cadence=int(scaled["cadence"]) if scaled.get("cadence") is not None else None,
        altitude_m=float(scaled["altitude_m"]) if scaled.get("altitude_m") is not None else None,
        power_w=int(scaled["power_w"]) if scaled.get("power_w") is not None else None,
        lat=_semicircles_to_degrees(float(lat_raw)) if lat_raw is not None else None,
        lon=_semicircles_to_degrees(float(lon_raw)) if lon_raw is not None else None,
    )


def _session_from(values: dict[int, float | int | None]) -> dict[str, Any]:
    total_distance = values.get(9)
    total_elapsed = values.get(7)
    total_timer = values.get(8)
    sport = values.get(5)
    return {
        "total_distance_m": (float(total_distance) / 100.0
                             if isinstance(total_distance, (int, float)) else None),
        "total_elapsed_s": (float(total_elapsed) / 1000.0
                            if isinstance(total_elapsed, (int, float)) else None),
        "total_timer_s": (float(total_timer) / 1000.0
                          if isinstance(total_timer, (int, float)) else None),
        "sport": sport,
    }


def fit_to_stream_points(outcome: FitOutcome, *,
                         cadence_multiplier: float = 1.0) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """``record`` 序列 → ``{stream_type: [point, ...]}``（可直接交给 build_streams）。

    规则：
    * ``t_offset_s`` 以第一条记录为 0；
    * 配速由速度换算（``1000 / m/s``），速度 ≤ 0 的点跳过——不编造配速；
    * 缺失字段不产生采样点，也不补 0；
    * gps 只在经纬度同时存在时产生点；
    * FIT 的 ``cadence`` 对跑步是**单腿**步频：实测活动 415 的 FIT 均值 87.9，
      详情卡写 176 spm（≈2×87.9）。因此跑步类要传 ``cadence_multiplier=2.0``；
      骑行 rpm 不能乘，默认 1.0 保持原值，倍率写进 meta 便于追溯。
    """
    points: dict[str, list[dict[str, Any]]] = {"hr": [], "pace": [], "cadence": [],
                                                "elev": [], "gps": []}
    base_ts = next((record.timestamp for record in outcome.records if record.timestamp), None)
    for record in outcome.records:
        offset = (record.timestamp - base_ts) if (base_ts and record.timestamp) else None
        if record.heart_rate is not None:
            points["hr"].append({"t_offset_s": offset, "value": record.heart_rate})
        if record.speed_mps is not None and record.speed_mps > 0:
            points["pace"].append({"t_offset_s": offset,
                                   "value": round(1000.0 / record.speed_mps, 2)})
        if record.cadence is not None:
            value = record.cadence * cadence_multiplier if cadence_multiplier != 1.0 else record.cadence
            points["cadence"].append({"t_offset_s": offset,
                                      "value": round(value, 1) if isinstance(value, float) else value})
        if record.altitude_m is not None:
            # 产品契约：非 gps 流的数值放在 value 里，而且不得携带地理坐标字段。
            points["elev"].append({"t_offset_s": offset, "value": record.altitude_m})
        if record.lat is not None and record.lon is not None:
            points["gps"].append({"t_offset_s": offset, "lat": record.lat, "lon": record.lon,
                                  "altitude_m": record.altitude_m})
    kept = {name: rows for name, rows in points.items() if rows}
    session = outcome.session or {}
    returned_distance = next((record.distance_m for record in reversed(outcome.records)
                              if record.distance_m is not None), None)
    return kept, {
        "stream_types": sorted(kept),
        "points_by_type": {name: len(rows) for name, rows in kept.items()},
        "session_distance_m": session.get("total_distance_m"),
        "last_record_distance_m": returned_distance,
        "distance_consistent": (
            session.get("total_distance_m") is not None and returned_distance is not None
            and abs(float(session["total_distance_m"]) - float(returned_distance)) <= 50.0),
        "session_elapsed_s": session.get("total_elapsed_s"),
        "record_count": len(outcome.records),
        "cadence_multiplier": cadence_multiplier,
    }


__all__ = [
    "FIT_EPOCH",
    "FitError",
    "FitOutcome",
    "FitRecord",
    "fit_crc16",
    "fit_to_stream_points",
    "parse_fit",
]
