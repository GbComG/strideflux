"""P2-T2 规则引擎：逐行 / 批次质量判定（纯函数，无副作用、不查库、不写库）。

数据流见设计文档 §3.1；阈值与规则登记见 `rules.py`；问题结构见 `models.py`。
引擎承诺：
- 不修改传入的原始行 `raw`；标准化结果只出现在 `normalized` 视图；
- 同输入同输出（时钟经 `now` 注入）；issues 按 `(row, rule_id, field)` 排序；
- 复用 `NormalizationService` 的换算函数与 `app/core/hr.py` 的心率判定，不复制阈值。
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from typing import Any, Callable

from app.core.hr import parse_hr_bpm
from app.services.normalization import (
    NormalizationError,
    explicit_tz_offset_minutes,
    has_distance_unit,
    is_placeholder_value,
    map_activity_type,
    meters_from_distance,
    parse_datetime,
    pace_to_seconds_per_km,
    row_tz_offset_minutes,
    seconds_from_any,
)
from app.services.validation.models import (
    BatchValidationResult,
    RowValidationResult,
    ValidatableRow,
    ValidationIssue,
)
from app.services.validation.rules import (
    FUTURE_TOLERANCE_DAYS,
    MIN_DISTANCE_M,
    MIN_DURATION_S,
    PACE_MISMATCH_REL,
    REQUIRED_CANONICAL,
    TIME_MIN_YEAR,
    TRACK_JUMP_M,
    TRACK_SOURCE_TYPES,
    get_rule,
)

_EARTH_RADIUS_M = 6371000.0


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _issue_sort_key(issue: ValidationIssue) -> tuple[int, str, str]:
    return (issue.row, issue.rule_id, issue.field)


def _row_key(raw: dict[str, Any]) -> str:
    """文件内重复行判定键：原始值规范化序列化（按键排序；非 JSON 类型转字符串）。"""
    return json.dumps(raw, sort_keys=True, ensure_ascii=False, default=str)


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.asin(math.sqrt(a))


def _is_zero_coords(lat: Any, lon: Any) -> bool:
    try:
        return float(lat) == 0.0 and float(lon) == 0.0
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# 轨迹清洗（V-TRACK-001）
# ---------------------------------------------------------------------------


def _evaluate_tracks(row: ValidatableRow, add: Callable[..., None]) -> int:
    """计数剔除异常轨迹点；无轨迹 / 非适用来源时返回 0 且不发问题。"""
    if not row.tracks or row.source_type not in TRACK_SOURCE_TYPES:
        return 0

    gps = row.tracks.get("gps") or []
    removed = 0
    notes: list[str] = []
    prev: tuple[float, float, Any] | None = None

    for index, point in enumerate(gps):
        if not isinstance(point, dict):
            removed += 1
            notes.append(f"#{index}: 非对象记录")
            continue

        lat, lon = point.get("lat"), point.get("lon")
        t_offset = point.get("t_offset_s", point.get("time"))

        if _is_zero_coords(lat, lon):
            removed += 1
            notes.append(f"#{index}: 坐标 (0,0)")
            continue
        if lat is None or lon is None:
            continue  # 坐标缺失：不计入异常剔除（DD-4 预留单独计数）

        try:
            lat_f, lon_f = float(lat), float(lon)
        except (TypeError, ValueError):
            removed += 1
            notes.append(f"#{index}: 坐标非数值")
            continue

        if prev is not None and t_offset is not None and prev[2] is not None and t_offset < prev[2]:
            removed += 1
            notes.append(f"#{index}: 时间倒退")
            continue

        if prev is not None:
            jump = _haversine_m(prev[0], prev[1], lat_f, lon_f)
            if jump > TRACK_JUMP_M:
                removed += 1
                notes.append(f"#{index}: 单点跳跃 {jump:.0f} m")
                continue

        prev = (lat_f, lon_f, t_offset)

    if removed:
        preview = "；".join(notes[:5])
        if len(notes) > 5:
            preview += f"；其余 {len(notes) - 5} 个从略"
        add(
            "V-TRACK-001",
            "tracks",
            f"轨迹剔除 {removed} 个异常点：{preview}",
        )
    return removed


# ---------------------------------------------------------------------------
# 单行校验
# ---------------------------------------------------------------------------


def validate_row(row: ValidatableRow, *, now: datetime | None = None) -> RowValidationResult:
    """校验一条记录；返回问题列表、标准化视图与阻断标记。不修改 `row.raw`。"""
    issues: list[ValidationIssue] = []
    blocking = False

    normalized: dict[str, Any] = {
        "started_at": None,
        "tz_offset_min": row.tz_offset_min,
        "duration_s": None,
        "distance_m": None,
        "activity_type": "other",
        "avg_pace_s_per_km": None,
        "avg_hr": None,
        "max_hr": None,
        "raw_extras": {},
    }

    def add(
        spec_id: str,
        field: str,
        message: str,
        *,
        raw_value: Any = None,
        code: str | None = None,
        level: str | None = None,
    ) -> None:
        nonlocal blocking
        spec = get_rule(spec_id)
        issue = ValidationIssue(
            rule_id=spec.rule_id,
            code=code or spec.code,
            level=level or spec.level,
            field=field,
            row=row.row_number,
            message=message,
            source_type=row.source_type,
            auto_normalizable=spec.auto_normalizable,
            blocking=spec.blocking,
            raw_value=raw_value,
        )
        issues.append(issue)
        if issue.level == "error":
            blocking = True

    # V-STRUCT-002：记录结构兜底（解析层已拦截非对象，这里防御）
    if not isinstance(row.raw, dict):
        add(
            "V-STRUCT-002",
            "row",
            f"记录结构未知：{type(row.raw).__name__}，不是对象",
            raw_value=row.raw,
        )
        return RowValidationResult(
            issues=sorted(issues, key=_issue_sort_key),
            normalized=normalized,
            raw=row.raw,
            blocking=True,
            skipped_duplicate=False,
        )

    # -- V-REQ-001：必填缺失 -------------------------------------------------
    required_raw: dict[str, Any] = {}
    for canonical in REQUIRED_CANONICAL:
        column = row.mapping.get(canonical)
        if column is None:
            add("V-REQ-001", canonical, f"缺少必需字段映射：{canonical}")
            continue
        value = row.raw.get(column)
        required_raw[canonical] = value
        if _is_empty(value):
            add("V-REQ-001", canonical, f"必需字段「{canonical}」为空", raw_value=value)

    # -- 时间 ---------------------------------------------------------------
    started_at_raw = required_raw.get("started_at")
    started_at: datetime | None = None
    if not _is_empty(started_at_raw):
        try:
            # 有效偏移必须与 NormalizationService.normalize 的优先级一致：
            # 记录内显式偏移 > 行内时区偏移列 > 调用方解析结果（row.tz_offset_min）。
            explicit_offset = explicit_tz_offset_minutes(started_at_raw)
            if explicit_offset is not None:
                effective_offset = explicit_offset
            else:
                row_offset = row_tz_offset_minutes(row.source_type, row.raw)
                effective_offset = row_offset if row_offset is not None else row.tz_offset_min
            started_at = parse_datetime(started_at_raw, effective_offset)
            normalized["started_at"] = started_at.isoformat()
            if explicit_offset is not None:
                add(
                    "V-CONV-001",
                    "started_at",
                    f"时间按记录内显式时区偏移 {effective_offset} 分钟解释为 UTC",
                    code="tz_offset_applied",
                )
            elif effective_offset != 0:
                add(
                    "V-CONV-001",
                    "started_at",
                    f"时间按时区偏移 {effective_offset} 分钟解释为 UTC",
                    code="tz_offset_applied",
                )
            now_dt = now or datetime.now(UTC)
            lower = datetime(TIME_MIN_YEAR, 1, 1, tzinfo=UTC)
            upper = now_dt + timedelta(days=FUTURE_TOLERANCE_DAYS)
            if started_at < lower or started_at > upper:
                add(
                    "V-TIME-002",
                    "started_at",
                    f"开始时间 {started_at_raw!r} 越界（允许 {TIME_MIN_YEAR} 年至今后 {FUTURE_TOLERANCE_DAYS} 天）",
                    raw_value=started_at_raw,
                )
        except NormalizationError as exc:
            add("V-TIME-001", "started_at", str(exc), raw_value=started_at_raw)

    # -- 时长 ---------------------------------------------------------------
    duration_raw = required_raw.get("duration_s")
    duration_s: int | None = None
    if not _is_empty(duration_raw):
        try:
            duration_s = seconds_from_any(duration_raw)
            normalized["duration_s"] = duration_s
        except NormalizationError as exc:
            add("V-PARSE-001", "duration_s", str(exc), raw_value=duration_raw)

    if duration_s is not None and duration_s <= 0:
        add(
            "V-DUR-001",
            "duration_s",
            "duration_s <= 0，需人工确认是否有效记录",
            raw_value=duration_raw,
        )

    # -- 距离（严格单位语义，不猜测）----------------------------------------
    distance_raw = required_raw.get("distance_m")
    distance_m: float | None = None
    if not _is_empty(distance_raw):
        hint = row.unit_hints.get("distance_m")
        if not hint and not has_distance_unit(distance_raw):
            add(
                "V-UNIT-001",
                "distance_m",
                "距离单位未确认（米 / 公里 / 英里）；未确认前不换算距离",
                raw_value=distance_raw,
            )
        else:
            try:
                distance_m = meters_from_distance(distance_raw, hint)
                normalized["distance_m"] = distance_m
                add(
                    "V-CONV-001",
                    "distance_m",
                    f"距离已自动换算为 {distance_m:.0f} 米",
                    raw_value=distance_raw,
                    code="distance_converted",
                )
            except NormalizationError as exc:
                add("V-PARSE-001", "distance_m", str(exc), raw_value=distance_raw)

    if distance_m is not None:
        if distance_m <= 0:
            add(
                "V-DIST-001",
                "distance_m",
                f"distance_m = {distance_m}，非正距离需人工确认是否有效记录",
                raw_value=distance_raw,
            )
        if distance_m < MIN_DISTANCE_M and duration_s is not None and duration_s < MIN_DURATION_S:
            add(
                "V-DIST-002",
                "distance_m",
                f"记录仅 {distance_m} m / {duration_s} s，疑似无效短记录（<{MIN_DISTANCE_M} m 且 <{MIN_DURATION_S} s）",
                raw_value=distance_raw,
            )

    # -- 类型归一 -----------------------------------------------------------
    type_column = row.mapping.get("activity_type")
    type_raw = row.raw.get(type_column) if type_column else None
    activity_type = map_activity_type(type_raw)
    normalized["activity_type"] = activity_type
    if not _is_empty(type_raw) and activity_type == "other":
        add(
            "V-TYPE-001",
            "activity_type",
            f"类型「{type_raw}」未在现有枚举中，按 other 保留原始值",
            raw_value=type_raw,
        )

    # -- 配速一致性 ---------------------------------------------------------
    pace_column = row.mapping.get("avg_pace_s_per_km")
    pace_raw = row.raw.get(pace_column) if pace_column else None
    declared_pace: float | None = None
    if not _is_empty(pace_raw) and not is_placeholder_value(pace_raw):
        try:
            declared_pace = pace_to_seconds_per_km(pace_raw)
            normalized["avg_pace_s_per_km"] = declared_pace
        except NormalizationError as exc:
            add("V-PARSE-001", "avg_pace_s_per_km", str(exc), raw_value=pace_raw)

    derived_pace: float | None = None
    if duration_s is not None and distance_m is not None and distance_m > 0:
        derived_pace = round(duration_s / (distance_m / 1000.0), 2)
        if declared_pace is None:
            normalized["avg_pace_s_per_km"] = derived_pace

    if declared_pace is not None and derived_pace is not None and declared_pace > 0:
        rel = abs(declared_pace - derived_pace) / declared_pace
        if rel > PACE_MISMATCH_REL:
            add(
                "V-PACE-001",
                "avg_pace_s_per_km",
                f"声明配速 {declared_pace} s/km 与距离/时长推导 {derived_pace} s/km 偏差 {rel:.1%}，超过 20%",
                raw_value=pace_raw,
            )

    # -- 心率（复用 core/hr.py：30–240 含边界，越界保留原值）-----------------
    avg_hr_col = row.mapping.get("avg_hr")
    avg_hr_raw = row.raw.get(avg_hr_col) if avg_hr_col else None
    avg_hr, avg_hr_warn = parse_hr_bpm(avg_hr_raw, "avg_hr")
    max_hr_col = row.mapping.get("max_hr")
    max_hr_raw = row.raw.get(max_hr_col) if max_hr_col else None
    max_hr, max_hr_warn = parse_hr_bpm(max_hr_raw, "max_hr")
    normalized["avg_hr"] = avg_hr
    normalized["max_hr"] = max_hr

    for field_name, value, warn, raw_value in (
        ("avg_hr", avg_hr, avg_hr_warn, avg_hr_raw),
        ("max_hr", max_hr, max_hr_warn, max_hr_raw),
    ):
        if warn:
            code = "hr_out_of_range" if value is not None else "hr_unparseable"
            add("V-HR-001", field_name, warn, raw_value=raw_value, code=code)

    if avg_hr is not None and max_hr is not None and max_hr < avg_hr:
        add(
            "V-HR-002",
            "max_hr",
            "max_hr < avg_hr，疑似字段错位；保留原值，不自动交换",
            raw_value=max_hr_raw,
        )

    # -- 平台独有字段保留 ----------------------------------------------------
    mapped_columns = set(row.mapping.values())
    normalized["raw_extras"] = {k: v for k, v in row.raw.items() if k not in mapped_columns}

    # -- 轨迹异常点 ----------------------------------------------------------
    track_removed = _evaluate_tracks(
        row,
        lambda spec_id, field, message, raw_value=None: add(spec_id, field, message, raw_value=raw_value),
    )

    return RowValidationResult(
        issues=sorted(issues, key=_issue_sort_key),
        normalized=normalized,
        raw=row.raw,
        blocking=blocking,
        skipped_duplicate=False,
        track_points_removed=track_removed,
    )


# ---------------------------------------------------------------------------
# 批次校验
# ---------------------------------------------------------------------------


def validate_batch(
    rows: list[ValidatableRow],
    *,
    headers: list[str] | None = None,
    now: datetime | None = None,
) -> BatchValidationResult:
    """批次校验：逐行判定 + 文件内完全重复行识别 + 未映射列提示 + 汇总计数。"""
    results: list[RowValidationResult] = []
    seen: dict[str, int] = {}

    for row in rows:
        result = validate_row(row, now=now)

        if isinstance(row.raw, dict):
            key = _row_key(row.raw)
            if key in seen:
                result.skipped_duplicate = True
                spec = get_rule("V-DUP-001")
                result.issues.append(
                    ValidationIssue(
                        rule_id=spec.rule_id,
                        code=spec.code,
                        level="info",
                        field="row",
                        row=row.row_number,
                        message=f"与第 {seen[key]} 行原始值完全相同，计入跳过（不删除原始行）",
                        source_type=row.source_type,
                        auto_normalizable=spec.auto_normalizable,
                        blocking=spec.blocking,
                    )
                )
                result.issues.sort(key=_issue_sort_key)
            else:
                seen[key] = row.row_number

        results.append(result)

    file_level_issues: list[ValidationIssue] = []
    mapped_columns = {column for row in rows for column in row.mapping.values()}
    if headers:
        spec = get_rule("V-STRUCT-001")
        for header in headers:
            if header not in mapped_columns:
                file_level_issues.append(
                    ValidationIssue(
                        rule_id=spec.rule_id,
                        code=spec.code,
                        level="info",
                        field=header,
                        row=0,
                        message=f"列「{header}」未映射，将作为平台独有字段保留在 raw_extras",
                        source_type=rows[0].source_type if rows else "manual",
                        auto_normalizable=spec.auto_normalizable,
                        blocking=spec.blocking,
                    )
                )

    counters = {
        "total": len(results),
        "valid": sum(1 for r in results if not r.blocking and not r.skipped_duplicate),
        "error_rows": sum(1 for r in results if r.blocking),
        "warning_rows": sum(
            1 for r in results if not r.blocking and any(i.level == "warning" for i in r.issues)
        ),
        "duplicate_rows": sum(1 for r in results if r.skipped_duplicate),
        "track_points_removed": sum(r.track_points_removed for r in results),
    }

    return BatchValidationResult(
        rows=results,
        file_level_issues=file_level_issues,
        counters=counters,
    )


__all__ = ["validate_batch", "validate_row"]
