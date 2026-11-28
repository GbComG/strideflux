"""P1-1 数值溯源校验专项测试：正常命中、变异篡改、换算、缺失、冲突。"""

from __future__ import annotations

import json

import pytest

from app.agent.verification import ToolEvidence, verify_final_answer


def _evidence(name: str, data: dict, call_id: str = "call_1") -> ToolEvidence:
    return ToolEvidence(name=name, arguments={}, call_id=call_id, payload={"ok": True, "data": data})


def _figure(
    figure_id: str,
    *,
    label: str,
    value: float,
    unit: str,
    source_tool: str,
    source_path: str,
    source_unit: str,
    source_metric: str | None = None,
) -> dict:
    figure = {
        "id": figure_id,
        "label": label,
        "value": value,
        "unit": unit,
        "source_tool": source_tool,
        "source_path": source_path,
        "source_unit": source_unit,
    }
    if source_metric is not None:
        figure["source_metric"] = source_metric
    return figure


def _answer(segments: list[dict], figures: list[dict] | None = None) -> str:
    return json.dumps({"segments": segments, "figures": figures or []}, ensure_ascii=False)


def _text(text: str) -> dict:
    return {"type": "text", "text": text}


def _ref(figure_id: str) -> dict:
    return {"type": "figure", "figure_id": figure_id}


def test_exact_match_all_fields_verified_with_declared_precision():
    evidence = [
        _evidence(
            "stats_compute",
            {
                "activity_count": 3,
                "total_distance_m": 10000,
                "total_duration_s": 3000,
                "avg_pace_s_per_km": 300,
                "avg_hr": 150,
            },
        )
    ]
    content = _answer(
        [_text("共 "), _ref("count"), _text("跑步，合计 "), _ref("km"), _text("。")],
        [
            _figure("count", label="跑步次数", value=3, unit="count", source_tool="stats_compute",
                    source_path="data.activity_count", source_unit="count", source_metric="activity_count"),
            _figure("km", label="总距离", value=10.0, unit="km", source_tool="stats_compute",
                    source_path="data.total_distance_m", source_unit="m", source_metric="total_distance"),
        ],
    )
    answer, result = verify_final_answer(content, evidence)
    assert answer == "共 3 次跑步，合计 10.00 km。"
    assert result.status == "verified"
    assert result.figures_verified == 2
    assert result.figures_unverified == 0
    assert [item.status for item in result.items] == ["verified", "verified"]


def test_tampered_number_is_rejected_and_not_presented_as_fact():
    evidence = [_evidence("stats_compute", {"activity_count": 3, "total_distance_m": 10000})]
    content = _answer(
        [_text("共 "), _ref("count"), _text("跑步。")],
        [
            _figure("count", label="跑步次数", value=4, unit="count", source_tool="stats_compute",
                    source_path="data.activity_count", source_unit="count", source_metric="activity_count"),
        ],
    )
    answer, result = verify_final_answer(content, evidence)
    assert result.status == "failed"
    assert result.figures_unverified == 1
    assert answer == "回答中的数值均未通过核验，未生成确定结论。"
    assert "4 次" not in answer


def test_valid_unit_conversion_meter_to_km_seconds_to_hms_pace_to_display():
    evidence = [
        _evidence(
            "stats_compute",
            {"total_distance_m": 12340, "total_duration_s": 3605, "avg_pace_s_per_km": 285.4},
        )
    ]
    content = _answer(
        [_ref("distance"), _text("，"), _ref("duration"), _text("，"), _ref("pace")],
        [
            _figure("distance", label="总距离", value=12.34, unit="km", source_tool="stats_compute",
                    source_path="data.total_distance_m", source_unit="m", source_metric="total_distance"),
            _figure("duration", label="总时长", value=3605, unit="hms", source_tool="stats_compute",
                    source_path="data.total_duration_s", source_unit="s", source_metric="total_duration"),
            _figure("pace", label="平均配速", value=285.4, unit="pace", source_tool="stats_compute",
                    source_path="data.avg_pace_s_per_km", source_unit="s_per_km", source_metric="avg_pace"),
        ],
    )
    answer, result = verify_final_answer(content, evidence)
    assert result.status == "verified"
    assert answer == "12.34 km，1:00:05，4:45/km"
    assert all(item.status == "verified" for item in result.items)


def test_invalid_unit_conversion_is_rejected():
    evidence = [_evidence("stats_compute", {"avg_pace_s_per_km": 300})]
    content = _answer(
        [_ref("pace")],
        [
            _figure("pace", label="平均配速", value=300, unit="km", source_tool="stats_compute",
                    source_path="data.avg_pace_s_per_km", source_unit="s_per_km", source_metric="avg_pace"),
        ],
    )
    _answer_text, result = verify_final_answer(content, evidence)
    assert result.status == "failed"
    assert result.items[0].reason == "不允许的单位换算"


def test_empty_tool_result_is_not_silently_accepted():
    evidence = [ToolEvidence("stats_compute", {}, "call_1", {"ok": True, "data": {}})]
    content = _answer(
        [_ref("count")],
        [
            _figure("count", label="跑步次数", value=0, unit="count", source_tool="stats_compute",
                    source_path="data.activity_count", source_unit="count", source_metric="activity_count"),
        ],
    )
    _answer_text, result = verify_final_answer(content, evidence)
    assert result.status == "failed"
    assert "不存在该字段" in (result.items[0].reason or "")


def test_missing_field_and_missing_path_are_unverified():
    evidence = [_evidence("activities_query", {"total": 2, "items": []})]
    for path in ("data.activity_count", "data.no_such_field", "data.items[0].distance_m"):
        content = _answer(
            [_ref("f")],
            [
                _figure("f", label="缺失字段", value=1, unit="count", source_tool="activities_query",
                        source_path=path, source_unit="count"),
            ],
        )
        _answer_text, result = verify_final_answer(content, evidence)
        assert result.status == "failed"
        assert result.items[0].status == "unverified"


def test_empty_list_index_path_is_unverified():
    evidence = [_evidence("activities_query", {"total": 0, "items": []})]
    content = _answer(
        [_ref("distance")],
        [
            _figure("distance", label="最近一次距离", value=5.0, unit="km", source_tool="activities_query",
                    source_path="data.items[0].distance_m", source_unit="m", source_metric="activity_distance"),
        ],
    )
    _answer_text, result = verify_final_answer(content, evidence)
    assert result.status == "failed"
    assert result.items[0].status == "unverified"
    assert "不存在该字段或结果为空" in (result.items[0].reason or "")


def test_source_tool_not_executed_is_unverified():
    evidence = [_evidence("stats_compute", {"activity_count": 3})]
    content = _answer(
        [_ref("f")],
        [
            _figure("f", label="跑步次数", value=3, unit="count", source_tool="activities_query",
                    source_path="data.activity_count", source_unit="count", source_metric="activity_count"),
        ],
    )
    _answer_text, result = verify_final_answer(content, evidence)
    assert result.status == "failed"
    assert result.items[0].reason == "来源工具未在本轮执行"


def test_multiple_tool_results_combine_and_each_figure_keeps_its_own_source():
    evidence = [
        _evidence("stats_compute", {"activity_count": 2}, "call_stats"),
        _evidence("activities_query", {"items": [{"distance_m": 5000}]}, "call_query"),
    ]
    content = _answer(
        [_ref("count"), _text("；最近一次 "), _ref("last")],
        [
            _figure("count", label="跑步次数", value=2, unit="count", source_tool="stats_compute",
                    source_path="data.activity_count", source_unit="count", source_metric="activity_count"),
            _figure("last", label="最近一次距离", value=5.0, unit="km", source_tool="activities_query",
                    source_path="data.items[0].distance_m", source_unit="m", source_metric="activity_distance"),
        ],
    )
    answer, result = verify_final_answer(content, evidence)
    assert answer == "2 次；最近一次 5.00 km"
    assert result.status == "verified"
    assert result.figures_verified == 2


def test_unregistered_number_in_text_fails_even_when_other_figures_are_valid():
    evidence = [_evidence("stats_compute", {"activity_count": 3})]
    content = _answer(
        [_text("近 30 天共 "), _ref("count"), _text("跑步。")],
        [
            _figure("count", label="跑步次数", value=3, unit="count", source_tool="stats_compute",
                    source_path="data.activity_count", source_unit="count", source_metric="activity_count"),
        ],
    )
    answer, result = verify_final_answer(content, evidence)
    assert result.status == "failed"
    assert result.figures_verified == 0
    assert answer == "回答未通过数值核验，未生成确定结论。"
    assert "30" not in answer


def test_one_of_multiple_figures_invalid_degrades_to_partial_not_silent_pass():
    evidence = [_evidence("stats_compute", {"activity_count": 3, "total_distance_m": 10000})]
    content = _answer(
        [_text("共 "), _ref("count"), _text("跑步，合计 "), _ref("distance"), _text("。")],
        [
            _figure("count", label="跑步次数", value=3, unit="count", source_tool="stats_compute",
                    source_path="data.activity_count", source_unit="count", source_metric="activity_count"),
            _figure("distance", label="总距离", value=99.0, unit="km", source_tool="stats_compute",
                    source_path="data.total_distance_m", source_unit="m", source_metric="total_distance"),
        ],
    )
    answer, result = verify_final_answer(content, evidence)
    assert result.status == "partial"
    assert result.figures_verified == 1
    assert result.figures_unverified == 1
    assert answer == "共 3 次跑步，合计 （该数值未通过核验）。"
    assert "99" not in answer


def test_malformed_structured_output_is_failed():
    answer, result = verify_final_answer("共 3 次跑步。", [])
    assert result.status == "failed"
    assert "JSON" in (result.message or "")
    assert answer == "回答未通过数值核验，未生成确定结论。"


def test_conflicting_duplicate_tool_results_are_unverified():
    evidence = [
        _evidence("stats_compute", {"activity_count": 2}, "call_a"),
        _evidence("stats_compute", {"activity_count": 5}, "call_b"),
    ]
    content = _answer(
        [_ref("count")],
        [
            _figure("count", label="跑步次数", value=2, unit="count", source_tool="stats_compute",
                    source_path="data.activity_count", source_unit="count", source_metric="activity_count"),
        ],
    )
    _answer_text, result = verify_final_answer(content, evidence)
    assert result.status == "failed"
    assert result.items[0].status == "unverified"
    assert result.items[0].reason == "多个工具结果之间存在冲突"


def test_declared_source_unit_must_match_field_unit():
    evidence = [_evidence("stats_compute", {"total_distance_m": 10000})]
    content = _answer(
        [_ref("distance")],
        [
            _figure("distance", label="总距离", value=10.0, unit="km", source_tool="stats_compute",
                    source_path="data.total_distance_m", source_unit="km", source_metric="total_distance"),
        ],
    )
    _answer_text, result = verify_final_answer(content, evidence)
    assert result.status == "failed"
    assert result.items[0].status == "unverified"
    assert "实际单位不一致" in (result.items[0].reason or "")


def test_source_path_expression_like_access_is_rejected_without_evaluation():
    evidence = [_evidence("stats_compute", {"activity_count": 3})]
    content = _answer(
        [_ref("count")],
        [
            _figure("count", label="跑步次数", value=3, unit="count", source_tool="stats_compute",
                    source_path="data.__class__", source_unit="count", source_metric="activity_count"),
        ],
    )
    _answer_text, result = verify_final_answer(content, evidence)
    assert result.status == "failed"
    assert result.items[0].status == "unverified"


@pytest.mark.parametrize(
    ("raw", "value", "unit", "expected_reason"),
    [
        ({"avg_hr": 143.18}, 143, "bpm", None),
        ({"avg_hr": 143.18}, 144, "bpm", "声明的 value 与工具结果不一致"),
        ({"total_distance_m": 10344.6}, 10.34, "km", None),
        ({"total_distance_m": 10344.6}, 10.35, "km", "声明的 value 与工具结果不一致"),
    ],
)
def test_rounding_boundaries_are_explicit(raw, value, unit, expected_reason):
    evidence = [
        _evidence(
            "stats_compute",
            raw,
        )
    ]
    path = "data.avg_hr" if "avg_hr" in raw else "data.total_distance_m"
    source_unit = "bpm" if "avg_hr" in raw else "m"
    content = _answer(
        [_ref("f")],
        [
            _figure("f", label=("平均心率" if "avg_hr" in raw else "总距离"), value=value, unit=unit,
                    source_tool="stats_compute",
                    source_path=path, source_unit=source_unit,
                    source_metric=("avg_hr" if "avg_hr" in raw else "total_distance")),
        ],
    )
    _answer_text, result = verify_final_answer(content, evidence)
    if expected_reason is None:
        assert result.status == "verified"
    else:
        assert result.status == "failed"
        assert result.items[0].status == "unverified"


def test_unregistered_figure_reference_is_unverified_not_not_applicable():
    evidence = [_evidence("stats_compute", {"activity_count": 3})]
    content = _answer([_text("共 "), _ref("missing"), _text("跑步。")])
    answer, result = verify_final_answer(content, evidence)
    assert result.status == "failed"
    assert result.figures_unverified == 1
    assert result.items[0].reason == "figure 未在 figures 中登记"
    assert answer == "回答中的数值均未通过核验，未生成确定结论。"


def test_no_numeric_answer_is_not_applicable():
    evidence = [_evidence("activities_query", {"items": []})]
    content = _answer([_text("当前所选区间内没有可展示的训练记录。")])
    answer, result = verify_final_answer(content, evidence)
    assert answer == "当前所选区间内没有可展示的训练记录。"
    assert result.status == "not_applicable"
    assert result.figures_total == 0


# ============================================================
# P1-1 第二轮修复：指标语义绑定（F-01）、Unicode 数字门禁（F-02）、
# 数值溢出兜底（F-03）。全部通过真实核验入口 verify_final_answer 断言。
# ============================================================
def _one(figure: dict) -> str:
    return _answer([_ref(figure["id"])], [figure])


def test_avg_hr_label_with_max_hr_value_is_rejected():
    """最大心率不能冒充平均心率（数值恰好相等也不通过）。"""
    evidence = [_evidence("stats_compute", {"avg_hr": 160, "max_hr": 160})]
    figure = _figure(
        "f", label="平均心率", value=160, unit="bpm", source_tool="stats_compute",
        source_path="data.max_hr", source_unit="bpm", source_metric="avg_hr",
    )
    _answer_text, result = verify_final_answer(_one(figure), evidence)
    assert result.status == "failed"
    assert result.items[0].status == "unverified"
    assert "source_metric" in (result.items[0].reason or "")


def test_avg_hr_label_with_correct_max_hr_metric_is_still_rejected():
    """即使 source_metric 与字段一致，label 说成平均心率也必须拒绝。"""
    evidence = [_evidence("stats_compute", {"avg_hr": 160, "max_hr": 160})]
    figure = _figure(
        "f", label="平均心率", value=160, unit="bpm", source_tool="stats_compute",
        source_path="data.max_hr", source_unit="bpm", source_metric="max_hr",
    )
    _answer_text, result = verify_final_answer(_one(figure), evidence)
    assert result.status == "failed"
    assert result.items[0].status == "unverified"
    assert "label" in (result.items[0].reason or "")


def test_best_pace_cannot_stand_in_for_avg_pace():
    evidence = [
        _evidence("activity_detail", {"avg_pace_s_per_km": 300, "best_pace_s_per_km": 300})
    ]
    figure = _figure(
        "f", label="平均配速", value=300, unit="pace", source_tool="activity_detail",
        source_path="data.best_pace_s_per_km", source_unit="s_per_km", source_metric="avg_pace",
    )
    _answer_text, result = verify_final_answer(_one(figure), evidence)
    assert result.status == "failed"
    assert result.items[0].status == "unverified"


def test_lap_distance_cannot_stand_in_for_total_distance():
    evidence = [
        _evidence(
            "activity_detail",
            {"distance_m": 10000, "laps": [{"lap_index": 1, "distance_m": 10000}]},
        )
    ]
    figure = _figure(
        "f", label="总距离", value=10.0, unit="km", source_tool="activity_detail",
        source_path="data.laps[0].distance_m", source_unit="m", source_metric="total_distance",
    )
    _answer_text, result = verify_final_answer(_one(figure), evidence)
    assert result.status == "failed"
    assert result.items[0].status == "unverified"


def test_moving_duration_cannot_stand_in_for_total_duration():
    evidence = [_evidence("stats_compute", {"total_duration_s": 1800, "moving_duration_s": 1800})]
    figure = _figure(
        "f", label="总时长", value=1800, unit="s", source_tool="stats_compute",
        source_path="data.moving_duration_s", source_unit="s", source_metric="total_duration",
    )
    _answer_text, result = verify_final_answer(_one(figure), evidence)
    assert result.status == "failed"
    assert result.items[0].status == "unverified"


def test_record_id_cannot_stand_in_for_run_count():
    evidence = [_evidence("activities_query", {"total": 2, "items": [{"id": 2}]})]
    figure = _figure(
        "f", label="跑步次数", value=2, unit="count", source_tool="activities_query",
        source_path="data.items[0].id", source_unit="count", source_metric="activity_count",
    )
    _answer_text, result = verify_final_answer(_one(figure), evidence)
    assert result.status == "failed"
    assert result.items[0].status == "unverified"


def test_page_metadata_cannot_stand_in_for_run_count():
    evidence = [
        _evidence("stats_compute", {"activity_count": 2, "items_total": 20, "page_size": 20})
    ]
    for path in ("data.items_total", "data.page_size"):
        figure = _figure(
            "f", label="跑步次数", value=20, unit="count", source_tool="stats_compute",
            source_path=path, source_unit="count", source_metric="activity_count",
        )
        _answer_text, result = verify_final_answer(_one(figure), evidence)
        assert result.status == "failed", path
        assert result.items[0].status == "unverified", path


def test_correct_label_metric_and_path_still_pass():
    """修复不得误杀：label + source_metric + source_path 全部正确时仍然通过。"""
    evidence = [
        _evidence(
            "activity_detail",
            {"avg_pace_s_per_km": 300.0, "laps": [{"lap_index": 1, "distance_m": 5000}]},
        )
    ]
    content = _answer(
        [_ref("pace"), _text("，第一圈 "), _ref("lap"), _text("。")],
        [
            _figure(
                "pace", label="平均配速", value=300, unit="pace", source_tool="activity_detail",
                source_path="data.avg_pace_s_per_km", source_unit="s_per_km",
                source_metric="avg_pace",
            ),
            _figure(
                "lap", label="单圈距离", value=5.0, unit="km", source_tool="activity_detail",
                source_path="data.laps[0].distance_m", source_unit="m",
                source_metric="lap_distance",
            ),
        ],
    )
    answer, result = verify_final_answer(content, evidence)
    assert result.status == "verified"
    assert answer == "5:00/km，第一圈 5.00 km。"


def test_missing_source_metric_is_rejected():
    evidence = [_evidence("stats_compute", {"activity_count": 3})]
    figure = _figure(
        "f", label="跑步次数", value=3, unit="count", source_tool="stats_compute",
        source_path="data.activity_count", source_unit="count",
    )  # 故意不传 source_metric
    _answer_text, result = verify_final_answer(_one(figure), evidence)
    assert result.status == "failed"
    assert result.items[0].status == "unverified"
    assert "source_metric" in (result.items[0].reason or "")


def test_unknown_field_is_rejected_as_unverifiable():
    """未登记语义的字段（如比例型 hr_coverage）一律 fail-closed。"""
    evidence = [_evidence("stats_compute", {"hr_coverage": 0.98})]
    figure = _figure(
        "f", label="样本量", value=0.98, unit="count", source_tool="stats_compute",
        source_path="data.hr_coverage", source_unit="count", source_metric="sample_size",
    )
    _answer_text, result = verify_final_answer(_one(figure), evidence)
    assert result.status == "failed"
    assert "未登记指标语义" in (result.items[0].reason or "")


@pytest.mark.parametrize(
    "text",
    [
        "共 ٣٠ 次跑步",       # 阿拉伯-印度数字
        "共 ३० 次跑步",       # 天城文数字
        "跑了 ³⁰ 次",          # 上标
        "跑了 ½ 次",           # 分数
        "第 Ⅻ 次训练",        # 罗马数字（Nl）
        "共 30 次跑步",        # ASCII（回归）
        "共 ３０ 次跑步",      # 全角（回归）
    ],
)
def test_unicode_digits_in_text_are_rejected(text):
    evidence = [_evidence("activities_query", {"items": []})]
    content = _answer([_text(text)])
    answer, result = verify_final_answer(content, evidence)
    assert result.status == "failed"
    assert answer == "回答未通过数值核验，未生成确定结论。"


def test_huge_integer_declared_value_is_rejected_without_exception():
    evidence = [_evidence("stats_compute", {"activity_count": 3})]
    figure = _figure(
        "f", label="跑步次数", value=10 ** 400, unit="count", source_tool="stats_compute",
        source_path="data.activity_count", source_unit="count", source_metric="activity_count",
    )
    _answer_text, result = verify_final_answer(_one(figure), evidence)  # 不得抛 OverflowError
    assert result.status == "failed"
    assert result.items[0].status == "unverified"
    assert "有限数值" in (result.items[0].reason or "")


def test_huge_integer_source_value_is_rejected_without_exception():
    evidence = [_evidence("stats_compute", {"activity_count": 10 ** 400})]
    figure = _figure(
        "f", label="跑步次数", value=3, unit="count", source_tool="stats_compute",
        source_path="data.activity_count", source_unit="count", source_metric="activity_count",
    )
    _answer_text, result = verify_final_answer(_one(figure), evidence)  # 不得抛 OverflowError
    assert result.status == "failed"
    assert result.items[0].status == "unverified"


def test_metric_tables_are_self_consistent():
    """白名单自洽：每个指标的标签非空、单位合法；位置覆盖必须指向已登记指标。"""
    from app.agent.verification import (
        ALLOWED_SOURCE_UNITS,
        FIELD_METRICS,
        METRICS,
        PATH_METRICS,
        metric_for_path,
    )

    for metric, spec in METRICS.items():
        assert spec.labels, metric
        assert spec.unit in ALLOWED_SOURCE_UNITS, metric
        assert all(label == "".join(label.split()).casefold() for label in spec.labels), metric
    for field_name, metric in FIELD_METRICS.items():
        assert metric in METRICS, field_name
    for path, metric in PATH_METRICS.items():
        assert metric in METRICS, path
    # 位置覆盖必须真的优先于同名裸字段
    assert metric_for_path("data.meta.sample_size") == "page_item_count"
    assert metric_for_path("data.sample_size") == "sample_size"
    assert metric_for_path("data.laps[0].distance_m") == "lap_distance"
    assert metric_for_path("data.items[0].distance_m") == "activity_distance"


@pytest.mark.parametrize(("vendor", "metric", "label", "expected"), [
    ("garmin_mcp", "garmin_activity_training_load", "Garmin 训练负荷", "verified"),
    ("coros_mcp", "coros_activity_training_load", "COROS 训练负荷", "verified"),
    ("garmin_mcp", "coros_activity_training_load", "COROS 训练负荷", "failed"),
    ("garmin_mcp", "training_load", "训练负荷", "failed"),
    (None, "garmin_activity_training_load", "Garmin 训练负荷", "failed"),
])
def test_activity_load_uses_vendor_provenance(vendor, metric, label, expected):
    evidence = [_evidence("activity_detail", {"training_load": 0, "training_load_source": vendor})]
    content = _answer([_ref("load")], [
        _figure("load", label=label, value=0, unit="au", source_tool="activity_detail",
                source_path="data.training_load", source_unit="au", source_metric=metric),
    ])
    rendered, outcome = verify_final_answer(content, evidence)
    assert outcome.status == expected
    if expected == "verified":
        assert rendered == f"{label} 0 AU"
