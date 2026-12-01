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
#: 实测空窗口响应（2026-11-30 真机）：``No sport records found from A to B.``
#: 这是**合法空结果**，不是格式错误。之前它落到 ``HEADER_INVALID``，把"这段
#: 时间没有记录"误报成"厂商返回内容不合格"，同步整条失败并连带跳过训练指标。
EMPTY_RESULT_RE = re.compile(
    r"^No sport records found from (?P<start>[0-9]{4}-[0-9]{2}-[0-9]{2}) to "
    r"(?P<end>[0-9]{4}-[0-9]{2}-[0-9]{2})\.$"
)
SEPARATOR = "========================"
RECORD_RE = re.compile(r"^(?P<index>[0-9]+)\. (?P<sport>.+) — (?P<day>[0-9]{4}-[0-9]{2}-[0-9]{2})$")
FIELD_RE = re.compile(r"^   (?P<key>[A-Za-z][A-Za-z ]*): (?P<value>.+)$")
DURATION_RE = re.compile(r"^(?P<minutes>[0-9]+):(?P<seconds>[0-9]{2})$")
DURATION_HMS_RE = re.compile(
    r"^(?P<hours>[0-9]+):(?P<minutes>[0-9]{2}):(?P<seconds>[0-9]{2})$"
)
DISTANCE_RE = re.compile(r"^(?P<km>[0-9]+(?:\.[0-9]{1,3})?) km$")
#: 不足 1 公里时厂商改用米（实测 ``400 m``）。单独一种单位，不猜换算。
DISTANCE_METRES_RE = re.compile(r"^(?P<m>[0-9]{1,6}) m$")
#: 分钟允许三位：实测有 ``444:01 /km``（3:32:58 跑 480 m 的算术结果），
#: 这种值由范围检查判为 ``PACE_OUT_OF_RANGE``，不能因为位数被当成格式错误。
PACE_RE = re.compile(r"^(?P<minutes>[0-9]{1,3}):(?P<seconds>[0-9]{2}) /km$")
#: 骑行等非跑步活动只给速度不给配速（实测 ``Average Speed: 16.1 km/h``）。
#: 速度不换算成配速：两者语义不同，换算会凭空造出"配速"测量值。
SPEED_RE = re.compile(r"^(?P<kmh>[0-9]+(?:\.[0-9]{1,3})?) km/h$")
HR_RE = re.compile(r"^(?P<bpm>[0-9]{1,3}) bpm$")
CALORIES_RE = re.compile(r"^(?P<kcal>[0-9]+) kcal$")
COORDINATES_RE = re.compile(
    r"^(?P<lat>-?[0-9]+(?:\.[0-9]+)?), (?P<lon>-?[0-9]+(?:\.[0-9]+)?)$"
)
TIMESTAMP_RE = re.compile(r"^(?P<key>startTimestamp|endTimestamp)=(?P<value>[0-9]+)$")

OPTIONAL_FIELDS = frozenset({"Location", "Start Coordinates", "Average Pace", "Average Speed",
                             "Avg HR", "Calories"})
KNOWN_FIELDS = frozenset({
    "Location", "Start Coordinates", "Time Window", "Duration", "Distance",
    "Average Pace", "Average Speed", "Avg HR", "Calories", "LabelId", "SportType", "Sets",
})
#: 力量等无距离活动用 ``Sets``（组数）替代 ``Distance``；实测出现在 ``SportType: 402``。
SETS_RE = re.compile(r"^(?P<sets>[0-9]{1,4})$")
#: ``Key: value`` 段里允许出现的全部键（``Time Window`` 的子键另行校验）。
_SEGMENT_KEYS = frozenset({
    "Duration", "Distance", "Sets", "Average Pace", "Average Speed", "Avg HR", "Calories",
    "LabelId", "SportType",
})
#: 厂商会把过长的字段行硬折行，续行以「空格+竖线」开头（实测 2026-09-19 力量训练）。
WRAP_CONTINUATION_RE = re.compile(r"^ \|")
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
    #: 单条记录自身不完整/不可识别时的逐条拒绝原因（不静默丢弃，也不牵连整份响应）。
    rejected: tuple[dict[str, Any], ...] = ()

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
    if match:
        try:
            km = float(match.group("km"))
        except ValueError:
            return None, None, text, "DISTANCE_INVALID"
        if not 0 < km <= MAX_DISTANCE_KM:
            return None, None, text, "DISTANCE_INVALID"
        return round(km, 3), round(km * 1000), text, None
    # 不足 1 公里的活动，厂商改用米（实测 ``Distance: 400 m`` / ``999 m``）。
    metres = DISTANCE_METRES_RE.fullmatch(text)
    if metres:
        try:
            m = int(metres.group("m"))
        except ValueError:
            return None, None, text, "DISTANCE_INVALID"
        if not 0 < m <= MAX_DISTANCE_KM * 1000:
            return None, None, text, "DISTANCE_INVALID"
        return round(m / 1000, 3), m, text, None
    return None, None, text, "DISTANCE_INVALID"


def _parse_pace(text: Any) -> tuple[int | None, str | None, str | None]:
    """返回 ``(秒/公里, 原文, 问题)``；问题可能是 ``PACE_INVALID`` 或 ``PACE_OUT_OF_RANGE``。

    两者必须分开：格式错是"看不懂"，超范围是"看得懂但不可信"。实测有一条
    ``Duration 3:32:58 / Distance 480 m`` 的记录，厂商算出的配速是 ``444:01 /km``，
    它是真实计算结果，只是不适合当作配速使用——这种不应把整份响应判成失败。
    """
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
    if total <= 0:
        return None, text, "PACE_INVALID"
    if total > MAX_PACE_S_PER_KM:
        return None, text, "PACE_OUT_OF_RANGE"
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
        parsed, issue = _pipe_segments(f"{key}: {value}")
        if issue:
            return None, issue
        # 只做"未知字段"这一条硬门禁；每个字段的取值格式在下面逐项严格校验。
        # 不再按"一行只允许一个字段组"限制：厂商会把过长的行硬折行，
        # 折行后同一行会跨两个字段组（实测 Avg HR/Calories 被折到下一行），
        # 按组限制会把合法响应判成 UNKNOWN_FORMAT。
        unknown = set(parsed) - _SEGMENT_KEYS
        if unknown:
            return None, "UNKNOWN_FIELD"
        issue = add_segments(parsed)
        if issue:
            return None, issue

    required = {"startTimestamp", "endTimestamp", "Duration", "LabelId", "SportType"}
    if required - segments.keys():
        return None, "RECORD_INCOMPLETE"
    # 距离/组数都缺失是**真实存在**的形态（实测 ``Indoor Cycling`` 6:50、无位移）。
    # 解析层只如实记录"没有距离"，是否入库由规范化按条判断并给出明确拒绝原因——
    # 不能让一条无位移记录把整月响应判死。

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
        "sets": None,
        "avg_pace_text": None,
        "avg_pace_s_per_km": None,
        "avg_speed_text": None,
        "avg_speed_kmh": None,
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
    record["duration_s"], record["duration_text"] = duration_s, duration_text
    if "Distance" in segments:
        distance_km, distance_m, distance_text, distance_issue = _parse_distance(segments["Distance"])
        if distance_issue:
            return None, "DISTANCE_INVALID"
        record["distance_km"], record["distance_m"], record["distance_text"] = (
            distance_km, distance_m, distance_text)
    elif "Sets" in segments:
        # 无距离但有组数（力量等）：距离保持 None，绝不写 0 冒充测量值。
        sets, issue = _parse_int_field(segments["Sets"], SETS_RE, "sets", 1, 9999, "SETS_INVALID")
        if issue:
            return None, "SETS_INVALID"
        record["sets"] = sets

    if "Average Pace" in segments:
        pace, pace_text, issue = _parse_pace(segments["Average Pace"])
        if issue == "PACE_OUT_OF_RANGE":
            # 保留原文、不当作有效配速，并留下告警；不让一条异常记录拖垮整份响应。
            record["avg_pace_text"] = pace_text
            record["warnings"] = ["AVG_PACE_OUT_OF_RANGE"]
        elif issue:
            return None, "PACE_INVALID"
        else:
            record["avg_pace_s_per_km"], record["avg_pace_text"] = pace, pace_text
    if "Average Speed" in segments:
        # 骑行/水上等活动只报平均速度。保留原始 km/h，**不**反推配速。
        match = SPEED_RE.fullmatch(segments["Average Speed"])
        if not match:
            return None, "SPEED_INVALID"
        speed = float(match.group("kmh"))
        if not 0 <= speed <= 300:
            return None, "SPEED_INVALID"
        record["avg_speed_text"] = segments["Average Speed"]
        record["avg_speed_kmh"] = speed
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
    empty = EMPTY_RESULT_RE.fullmatch(decoded.strip())
    if empty:
        # 合法空窗口：仍然是"请求成功、只是没有记录"，必须和格式错误分开。
        try:
            empty_start = date.fromisoformat(empty.group("start"))
            empty_end = date.fromisoformat(empty.group("end"))
        except ValueError:
            return _failure("HEADER_RANGE_INVALID", source_text=source_text, decoded_text=decoded)
        if empty_start > empty_end:
            return _failure("HEADER_RANGE_INVALID", source_text=source_text, decoded_text=decoded)
        return RecordsTextOutcome(
            ok=True,
            records=(),
            header={
                "window_start": empty_start.isoformat(),
                "window_end": empty_end.isoformat(),
                "declared_count": 0,
                "empty": True,
            },
            source_text=source_text,
            decoded_text=decoded,
            source_text_sha256=_sha256(source_text),
            decoded_text_sha256=_sha256(decoded),
        )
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
    # 厂商会把过长的字段行硬折行，续行以「空格+竖线」开头；先把续行拼回上一行，
    # 否则续行既不是记录头也不是字段行，整份响应会被判成 UNKNOWN_FORMAT。
    merged: list[str] = []
    for line in lines[2:]:
        if merged and WRAP_CONTINUATION_RE.match(line):
            merged[-1] = merged[-1] + line
            continue
        merged.append(line)
    lines = [lines[0], lines[1], *merged]
    if index < len(lines) and not lines[index].strip():
        index += 1
    records: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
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
        while index < len(lines):
            line = lines[index]
            if not line.strip():
                # 实测有记录块**内部夹一个空行**（2026-08 Pool Swim，LabelId 被空行隔开）。
                # 空行后面若仍是字段行，说明同一条记录还没结束；否则是记录分隔。
                look = index + 1
                while look < len(lines) and not lines[look].strip():
                    look += 1
                if look < len(lines) and FIELD_RE.fullmatch(lines[look]):
                    index = look
                    continue
                break
            field_match = FIELD_RE.fullmatch(line)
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
            # 单条记录本身不可识别（实测：1 秒的泳池记录，厂商连 LabelId/SportType 都没给）。
            # 只拒这一条并保留明确原因；整份响应的结构性问题（表头/顺序/计数）仍然整份失败。
            rejected.append({"index": position, "day": day.isoformat(),
                             "reason": issue or "RECORD_INCOMPLETE"})
            expected_record_index += 1
            continue
        record.update({
            "index": position,
            "sport_name": sport_name,
            "date": day.isoformat(),
        })
        records.append(record)
        expected_record_index += 1

    # 计数校验要连逐条拒绝一起算：声明的条数必须全部有交代，不能凭空消失。
    if len(records) + len(rejected) != expected_count:
        return _failure("COUNT_MISMATCH", source_text=source_text, decoded_text=decoded)
    keys = [record["source_record_id"] for record in records]
    if len(set(keys)) != len(keys):
        return _failure("DUPLICATE_RECORD", source_text=source_text, decoded_text=decoded)
    return RecordsTextOutcome(
        ok=True,
        records=tuple(records),
        rejected=tuple(rejected),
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
