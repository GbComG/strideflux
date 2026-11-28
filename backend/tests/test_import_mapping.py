"""P2-T1 映射层单测（U-20～U-27）：别名匹配、用户覆盖、冲突裁决、必需列、参数校验。"""

from __future__ import annotations

import json

import pytest

from app.core.errors import ErrorCode, ValidationAppError
from app.services.import_mapping import (
    MappingSpec,
    parse_mapping_param,
    resolve_mapping,
    suggest_mapping,
)
from app.services.normalization import NormalizationService, RawRecord, get_normalization_service

ALIASES = get_normalization_service().field_aliases("manual")
REQUIRED_HEADERS = ["日期", "距离", "时长"]


def test_u20_chinese_aliases_auto_mapping():
    headers = ["日期", "类型", "距离", "时长", "平均心率", "平均配速"]
    mapping, issues = suggest_mapping(headers, ALIASES)
    assert mapping["started_at"] == "日期"
    assert mapping["activity_type"] == "类型"
    assert mapping["distance_m"] == "距离"
    assert mapping["duration_s"] == "时长"
    assert mapping["avg_hr"] == "平均心率"
    assert mapping["avg_pace_s_per_km"] == "平均配速"
    assert issues == []


def test_u21_english_aliases_auto_mapping():
    mapping, _ = suggest_mapping(["date", "distance", "duration", "type"], ALIASES)
    assert mapping == {
        "started_at": "date",
        "activity_type": "type",
        "duration_s": "duration",
        "distance_m": "distance",
    }


def test_u22_header_normalization_ignores_case_and_spacing():
    mapping, _ = suggest_mapping(["  Date ", "DISTANCE", "Du-Ration"], ALIASES)
    assert mapping["started_at"] == "  Date "
    assert mapping["distance_m"] == "DISTANCE"
    assert mapping["duration_s"] == "Du-Ration"


def test_u23_user_fields_override_auto_mapping():
    headers = ["开始时间", "日期", "距离", "时长"]
    spec = parse_mapping_param(json.dumps({"fields": {"started_at": "开始时间"}}, ensure_ascii=False))
    resolved = resolve_mapping(headers, spec, ALIASES)
    assert resolved.mapping["started_at"] == "开始时间"
    assert resolved.unmapped_columns == ["日期"]


def test_u24_multiple_columns_match_one_field_by_priority():
    headers = ["date", "日期", "distance", "duration"]
    mapping, issues = suggest_mapping(headers, ALIASES)
    assert mapping["started_at"] == "date"  # 别名表里 date 先于 日期
    assert any(issue.field == "started_at" and issue.level == "info" for issue in issues)


def test_u24b_same_column_claimed_by_two_fields_keeps_priority():
    headers = ["日期", "距离", "时长", "备注"]
    spec = parse_mapping_param(
        json.dumps({"fields": {"title": "备注", "note": "备注"}}, ensure_ascii=False)
    )
    resolved = resolve_mapping(headers, spec, ALIASES)
    assert resolved.mapping["title"] == "备注"
    assert "note" not in resolved.mapping
    assert any(issue.level == "warning" and "备注" in issue.message for issue in resolved.issues)


def test_u25_missing_required_columns():
    headers = ["日期", "距离"]
    with pytest.raises(ValidationAppError) as exc_info:
        resolve_mapping(headers, MappingSpec(), ALIASES)
    assert exc_info.value.code == ErrorCode.IMPORT_REQUIRED_COLUMNS_MISSING
    assert "duration_s" in exc_info.value.detail["missing"]
    assert exc_info.value.detail["headers"] == headers


def test_u26_invalid_mapping_param():
    # 非 JSON
    with pytest.raises(ValidationAppError) as exc_info:
        parse_mapping_param("{bad json")
    assert exc_info.value.code == ErrorCode.IMPORT_MAPPING_INVALID

    # 未知 canonical
    with pytest.raises(ValidationAppError) as exc_info:
        parse_mapping_param(json.dumps({"fields": {"elevation_gain_m": "爬升"}}))
    assert exc_info.value.code == ErrorCode.IMPORT_MAPPING_INVALID

    # 未知单位
    with pytest.raises(ValidationAppError) as exc_info:
        parse_mapping_param(json.dumps({"units": {"distance": "furlong"}}))
    assert exc_info.value.code == ErrorCode.IMPORT_MAPPING_INVALID

    # 未知键（防拼写错误被静默忽略）
    with pytest.raises(ValidationAppError) as exc_info:
        parse_mapping_param(json.dumps({"unit": {"distance": "km"}}))
    assert exc_info.value.code == ErrorCode.IMPORT_MAPPING_INVALID

    # 时区越界
    with pytest.raises(ValidationAppError) as exc_info:
        parse_mapping_param(json.dumps({"tz_offset_min": 1000}))
    assert exc_info.value.code == ErrorCode.IMPORT_MAPPING_INVALID


def test_u26b_nonexistent_column_rejected():
    headers = REQUIRED_HEADERS
    spec = parse_mapping_param(json.dumps({"fields": {"distance_m": "不存在的列"}}, ensure_ascii=False))
    with pytest.raises(ValidationAppError) as exc_info:
        resolve_mapping(headers, spec, ALIASES)
    assert exc_info.value.code == ErrorCode.IMPORT_MAPPING_INVALID


def test_unset_field_removes_auto_mapping():
    headers = ["日期", "距离", "时长", "备注"]
    spec = parse_mapping_param(json.dumps({"fields": {"note": ""}}, ensure_ascii=False))
    resolved = resolve_mapping(headers, spec, ALIASES)
    assert "note" not in resolved.mapping
    assert "备注" in resolved.unmapped_columns


def test_unset_required_field_rejected():
    spec = parse_mapping_param(json.dumps({"fields": {"distance_m": ""}}, ensure_ascii=False))
    with pytest.raises(ValidationAppError) as exc_info:
        resolve_mapping(REQUIRED_HEADERS, spec, ALIASES)
    assert exc_info.value.code == ErrorCode.IMPORT_REQUIRED_COLUMNS_MISSING


def test_u27_mile_unit_conversion():
    service = NormalizationService()
    record = service.normalize(
        RawRecord(source_type="manual", source_record_id="1", payload={"date": "2026-11-01 07:30:00", "duration": "30:00", "distance": "3.1"}),
        unit_hints={"distance_m": "mi"},
        allow_unit_defaults=False,
    )
    assert record.distance_m == pytest.approx(4988.97, abs=0.01)


def test_distance_unit_required_in_strict_mode():
    service = NormalizationService()
    with pytest.raises(Exception) as exc_info:
        service.normalize(
            RawRecord(source_type="manual", source_record_id="1", payload={"date": "2026-11-01 07:30:00", "duration": "30:00", "distance": "5.0"}),
            allow_unit_defaults=False,
            strict_units=True,
        )
    assert "单位未确认" in str(exc_info.value)


def test_distance_unit_from_cell_suffix_allowed_in_strict_mode():
    service = NormalizationService()
    record = service.normalize(
        RawRecord(source_type="manual", source_record_id="1", payload={"date": "2026-11-01 07:30:00", "duration": "30:00", "distance": "5.0 km"}),
        allow_unit_defaults=False,
        strict_units=True,
    )
    assert record.distance_m == 5000.0


def test_u28_header_unit_suffix_maps_and_infers_distance_unit():
    """手表导出的「距离(km)」应能自动映射，并把单位带进换算提示。"""
    headers = ["开始时间", "距离(km)", "时长", "平均心率", "运动类型"]
    mapping, issues = suggest_mapping(headers, ALIASES)
    assert mapping["distance_m"] == "距离(km)"
    assert mapping["started_at"] == "开始时间"
    assert mapping["duration_s"] == "时长"

    resolved = resolve_mapping(headers, MappingSpec(), ALIASES)
    assert resolved.units["distance"] == "km"
    assert resolved.mapping["distance_m"] == "距离(km)"
    assert any("单位" in issue.message for issue in resolved.issues)


def test_u29_header_meter_suffix_and_english_unit():
    for header, expected in (("距离(m)", "m"), ("Distance (mi)", "mi")):
        resolved = resolve_mapping(["date", header, "duration"], MappingSpec(), ALIASES)
        assert resolved.mapping["distance_m"] == header
        assert resolved.units["distance"] == expected


def test_u30_explicit_unit_wins_over_header_suffix():
    headers = ["日期", "距离(km)", "时长"]
    spec = MappingSpec(units={"distance": "m"})
    resolved = resolve_mapping(headers, spec, ALIASES)
    assert resolved.units["distance"] == "m"


def test_u31_header_without_unit_suffix_keeps_units_unset():
    resolved = resolve_mapping(["日期", "距离", "时长"], MappingSpec(), ALIASES)
    assert "distance" not in resolved.units
