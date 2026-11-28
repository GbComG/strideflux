"""P2-T2 规则引擎单测：规则正/反例、边界值、原始值不可变、确定性、作用域与文档一致性。

运行环境（隔离 SQLite，禁止连接 MySQL）：
    DATABASE_URL=sqlite:///<tmp>  RUNNERDATA_SQLITE_TEST_ISOLATED=1  RUNNERDATA_AGENT_A_TEST=1

本文件只测纯函数引擎，不依赖数据库；不复用、不修改任何既有测试文件。
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime

import pytest

from app.services.validation import (
    ValidatableRow,
    get_rule,
    list_rules,
    validate_batch,
    validate_row,
)

NOW = datetime(2026, 11, 19, 12, 0, 0, tzinfo=UTC)

MAPPING = {
    "started_at": "date",
    "activity_type": "type",
    "duration_s": "duration",
    "distance_m": "distance",
    "avg_hr": "avg_hr",
    "max_hr": "max_hr",
    "avg_pace_s_per_km": "pace",
}


def make_row(raw: dict, *, row_number: int = 1, source_type: str = "manual",
             unit_hints: dict | None = None, tz_offset_min: int = 0,
             mapping: dict | None = None, tracks: dict | None = None) -> ValidatableRow:
    return ValidatableRow(
        row_number=row_number,
        source_type=source_type,
        raw=raw,
        mapping=mapping or dict(MAPPING),
        unit_hints=unit_hints or {},
        tz_offset_min=tz_offset_min,
        tracks=tracks,
    )


GOOD_RAW = {
    "date": "2026-11-01 07:30:00",
    "type": "跑步",
    "distance": "5.0 km",
    "duration": "30:00",
    "avg_hr": 148,
    "max_hr": 160,
    "pace": "6:00",
}


def issues_of(result, *, level=None, code=None, field=None, rule_id=None):
    out = result.issues
    if level is not None:
        out = [i for i in out if i.level == level]
    if code is not None:
        out = [i for i in out if i.code == code]
    if field is not None:
        out = [i for i in out if i.field == field]
    if rule_id is not None:
        out = [i for i in out if i.rule_id == rule_id]
    return out


# ---------------------------------------------------------------------------
# 注册表与文档一致性
# ---------------------------------------------------------------------------

EXPECTED_RULE_IDS = {
    "V-REQ-001", "V-PARSE-001", "V-TIME-001", "V-TIME-002", "V-UNIT-001",
    "V-PACE-001", "V-HR-001", "V-HR-002", "V-DIST-001", "V-DIST-002",
    "V-DUR-001", "V-NULL-001", "V-DUP-001", "V-TYPE-001", "V-CONV-001",
    "V-TRACK-001", "V-STRUCT-001", "V-STRUCT-002",
}


def test_registry_ids_unique_and_match_design_doc():
    rules = list_rules()
    ids = [rule.rule_id for rule in rules]
    assert len(ids) == len(set(ids)), "规则 ID 不得重复"
    assert set(ids) == EXPECTED_RULE_IDS


def test_registry_scope_declaration():
    for rule in list_rules():
        if rule.scope == "common":
            assert rule.source_types == ()
        else:
            assert rule.scope == "source_specific"
            assert rule.source_types, "来源特定规则必须显式声明适用来源"
        assert rule.level in ("error", "warning", "info")
        # 阻断标记只应出现在 error 级规则上
        assert rule.blocking == (rule.level == "error")


def test_rule_spec_fields_complete():
    for rule in list_rules():
        assert rule.code and rule.trigger and rule.threshold_source and rule.description
        assert isinstance(rule.auto_normalizable, bool)


# ---------------------------------------------------------------------------
# V-REQ-001 必填缺失
# ---------------------------------------------------------------------------

def test_required_missing_reports_error_and_blocks():
    raw = {k: v for k, v in GOOD_RAW.items() if k != "date"}
    result = validate_row(make_row(raw), now=NOW)
    err = issues_of(result, level="error", code="required_missing", field="started_at")
    assert err and result.blocking


@pytest.mark.parametrize("field_key, canonical", [
    ("date", "started_at"), ("distance", "distance_m"), ("duration", "duration_s"),
])
def test_required_empty_string_is_error(field_key, canonical):
    raw = {**GOOD_RAW, field_key: ""}
    result = validate_row(make_row(raw), now=NOW)
    assert issues_of(result, level="error", code="required_missing", field=canonical)
    assert result.blocking


def test_required_explicit_none_is_error():
    # 显式 None 与缺键同样视为缺失，不得按 0 或空串放行
    raw = {**GOOD_RAW, "date": None, "distance": None, "duration": None}
    result = validate_row(make_row(raw), now=NOW)
    assert result.blocking
    assert {i.field for i in issues_of(result, level="error", code="required_missing")} == {
        "started_at", "distance_m", "duration_s",
    }


def test_good_row_has_no_required_error():
    result = validate_row(make_row(GOOD_RAW), now=NOW)
    assert not issues_of(result, level="error", code="required_missing")
    assert not result.blocking


# ---------------------------------------------------------------------------
# V-PARSE-001 数值解析失败
# ---------------------------------------------------------------------------

def test_duration_unparseable_is_error():
    raw = {**GOOD_RAW, "duration": "abc"}
    result = validate_row(make_row(raw), now=NOW)
    err = issues_of(result, level="error", code="parse_failed", field="duration_s")
    assert err and result.blocking


def test_distance_unparseable_with_confirmed_unit_is_error():
    raw = {**GOOD_RAW, "distance": "abc"}
    result = validate_row(make_row(raw, unit_hints={"distance_m": "km"}), now=NOW)
    err = issues_of(result, level="error", code="parse_failed", field="distance_m")
    assert err and result.blocking


def test_pace_unparseable_is_error():
    raw = {**GOOD_RAW, "pace": "not-a-pace"}
    result = validate_row(make_row(raw), now=NOW)
    assert issues_of(result, level="error", code="parse_failed", field="avg_pace_s_per_km")
    assert result.blocking


# ---------------------------------------------------------------------------
# V-TIME-001 / V-TIME-002 时间格式与有效性
# ---------------------------------------------------------------------------

def test_time_unparseable_is_error():
    raw = {**GOOD_RAW, "date": "not-a-date"}
    result = validate_row(make_row(raw), now=NOW)
    assert issues_of(result, level="error", code="time_unparseable", field="started_at")
    assert result.blocking


def test_time_before_2000_is_warning():
    raw = {**GOOD_RAW, "date": "1999-12-31 07:30:00"}
    result = validate_row(make_row(raw), now=NOW)
    warn = issues_of(result, level="warning", code="time_out_of_range", field="started_at")
    assert warn and not result.blocking


def test_time_future_beyond_one_day_is_warning():
    raw = {**GOOD_RAW, "date": "2026-11-22 07:30:00"}
    result = validate_row(make_row(raw), now=NOW)
    assert issues_of(result, level="warning", code="time_out_of_range")


@pytest.mark.parametrize("value", ["2000-01-01 00:00:00", "2026-11-20 00:00:00"])
def test_time_boundary_values_accepted(value):
    raw = {**GOOD_RAW, "date": value}
    result = validate_row(make_row(raw), now=NOW)
    assert not issues_of(result, code="time_out_of_range")


# ---------------------------------------------------------------------------
# V-UNIT-001 单位未确认（严格模式，不放宽）
# ---------------------------------------------------------------------------

def test_bare_distance_without_unit_is_error():
    raw = {**GOOD_RAW, "distance": "5.0"}
    result = validate_row(make_row(raw), now=NOW)
    err = issues_of(result, level="error", code="unit_unconfirmed", field="distance_m")
    assert err and result.blocking


def test_distance_with_cell_suffix_ok():
    result = validate_row(make_row(GOOD_RAW), now=NOW)
    assert not issues_of(result, code="unit_unconfirmed")
    assert result.normalized["distance_m"] == 5000.0


def test_distance_with_confirmed_hint_ok():
    raw = {**GOOD_RAW, "distance": "5.0"}
    result = validate_row(make_row(raw, unit_hints={"distance_m": "km"}), now=NOW)
    assert not issues_of(result, code="unit_unconfirmed")
    assert result.normalized["distance_m"] == 5000.0


# ---------------------------------------------------------------------------
# V-PACE-001 配速一致性（>20% 才命中；边界 19.9% / 20.0% / 20.1%）
# ---------------------------------------------------------------------------

def _pace_row(declared_pace: float) -> ValidatableRow:
    # 5 km / 1800 s → 推导配速 360 s/km
    return make_row({**GOOD_RAW, "pace": declared_pace})


def test_pace_mismatch_above_20_percent_warns():
    result = validate_row(_pace_row(299.75), now=NOW)  # 偏差 ≈20.1%
    assert issues_of(result, code="pace_mismatch", field="avg_pace_s_per_km")


def test_pace_mismatch_below_20_percent_passes():
    result = validate_row(_pace_row(300.25), now=NOW)  # 偏差 ≈19.9%
    assert not issues_of(result, code="pace_mismatch")


def test_pace_mismatch_exactly_20_percent_passes():
    result = validate_row(_pace_row(300.0), now=NOW)  # 偏差恰好 20.0%，规则为 >20%
    assert not issues_of(result, code="pace_mismatch")


def test_pace_consistent_no_warning():
    result = validate_row(make_row(GOOD_RAW), now=NOW)
    assert not issues_of(result, code="pace_mismatch")


# ---------------------------------------------------------------------------
# V-HR-001 心率边界 29 / 30 / 240 / 241；越界保留原值
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value, flagged", [(29, True), (30, False), (240, False), (241, True)])
def test_hr_boundary_values(value, flagged):
    raw = {**GOOD_RAW, "avg_hr": value}
    result = validate_row(make_row(raw), now=NOW)
    warn = issues_of(result, code="hr_out_of_range", field="avg_hr")
    assert bool(warn) is flagged


def test_hr_non_integer_is_unparseable_warning():
    raw = {**GOOD_RAW, "avg_hr": 150.5}
    result = validate_row(make_row(raw), now=NOW)
    assert issues_of(result, code="hr_unparseable", field="avg_hr")


def test_hr_out_of_range_keeps_raw_value():
    raw = {**GOOD_RAW, "avg_hr": 241}
    result = validate_row(make_row(raw), now=NOW)
    assert result.raw["avg_hr"] == 241
    assert result.normalized["avg_hr"] == 241  # 保留原整数，不截断成 240


# ---------------------------------------------------------------------------
# V-HR-002 心率顺序倒置
# ---------------------------------------------------------------------------

def test_max_hr_below_avg_hr_warns_without_swap():
    raw = {**GOOD_RAW, "avg_hr": 160, "max_hr": 120}
    result = validate_row(make_row(raw), now=NOW)
    assert issues_of(result, code="hr_order_inverted")
    assert result.normalized["avg_hr"] == 160
    assert result.normalized["max_hr"] == 120


# ---------------------------------------------------------------------------
# V-DIST-001 / V-DIST-002 距离有效性
# ---------------------------------------------------------------------------

def test_non_positive_distance_warns():
    raw = {**GOOD_RAW, "distance": "0 km"}
    result = validate_row(make_row(raw), now=NOW)
    assert issues_of(result, code="distance_non_positive")


@pytest.mark.parametrize("distance, duration, flagged", [
    ("99 m", "00:59", True),   # <100 m 且 <60 s
    ("100 m", "01:00", False), # 边界：100 m / 60 s
    ("99 m", "01:01", False),  # 距离短但时长不短
    ("101 m", "00:59", False), # 时长短但距离不短
])
def test_short_record_boundaries(distance, duration, flagged):
    raw = {**GOOD_RAW, "distance": distance, "duration": duration}
    result = validate_row(make_row(raw), now=NOW)
    warn = issues_of(result, code="distance_duration_too_short")
    assert bool(warn) is flagged


@pytest.mark.parametrize("duration", ["00:00", 0, -5])
def test_duration_non_positive_warns_not_blocking(duration):
    # D2：对齐现役 normalization.py:414-415 的 duration_s <= 0 告警口径（warning，不阻断）
    raw = {**GOOD_RAW, "duration": duration}
    result = validate_row(make_row(raw), now=NOW)
    warn = issues_of(result, level="warning", code="duration_non_positive", field="duration_s")
    assert warn and not result.blocking


# ---------------------------------------------------------------------------
# V-NULL-001 空值策略：不补零、不插值
# ---------------------------------------------------------------------------

def test_missing_optional_fields_stay_none():
    raw = {k: v for k, v in GOOD_RAW.items() if k not in ("avg_hr", "max_hr", "pace")}
    result = validate_row(make_row(raw), now=NOW)
    assert result.normalized["avg_hr"] is None
    assert result.normalized["max_hr"] is None
    assert result.normalized["avg_pace_s_per_km"] is not None  # 由距离/时长推导
    assert not issues_of(result, level="error")


def test_null_rule_is_strategy_registered_and_does_not_emit():
    # D1：V-NULL-001 为策略性登记（emits_issue=False），本轮引擎不产出该规则 issue；
    # 缺失可选字段即留 None，不补零、不插值、不估算。
    spec = get_rule("V-NULL-001")
    assert spec.emits_issue is False
    raw = {k: v for k, v in GOOD_RAW.items() if k not in ("avg_hr", "max_hr", "pace")}
    result = validate_row(make_row(raw), now=NOW)
    assert not issues_of(result, rule_id="V-NULL-001")
    assert not issues_of(result, code="null_kept_missing")


def test_emits_issue_flag_consistent_across_registry():
    for rule in list_rules():
        assert isinstance(rule.emits_issue, bool)
    assert [r.rule_id for r in list_rules() if not r.emits_issue] == ["V-NULL-001"]


# ---------------------------------------------------------------------------
# V-TYPE-001 类型归一
# ---------------------------------------------------------------------------

def test_unmapped_type_keeps_raw_and_falls_back_to_other():
    raw = {**GOOD_RAW, "type": "轮滑"}
    result = validate_row(make_row(raw), now=NOW)
    info = issues_of(result, code="type_unmapped", field="activity_type")
    assert info
    assert result.normalized["activity_type"] == "other"
    assert result.raw["type"] == "轮滑"


def test_known_type_maps_without_info():
    result = validate_row(make_row(GOOD_RAW), now=NOW)
    assert result.normalized["activity_type"] == "running"
    assert not issues_of(result, code="type_unmapped")


# ---------------------------------------------------------------------------
# V-DUP-001 文件内完全重复行
# ---------------------------------------------------------------------------

def test_exact_duplicate_row_marked_skipped():
    rows = [make_row(GOOD_RAW, row_number=1), make_row(GOOD_RAW, row_number=2)]
    batch = validate_batch(rows, now=NOW)
    assert batch.rows[0].skipped_duplicate is False
    assert batch.rows[1].skipped_duplicate is True
    assert issues_of(batch.rows[1], code="duplicate_row")
    assert batch.counters["duplicate_rows"] == 1


def test_near_duplicate_not_flagged():
    other = {**GOOD_RAW, "avg_hr": 149}
    batch = validate_batch([make_row(GOOD_RAW, row_number=1), make_row(other, row_number=2)], now=NOW)
    assert batch.counters["duplicate_rows"] == 0


# ---------------------------------------------------------------------------
# V-STRUCT-001 未映射字段显式提示；V-STRUCT-002 未知结构
# ---------------------------------------------------------------------------

def test_unmapped_column_reported_as_file_level_info():
    raw = {**GOOD_RAW, "赞助商": "brand-x"}
    batch = validate_batch([make_row(raw)], headers=list(raw.keys()), now=NOW)
    info = [i for i in batch.file_level_issues if i.code == "unmapped_field"]
    assert any(i.field == "赞助商" for i in info)
    assert "赞助商" in batch.rows[0].normalized["raw_extras"]


def test_non_dict_record_is_blocking_error():
    row = ValidatableRow(row_number=1, source_type="manual", raw="not-a-dict", mapping={})
    result = validate_row(row, now=NOW)
    assert result.blocking
    assert issues_of(result, level="error", code="invalid_record_structure")


# ---------------------------------------------------------------------------
# V-TRACK-001 轨迹异常点（来源特定）
# ---------------------------------------------------------------------------

def test_track_rule_is_source_specific():
    spec = get_rule("V-TRACK-001")
    assert spec.scope == "source_specific"
    assert "coros_mcp" in spec.source_types and "garmin_mcp" in spec.source_types


def test_track_rule_not_triggered_for_manual_source():
    tracks = {"gps": [{"lat": 0, "lon": 0, "t_offset_s": 0}]}
    row = make_row(GOOD_RAW, tracks=tracks, source_type="manual")
    result = validate_row(row, now=NOW)
    assert not issues_of(result, code="track_anomaly")
    assert result.track_points_removed == 0


def test_track_anomalies_counted_and_reported():
    tracks = {"gps": [
        {"lat": 39.9042, "lon": 116.4074, "t_offset_s": 0},
        {"lat": 39.9050, "lon": 116.4080, "t_offset_s": 10},# 正常，作为前一有效点
        {"lat": 0, "lon": 0, "t_offset_s": 20},            # (0,0)
        {"lat": 39.9050, "lon": 116.4080, "t_offset_s": 5}, # 时间倒退（<10 s）
        {"lat": 40.9042, "lon": 117.4074, "t_offset_s": 30},# 跳跃 >1 km
        {"lat": 39.9050, "lon": 116.4080, "t_offset_s": 40},# 正常
    ]}
    row = make_row(GOOD_RAW, tracks=tracks, source_type="coros_mcp")
    result = validate_row(row, now=NOW)
    warn = issues_of(result, code="track_anomaly", field="tracks")
    assert warn
    assert result.track_points_removed == 3


# ---------------------------------------------------------------------------
# V-CONV-001 自动换算成功 info（D4）
# ---------------------------------------------------------------------------

def test_distance_conversion_success_emits_info_not_blocking():
    result = validate_row(make_row(GOOD_RAW), now=NOW)
    info = issues_of(result, level="info", code="distance_converted", field="distance_m")
    assert info and not result.blocking


def test_tz_offset_applied_emits_info_not_blocking():
    result = validate_row(make_row(GOOD_RAW, tz_offset_min=480), now=NOW)
    info = issues_of(result, level="info", code="tz_offset_applied", field="started_at")
    assert info and not result.blocking


def test_zero_tz_offset_emits_no_tz_info():
    result = validate_row(make_row(GOOD_RAW, tz_offset_min=0), now=NOW)
    assert not issues_of(result, code="tz_offset_applied")


# --- S1 / P3-1：提示文案必须与实际参与换算的偏移一致（规则 ID / level / code 不变）

def test_tz_info_naive_time_uses_passed_offset():
    result = validate_row(make_row(GOOD_RAW, tz_offset_min=480), now=NOW)
    info = issues_of(result, level="info", code="tz_offset_applied", field="started_at")
    assert len(info) == 1
    assert "480" in info[0].message
    assert info[0].rule_id == "V-CONV-001"
    assert not result.blocking


def test_tz_info_explicit_offset_is_recorded_offset():
    raw = {**GOOD_RAW, "date": "2026-11-01T07:30:00+09:00"}
    result = validate_row(make_row(raw, tz_offset_min=480), now=NOW)
    info = issues_of(result, level="info", code="tz_offset_applied", field="started_at")
    assert len(info) == 1
    assert "540" in info[0].message
    assert "480" not in info[0].message
    assert "显式" in info[0].message
    assert info[0].rule_id == "V-CONV-001"
    assert not result.blocking
    # 换算结果仍由记录内偏移决定
    assert result.normalized["started_at"] == "2026-10-31T22:30:00+00:00"


def test_tz_info_explicit_utc_never_claims_default_offset():
    raw = {**GOOD_RAW, "date": "2026-11-01T07:30:00Z"}
    result = validate_row(make_row(raw, tz_offset_min=480), now=NOW)
    info = issues_of(result, level="info", code="tz_offset_applied", field="started_at")
    assert len(info) == 1
    assert "480" not in info[0].message
    assert "0 分钟" in info[0].message
    assert result.normalized["started_at"] == "2026-11-01T07:30:00+00:00"


def test_tz_info_row_offset_column_beats_caller_offset():
    raw = {**GOOD_RAW, "时区偏移": "540"}
    result = validate_row(make_row(raw, tz_offset_min=480), now=NOW)
    info = issues_of(result, level="info", code="tz_offset_applied", field="started_at")
    assert len(info) == 1
    assert "540" in info[0].message
    assert result.normalized["started_at"] == "2026-10-31T22:30:00+00:00"


# ---------------------------------------------------------------------------
# 原始值不可篡改 & 确定性
# ---------------------------------------------------------------------------

def test_raw_payload_not_mutated():
    raw = copy.deepcopy(GOOD_RAW)
    snapshot = json.dumps(raw, sort_keys=True, ensure_ascii=False, default=str)
    result = validate_row(make_row(raw), now=NOW)
    assert json.dumps(result.raw, sort_keys=True, ensure_ascii=False, default=str) == snapshot
    assert json.dumps(raw, sort_keys=True, ensure_ascii=False, default=str) == snapshot


def test_deterministic_same_input_same_output():
    row_a = make_row({**GOOD_RAW, "avg_hr": 299})
    row_b = make_row({**GOOD_RAW, "avg_hr": 299})
    first = validate_row(row_a, now=NOW)
    second = validate_row(row_b, now=NOW)
    assert [(i.rule_id, i.code, i.field, i.message) for i in first.issues] == \
           [(i.rule_id, i.code, i.field, i.message) for i in second.issues]
    assert first.normalized == second.normalized


def test_batch_counters_consistent():
    rows = [
        make_row(GOOD_RAW, row_number=1),
        make_row({**GOOD_RAW, "avg_hr": 299}, row_number=2),
        make_row(GOOD_RAW, row_number=3),  # 与第 1 行完全重复
        make_row({**GOOD_RAW, "duration": "abc"}, row_number=4),
    ]
    batch = validate_batch(rows, now=NOW)
    assert batch.counters["total"] == 4
    assert batch.counters["error_rows"] == 1
    assert batch.counters["duplicate_rows"] == 1
    assert batch.counters["warning_rows"] == 1
    # warning 不阻断：第 2 行带警告但仍计入 valid
    assert batch.counters["valid"] == 2
