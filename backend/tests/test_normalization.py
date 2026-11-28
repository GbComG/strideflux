"""NormalizationService 最小映射与换算单测（Phase 1 DoD）。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.services.normalization import (
    NormalizationError,
    NormalizationService,
    RawRecord,
    get_normalization_service,
    map_activity_type,
    meters_from_distance,
    parse_datetime,
    pace_to_seconds_per_km,
    seconds_from_any,
)

CSV_ROW = {
    "date": "2026-11-01 07:30:00",
    "type": "跑步",
    "distance": "5.0",
    "duration": "30:00",
    "平均配速": "6:00",
    "平均心率": "148",
}


def test_manual_csv_six_core_fields_normalize():
    service = NormalizationService()
    record = service.normalize(
        RawRecord(source_type="manual", source_record_id="row-1", payload=CSV_ROW)
    )

    assert record.activity_type == "running"
    assert record.distance_m == 5000.0
    assert record.duration_s == 1800
    assert record.avg_hr == 148
    assert record.avg_pace_s_per_km == 360.0
    # 无时区信息的本地时间按 tz_offset_min 解释，默认 0 → 原样视为 UTC
    assert record.started_at == datetime(2026, 11, 1, 7, 30, tzinfo=UTC)
    assert record.record_hash


def test_tz_offset_shifts_to_utc():
    service = NormalizationService()
    row = {**CSV_ROW, "tz_offset_min": "480"}
    record = service.normalize(RawRecord(source_type="manual", source_record_id="row-2", payload=row))
    assert record.tz_offset_min == 480
    assert record.started_at == datetime(2026, 10, 31, 23, 30, tzinfo=UTC)


def test_pace_derived_when_missing():
    service = NormalizationService()
    row = {k: v for k, v in CSV_ROW.items() if k != "平均配速"}
    record = service.normalize(RawRecord(source_type="manual", source_record_id="row-3", payload=row))
    assert record.avg_pace_s_per_km == 360.0


def test_unmapped_fields_preserved_as_raw_extras():
    service = NormalizationService()
    row = {**CSV_ROW, "赞助商": "brand-x"}
    record = service.normalize(RawRecord(source_type="manual", source_record_id="row-4", payload=row))
    assert "赞助商" in record.unmapped_fields
    assert record.raw_extras["赞助商"] == "brand-x"


def test_max_hr_below_avg_hr_preserved_with_warning():
    service = NormalizationService()
    row = {**CSV_ROW, "最大心率": "120", "平均心率": "160"}
    record = service.normalize(RawRecord(source_type="manual", source_record_id="row-5", payload=row))
    assert record.avg_hr == 160 and record.max_hr == 120
    assert any("max_hr < avg_hr" in w and "不自动交换" in w for w in record.warnings)


def test_missing_required_field_raises():
    service = NormalizationService()
    row = {k: v for k, v in CSV_ROW.items() if k != "distance"}
    with pytest.raises(NormalizationError) as exc:
        service.normalize(RawRecord(source_type="manual", source_record_id="row-6", payload=row))
    assert exc.value.field_name == "distance_m"


def test_unverified_source_mapping_raises_instead_of_guessing():
    service = NormalizationService()
    with pytest.raises(NormalizationError) as exc:
        service.normalize(
            RawRecord(source_type="garmin_mcp", source_record_id="g-1", payload={"activityId": 123})
        )
    assert "待验证" in str(exc.value) or "未注册" in str(exc.value)


def test_unit_helpers():
    assert seconds_from_any("1:02:03") == 3723
    assert seconds_from_any("05:30") == 330
    assert seconds_from_any("00:08:50.6") == 531
    assert seconds_from_any(125.7) == 126
    assert meters_from_distance("5 km") == 5000.0
    assert meters_from_distance("5", unit_hint="km") == 5000.0
    assert meters_from_distance("2,320", unit_hint="km") == 2320.0
    assert meters_from_distance("2,320", unit_hint="m") == 2320.0
    assert meters_from_distance("11.00", unit_hint="km") == 11000.0
    assert meters_from_distance("110", unit_hint="km") == 110.0
    assert meters_from_distance("5", unit_hint="km") == 5000.0
    assert meters_from_distance(3218.688) == 3218.69
    assert pace_to_seconds_per_km("5:30") == 330.0
    assert pace_to_seconds_per_km(330) == 330.0
    assert pace_to_seconds_per_km(5.5) == 330.0
    assert map_activity_type("Trail Running") == "trail_running"
    assert map_activity_type("操场跑步") == "running"
    assert map_activity_type("力量训练") == "strength_training"
    assert map_activity_type("未知项目") == "other"
    assert parse_datetime("2026-11-01T07:30:00Z") == datetime(2026, 11, 1, 7, 30, tzinfo=UTC)


def test_placeholder_pace_is_treated_as_missing_and_derived():
    service = NormalizationService()
    row = {**CSV_ROW, "平均配速": "--"}
    record = service.normalize(RawRecord(source_type="manual", source_record_id="row-pace", payload=row))
    assert record.avg_pace_s_per_km == 360.0


def test_registered_sources_and_singleton():
    service = get_normalization_service()
    assert "manual" in service.registered_sources()
    assert get_normalization_service() is service


# --------------------------------------------------------- S1 / C-6 有效时区偏移


def test_caller_offset_applies_to_naive_time_and_is_persisted():
    service = NormalizationService()
    record = service.normalize(
        RawRecord(source_type="manual", source_record_id="s1-1", payload=CSV_ROW),
        tz_offset_min=480,
    )
    assert record.started_at == datetime(2026, 10, 31, 23, 30, tzinfo=UTC)
    assert record.tz_offset_min == 480


@pytest.mark.parametrize(
    ("raw_time", "expected_utc", "expected_offset"),
    [
        ("2026-11-01 07:30:00", datetime(2026, 10, 31, 23, 30, tzinfo=UTC), 480),
        ("2026-11-01T07:30:00", datetime(2026, 10, 31, 23, 30, tzinfo=UTC), 480),
        ("2026/11/01 07:30:00", datetime(2026, 10, 31, 23, 30, tzinfo=UTC), 480),
        ("2026-11-01T07:30:00+09:00", datetime(2026, 10, 31, 22, 30, tzinfo=UTC), 540),
        ("2026-11-01T07:30:00Z", datetime(2026, 11, 1, 7, 30, tzinfo=UTC), 0),
        ("2026-11-01T07:30:00+00:00", datetime(2026, 11, 1, 7, 30, tzinfo=UTC), 0),
    ],
)
def test_effective_offset_priority_and_persistence(raw_time, expected_utc, expected_offset):
    service = NormalizationService()
    row = {**CSV_ROW, "date": raw_time}
    record = service.normalize(
        RawRecord(source_type="manual", source_record_id="s1-2", payload=row),
        tz_offset_min=480,
    )
    assert record.started_at == expected_utc
    assert record.tz_offset_min == expected_offset


def test_row_offset_column_beats_caller_offset():
    service = NormalizationService()
    row = {**CSV_ROW, "tz_offset_min": "540"}
    record = service.normalize(
        RawRecord(source_type="manual", source_record_id="s1-3", payload=row),
        tz_offset_min=480,
    )
    assert record.started_at == datetime(2026, 10, 31, 22, 30, tzinfo=UTC)
    assert record.tz_offset_min == 540


def test_default_offset_stays_zero_for_backward_compatibility():
    """不传 tz_offset_min 时保持 Phase 1 行为（按 0 解释）。"""
    service = NormalizationService()
    record = service.normalize(
        RawRecord(source_type="manual", source_record_id="s1-4", payload=CSV_ROW)
    )
    assert record.started_at == datetime(2026, 11, 1, 7, 30, tzinfo=UTC)
    assert record.tz_offset_min == 0


# ------------------------------------------------------------- S1 / F-3 展示字段


def test_title_and_note_normalized_and_blank_to_none():
    service = NormalizationService()
    row = {**CSV_ROW, "标题": "  晨跑  ", "备注": "   "}
    record = service.normalize(RawRecord(source_type="manual", source_record_id="s1-5", payload=row))
    assert record.title == "晨跑"
    assert record.note is None


def test_title_and_note_do_not_affect_content_fingerprint():
    from app.services.sync_persist import source_payload_hash

    service = NormalizationService()
    base = service.normalize(
        RawRecord(source_type="manual", source_record_id="s1-6", payload={**CSV_ROW, "标题": "A"})
    )
    same = service.normalize(
        RawRecord(source_type="manual", source_record_id="s1-6", payload={**CSV_ROW, "标题": "B"})
    )
    assert base.record_hash == same.record_hash
    assert source_payload_hash(base) == source_payload_hash(same)
