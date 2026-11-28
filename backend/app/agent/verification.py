"""Agent 最终回答的运行时数值溯源校验。

原则：
- 模型只能通过 figure 占位符把数值放进最终展示；正文文本不得直接携带数字；
- figure 的 source_tool 必须是本轮实际执行过的只读工具；
- source_path 只允许从该工具结果的 ``data`` 子树中按 ``key[index]`` 读取，不执行表达式；
- **指标语义由后端按 source_path 独立推导**，模型声明的 ``source_metric`` 与 ``label``
  都必须与该语义一致（P1-1 修复：单位一致 ≠ 指标一致）；
- 单位必须先与字段的实际单位一致，再按明确白名单换算；
- 无法验证的数值不展示为确定事实，只以核验提示占位或返回核验失败状态。
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

ALLOWED_UNITS = frozenset({"count", "m", "km", "s", "hms", "pace", "bpm", "au", "pct", "ms", "score", "spm", "garmin_load_scale"})
ALLOWED_SOURCE_UNITS = frozenset({"count", "m", "km", "s", "s_per_km", "bpm", "au", "pct", "ms", "score", "spm", "garmin_load_scale"})

# (source_unit, display_unit) -> 换算系数。只允许下表列出的明确换算。
UNIT_FACTORS: dict[tuple[str, str], float] = {
    ("count", "count"): 1.0,
    ("m", "m"): 1.0,
    ("m", "km"): 0.001,
    ("km", "km"): 1.0,
    ("km", "m"): 1000.0,
    ("s", "s"): 1.0,
    ("s", "hms"): 1.0,
    ("s_per_km", "pace"): 1.0,
    ("bpm", "bpm"): 1.0,
    ("au", "au"): 1.0,
    ("pct", "pct"): 1.0,
    ("ms", "ms"): 1.0,
    ("score", "score"): 1.0,
    ("spm", "spm"): 1.0,
    ("garmin_load_scale", "garmin_load_scale"): 1.0,
}


@dataclass(frozen=True, slots=True)
class MetricSpec:
    """一个指标语义：真实单位 + 允许的展示名称（规范化后精确匹配）。"""

    unit: str
    labels: frozenset[str]


#: 指标语义白名单。依据 = 工具真实返回结构（``app/tools/builtin.py`` +
#: ``app/services/analysis.py`` 的 summary/volume 字段），不是从字段名猜的：
#: - ``activity_count`` / ``sample_size``(summary) = 区间内活动条数（agg.count 同一值）；
#: - ``total_distance_m`` = 区间累计距离；``distance_m``(detail/items) = 单次活动距离；
#: - ``total_duration_s`` = 有效时长合计（移动时长优先）；``total_elapsed_s`` = 总耗时；
#: - ``moving_duration_s`` = 移动时长；``duration_s`` = 单次活动总耗时；
#: - ``avg_hr`` = 按活动耗时加权的平均心率（summary）/ 单次平均心率（detail/items）；
#: - ``max_hr`` = 最大心率；``best_pace_s_per_km`` = 单次活动最佳配速；
#: - ``id`` = 记录 ID；``page``/``page_size``/``items_total``/``meta.sample_size`` = 分页元信息。
METRICS: dict[str, MetricSpec] = {
    "pb_measured_time": MetricSpec("s", frozenset({"实测个人最佳"})),
    "pb_estimated_time": MetricSpec("s", frozenset({"折算参考用时"})),
    "performance_actual": MetricSpec("s", frozenset({"实测用时"})),
    "performance_prediction": MetricSpec("s", frozenset({"预测用时"})),
    "prediction_lower": MetricSpec("s", frozenset({"预测区间下界"})),
    "prediction_upper": MetricSpec("s", frozenset({"预测区间上界"})),
    "ability_equivalent": MetricSpec("s", frozenset({"五公里等效用时"})),
    "performance_change": MetricSpec("pct", frozenset({"近期能力变化"})),
    "target_distance": MetricSpec("m", frozenset({"目标距离"})),
    "completed_sessions": MetricSpec("count", frozenset({"已完成课次数"})),
    "confirmed_distance": MetricSpec("m", frozenset({"已确认实跑距离"})),
    "sleep_score": MetricSpec("score", frozenset({"睡眠评分"})),
    "sleep_deep": MetricSpec("s", frozenset({"深睡时长"})),
    "sleep_light": MetricSpec("s", frozenset({"浅睡时长"})),
    "sleep_rem": MetricSpec("s", frozenset({"rem睡眠时长"})),
    "sleep_awake": MetricSpec("s", frozenset({"清醒时长"})),
    "resting_hr": MetricSpec("bpm", frozenset({"静息心率"})),
    "body_battery_level": MetricSpec("score", frozenset({"bodybattery电量"})),
    "body_battery_charged": MetricSpec("score", frozenset({"bodybattery充能"})),
    "body_battery_drained": MetricSpec("score", frozenset({"bodybattery消耗"})),
    "garmin_atl": MetricSpec("garmin_load_scale", frozenset({"garmin急性负荷"})),
    "garmin_ctl": MetricSpec("garmin_load_scale", frozenset({"garmin慢性负荷"})),
    "plan_distance": MetricSpec("m", frozenset({"计划距离"})),
    "plan_duration": MetricSpec("s", frozenset({"计划时长"})),
    "plan_pace": MetricSpec("s_per_km", frozenset({"计划配速"})),
    "avg_cadence": MetricSpec("spm", frozenset({"平均步频"})),
    "vendor_sleep_duration": MetricSpec("s", frozenset({"主睡眠时长"})),
    "vendor_sleep_hrv": MetricSpec("ms", frozenset({"夜间hrv"})),
    "device_lthr": MetricSpec("bpm", frozenset({"设备估计乳酸阈心率"})),
    "device_lt_pace": MetricSpec("s_per_km", frozenset({"设备估计乳酸阈配速"})),
    "training_load": MetricSpec("au", frozenset({"训练负荷"})),
    "garmin_activity_training_load": MetricSpec("au", frozenset({"garmin训练负荷"})),
    "coros_activity_training_load": MetricSpec("au", frozenset({"coros训练负荷"})),
    "activity_count": MetricSpec("count", frozenset({"跑步次数", "训练次数", "活动次数", "运动次数", "次数"})),
    "query_total": MetricSpec("count", frozenset({"记录总数", "匹配条数", "总条数", "结果总数"})),
    "items_total": MetricSpec("count", frozenset({"返回条数", "结果条数"})),
    "page_item_count": MetricSpec("count", frozenset({"本页条数", "分页条数"})),
    "sample_size": MetricSpec("count", frozenset({"样本量", "样本数", "统计条数"})),
    "page_number": MetricSpec("count", frozenset({"页码", "当前页码"})),
    "page_size": MetricSpec("count", frozenset({"每页条数", "页大小", "分页大小"})),
    "record_id": MetricSpec("count", frozenset({"记录编号", "记录id", "活动编号", "活动id"})),
    "lap_index": MetricSpec("count", frozenset({"圈序号", "分段序号"})),
    "hr_valid_count": MetricSpec("count", frozenset({"有效心率样本数", "心率有效条数"})),
    "pace_valid_count": MetricSpec("count", frozenset({"有效配速样本数", "配速有效条数"})),
    "moving_duration_count": MetricSpec("count", frozenset({"使用移动时长的活动数"})),
    "fallback_count": MetricSpec("count", frozenset({"时长回退活动数"})),
    "total_distance": MetricSpec("m", frozenset({"总距离", "合计距离", "总里程", "累计距离"})),
    "activity_distance": MetricSpec("m", frozenset({"本次活动距离", "单次距离", "最近一次距离", "活动距离", "距离"})),
    "lap_distance": MetricSpec("m", frozenset({"单圈距离", "分段距离", "圈距离"})),
    "elevation_gain": MetricSpec("m", frozenset({"累计爬升", "爬升", "爬升高度"})),
    "elevation_loss": MetricSpec("m", frozenset({"累计下降", "下降", "下降高度"})),
    "total_duration": MetricSpec("s", frozenset({"总时长", "合计时长", "总时间", "累计时长"})),
    "moving_duration": MetricSpec("s", frozenset({"移动时长", "移动时间", "运动时长"})),
    "activity_duration": MetricSpec("s", frozenset({"本次活动时长", "单次时长", "活动时长", "时长"})),
    "total_elapsed": MetricSpec("s", frozenset({"经过时长", "总经过时长", "总耗时"})),
    "lap_duration": MetricSpec("s", frozenset({"单圈时长", "分段时长"})),
    "hr_duration": MetricSpec("s", frozenset({"心率统计时长"})),
    "avg_pace": MetricSpec("s_per_km", frozenset({"平均配速", "配速"})),
    "best_pace": MetricSpec("s_per_km", frozenset({"最佳配速", "最快配速", "最好配速"})),
    "lap_avg_pace": MetricSpec("s_per_km", frozenset({"单圈平均配速", "分段平均配速"})),
    "avg_hr": MetricSpec("bpm", frozenset({"平均心率", "心率均值"})),
    "max_hr": MetricSpec("bpm", frozenset({"最大心率", "最高心率", "峰值心率"})),
    "lap_avg_hr": MetricSpec("bpm", frozenset({"单圈平均心率", "分段平均心率"})),
    "lap_max_hr": MetricSpec("bpm", frozenset({"单圈最大心率", "分段最大心率"})),
    "activity_distance_km": MetricSpec("km", frozenset({"本次活动距离", "单次距离", "最近一次距离", "活动距离", "距离"})),
}

#: 字段名 → 指标语义（容器无关的稳定字段）。
FIELD_METRICS: dict[str, str] = {
    "activity_count": "activity_count",
    "total": "query_total",
    "items_total": "items_total",
    "page": "page_number",
    "page_size": "page_size",
    "limit": "page_size",
    "id": "record_id",
    "sample_size": "sample_size",
    "lap_index": "lap_index",
    "distance_m": "activity_distance",
    "distance_km": "activity_distance_km",
    "duration_s": "activity_duration",
    "moving_duration_s": "moving_duration",
    "total_distance_m": "total_distance",
    "total_duration_s": "total_duration",
    "total_elapsed_s": "total_elapsed",
    "avg_pace_s_per_km": "avg_pace",
    "best_pace_s_per_km": "best_pace",
    "avg_hr": "avg_hr",
    "avg_hr_exact": "avg_hr",
    "avg_cadence_spm": "avg_cadence",
    "max_hr": "max_hr",
    "elevation_gain_m": "elevation_gain",
    "elevation_loss_m": "elevation_loss",
    "hr_valid_count": "hr_valid_count",
    "pace_valid_count": "pace_valid_count",
    "duration_used_moving_count": "moving_duration_count",
    "duration_fallback_count": "fallback_count",
    "hr_valid_duration_s": "hr_duration",
}

#: 位置敏感的覆盖：同名字段在不同容器里语义不同（优先级高于 FIELD_METRICS）。
#: 例：``data.meta.sample_size`` 是"本页返回条数"，而 ``data.sample_size`` 是"区间活动条数"；
#: ``data.laps[].distance_m`` 是单圈距离，``data.items[].distance_m`` 是单次活动距离。
PATH_METRICS: dict[str, str] = {
    "meta.sample_size": "page_item_count",
    "laps[].distance_m": "lap_distance",
    "laps[].duration_s": "lap_duration",
    "laps[].avg_pace_s_per_km": "lap_avg_pace",
    "laps[].avg_hr": "lap_avg_hr",
    "laps[].max_hr": "lap_max_hr",
    "laps[].lap_index": "lap_index",
}

#: 兼容旧接口：字段 → 真实单位（由指标语义派生，保证单一事实来源）。
FIELD_UNITS: dict[str, str] = {
    field_name: METRICS[metric].unit
    for field_name, metric in FIELD_METRICS.items()
}

# 单位比较的绝对容差；仅用于吸收浮点误差和已定义的展示精度。
UNIT_TOLERANCE = {
    "count": 1e-9,
    "m": 0.5,
    "km": 0.005,
    "s": 0.5,
    "hms": 0.5,
    "pace": 0.005,
    "bpm": 0.5,
    "au": 0.005,
    "pct": 0.005,
    "ms": 0.005,
    "score": 0.005,
    "spm": 0.005,
    "garmin_load_scale": 0.005,
}

_ACTIVITY_LOAD_METRICS = {
    "garmin_mcp": "garmin_activity_training_load",
    "coros_mcp": "coros_activity_training_load",
}

_PROFESSIONAL_METRICS = {
    "vendor_health": {
        "observations[].sleep_score": "sleep_score",
        "observations[].sleep_deep_s": "sleep_deep",
        "observations[].sleep_shallow_s": "sleep_light",
        "observations[].sleep_rem_s": "sleep_rem",
        "observations[].sleep_awake_s": "sleep_awake",
        "observations[].resting_hr": "resting_hr",
        "body_battery[].level": "body_battery_level",
        "body_battery[].charged": "body_battery_charged",
        "body_battery[].drained": "body_battery_drained",
        "observations[].sleep_total_s": "vendor_sleep_duration",
        "observations[].hrv_nightly_ms": "vendor_sleep_hrv",
        "observations[].hrv_rmssd_ms": "vendor_sleep_hrv",
        "threshold_hr[].bpm": "device_lthr",
        "threshold_pace[].s_per_km": "device_lt_pace",
    },
    "training_context": {
        "trimp.summary.total_load_au": "training_load",
        "trimp.summary.activity_count": "activity_count",
        "trimp.weeks[].load_au": "training_load",
        "garmin_load.items[].acute_load": "garmin_atl",
        "garmin_load.items[].chronic_load": "garmin_ctl",
        "plan.items[].target_distance_m": "plan_distance",
        "plan.items[].target_duration_s": "plan_duration",
        "plan.items[].target_pace_s_per_km": "plan_pace",
        "plan.week_progress.completed_sessions": "completed_sessions",
        "plan.week_progress.confirmed_running_distance_m": "confirmed_distance",
    },
    "activity_stream": {},
    "plan_progress": {
        "completed_sessions": "completed_sessions",
        "confirmed_running_distance_m": "confirmed_distance",
    },
    "personal_best": {
        "items[].distance_m": "target_distance",
        "items[].best.time_s": "pb_measured_time",
        "items[].best_estimate.time_s": "pb_estimated_time",
    },
    "training_load": {
        "summary.total_load_au": "training_load",
        "weeks[].load_au": "training_load",
        "summary.activity_count": "activity_count",
        "weeks[].activity_count": "activity_count",
    },
    "performance": {
        "targets[].distance_m": "target_distance",
        "targets[].actual.time_s": "performance_actual",
        "targets[].prediction.time_s": "performance_prediction",
        "targets[].prediction.lower_s": "prediction_lower",
        "targets[].prediction.upper_s": "prediction_upper",
        "current_ability.equivalent_5k_s": "ability_equivalent",
        "prior_ability.equivalent_5k_s": "ability_equivalent",
        "all_time_ability.equivalent_5k_s": "ability_equivalent",
        "change.recent_vs_prior_pct": "performance_change",
    },
}
_VISIBLE_QUALIFIERS = {
    "garmin_activity_training_load": "Garmin 训练负荷 ",
    "coros_activity_training_load": "COROS 训练负荷 ",
    "pb_measured_time": "实测训练记录 ",
    "pb_estimated_time": "均速折算 ",
    "performance_actual": "实测训练记录 ",
    "performance_prediction": "预测 ",
    "prediction_lower": "预测区间下界 ",
    "prediction_upper": "预测区间上界 ",
    "ability_equivalent": "五公里等效 ",
    "performance_change": "近期能力变化 ",
}
_PATH_SEGMENT = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\[[0-9]+\])*$")
_NUMBER_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_CHINESE_NUMBER_WITH_UNIT_RE = re.compile(
    r"(?:[二三四五六七八九十百千万亿两]|[一][零一二三四五六七八九十百千万亿两])"
    r"+\s*(?:次|公里|千米|米|秒|分钟|分|时|小时|天|周|月|年|bpm|km|m|s)"
)
#: 正文数字门禁的类别白名单：Nd=十进制数字（含阿拉伯-印度/天城文/全角），
#: No=上标/分数等「其他数字」，Nl=罗马数字等「字母数字」。
_NUMBER_CATEGORIES = frozenset({"Nd", "No", "Nl"})
#: 指标语义声明字段（模型内部协议字段；不进公开响应结构）。
SOURCE_METRIC_FIELD = "source_metric"



class VerificationFormatError(ValueError):
    """模型最终回答不是约定的结构化格式。"""


@dataclass(frozen=True, slots=True)
class ToolEvidence:
    """本轮实际执行的工具结果；只保留校验所需的结构化数据。"""

    name: str
    arguments: dict[str, Any]
    call_id: str
    payload: Any


@dataclass(frozen=True, slots=True)
class VerificationItem:
    figure_id: str
    label: str
    status: str  # verified / unverified
    reason: str | None = None
    display: str | None = None


@dataclass(frozen=True, slots=True)
class VerificationResult:
    status: str  # verified / partial / failed / not_applicable
    figures_total: int = 0
    figures_verified: int = 0
    figures_unverified: int = 0
    items: list[VerificationItem] = field(default_factory=list)
    message: str | None = None


@dataclass(frozen=True, slots=True)
class _Figure:
    figure_id: str
    label: str
    value: float
    unit: str
    source_tool: str
    source_path: str
    source_unit: str
    source_metric: str
    parse_error: str | None = None


def _strip_code_fence(text: str) -> str:
    cleaned = text.strip()
    if not cleaned.startswith("```"):
        return cleaned
    lines = cleaned.splitlines()
    if len(lines) >= 2 and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _coerce_number(value: Any) -> float | None:
    """把来源/声明值收敛成有限浮点数；任何异常类型或溢出都按"不可用"拒绝。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            number = float(value)
        elif isinstance(value, str) and _NUMBER_RE.fullmatch(value.strip()):
            number = float(value.strip())
        else:
            return None
    except (OverflowError, ValueError, TypeError):  # 超大整数 / 非法字面量统一拒绝
        return None
    return number if math.isfinite(number) else None


def _parse_figure(raw: Any, index: int) -> _Figure:
    if not isinstance(raw, dict):
        return _Figure(f"figure-{index + 1}", "未命名数值", 0.0, "", "", "", "", "", "figure 不是对象")

    figure_id = str(raw.get("id") or raw.get("figure_id") or f"figure-{index + 1}").strip()
    label = str(raw.get("label") or "未命名数值").strip()
    number = _coerce_number(raw.get("value"))
    unit = str(raw.get("unit") or "").strip()
    source_tool = str(raw.get("source_tool") or "").strip()
    source_path = str(raw.get("source_path") or "").strip()
    source_unit = str(raw.get("source_unit") or "").strip()
    source_metric = str(raw.get(SOURCE_METRIC_FIELD) or "").strip()

    parse_error: str | None = None
    if not figure_id:
        parse_error = "figure id 为空"
    elif number is None:
        parse_error = "value 不是有限数值"
    elif not unit or not source_tool or not source_path or not source_unit:
        parse_error = "figure 缺少 unit/source_tool/source_path/source_unit"
    elif not source_metric:
        parse_error = "figure 缺少 source_metric（指标语义声明）"

    return _Figure(
        figure_id=figure_id or f"figure-{index + 1}",
        label=label or "未命名数值",
        value=number if number is not None else 0.0,
        unit=unit,
        source_tool=source_tool,
        source_path=source_path,
        source_unit=source_unit,
        source_metric=source_metric,
        parse_error=parse_error,
    )


def _parse_answer(content: str) -> tuple[list[dict[str, Any]], list[_Figure]]:
    text = _strip_code_fence(content)
    try:
        payload = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise VerificationFormatError("最终回答不是合法 JSON") from exc
    if not isinstance(payload, dict):
        raise VerificationFormatError("最终回答必须是 JSON object")

    segments = payload.get("segments")
    figures = payload.get("figures")
    if not isinstance(segments, list) or not isinstance(figures, list):
        raise VerificationFormatError("最终回答必须包含 segments 和 figures 数组")
    if not segments:
        raise VerificationFormatError("最终回答没有 segments")

    parsed_segments: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        if not isinstance(segment, dict):
            raise VerificationFormatError(f"segments[{index}] 不是对象")
        kind = segment.get("type")
        if kind == "text":
            text_value = segment.get("text")
            if not isinstance(text_value, str):
                raise VerificationFormatError(f"segments[{index}].text 必须是字符串")
            parsed_segments.append({"type": "text", "text": text_value})
        elif kind == "figure":
            figure_id = segment.get("figure_id")
            if not isinstance(figure_id, str) or not figure_id.strip():
                raise VerificationFormatError(f"segments[{index}].figure_id 无效")
            parsed_segments.append({"type": "figure", "figure_id": figure_id.strip()})
        else:
            raise VerificationFormatError(f"segments[{index}].type 必须是 text 或 figure")

    parsed_figures = [_parse_figure(raw, index) for index, raw in enumerate(figures)]
    ids = [figure.figure_id for figure in parsed_figures]
    if len(ids) != len(set(ids)):
        raise VerificationFormatError("figures id 重复")

    return parsed_segments, parsed_figures


def _parse_path(path: str) -> tuple[str, list[tuple[str, int | None]]] | None:
    """只接受 data.foo 或 data.items[0].bar 形态，不接受表达式。"""
    if not path.startswith("data."):
        return None
    raw_parts = path.split(".")
    if not raw_parts or raw_parts[0] != "data" or len(raw_parts) < 2:
        return None
    parsed: list[tuple[str, int | None]] = []
    for raw in raw_parts[1:]:
        if not _PATH_SEGMENT.fullmatch(raw) or "__" in raw:
            return None
        match = re.fullmatch(r"([A-Za-z][A-Za-z0-9_]*)(?:\[([0-9]+)\])?", raw)
        if match is None:
            return None
        key, index = match.group(1), match.group(2)
        if key.startswith("_"):
            return None
        parsed.append((key, int(index) if index is not None else None))
    return "data", parsed


def _resolve_path(payload: Any, path: str) -> Any:
    parsed = _parse_path(path)
    if parsed is None:
        raise KeyError("source_path 不是允许的安全路径")
    current = payload
    if not isinstance(current, dict) or "data" not in current:
        raise KeyError("工具结果没有 data")
    current = current["data"]
    for key, index in parsed[1]:
        if not isinstance(current, dict) or key not in current:
            raise KeyError(f"source_path 字段不存在: {key}")
        current = current[key]
        if index is not None:
            if not isinstance(current, list) or index >= len(current):
                raise KeyError(f"source_path 索引越界: {key}[{index}]")
            current = current[index]
    return current


def _field_unit(path: str) -> str | None:
    """兼容旧接口：由指标语义派生字段单位；未登记字段返回 None（fail-closed）。"""
    metric = metric_for_path(path)
    return METRICS[metric].unit if metric is not None else None


def _normalize_label(label: str) -> str:
    """label 规范化：去掉所有空白并 casefold，用于**精确**白名单比对（不做模糊匹配）。"""
    return "".join(str(label).split()).casefold()


def _path_key(path: str) -> str | None:
    """把 ``data.items[0].id`` 规整成 ``items[].id``；非法路径返回 None。"""
    parsed = _parse_path(path)
    if parsed is None:
        return None
    parts: list[str] = []
    for key, index in parsed[1]:
        parts.append(f"{key}[]" if index is not None else key)
    return ".".join(parts)


def metric_for_path(path: str) -> str | None:
    """由后端独立推导 ``source_path`` 的指标语义（不采信模型声明）。

    先匹配位置敏感覆盖（同名字段在不同容器里语义不同），再回落到容器无关字段表；
    都没有登记 → None（未知字段一律 fail-closed）。
    """
    key = _path_key(path)
    if key is None:
        return None
    scoped = PATH_METRICS.get(key)
    if scoped is not None:
        return scoped
    last = key.rsplit(".", 1)[-1]
    return FIELD_METRICS.get(last)


def _close_enough(actual: float, declared: float, unit: str) -> bool:
    return math.isclose(actual, declared, rel_tol=0.0, abs_tol=UNIT_TOLERANCE.get(unit, 0.0))


def _format_value(value: float, unit: str) -> str:
    if unit == "count":
        return f"{int(round(value))} 次"
    if unit == "m":
        return f"{value:.0f} m"
    if unit == "km":
        return f"{value:.2f} km"
    if unit == "s":
        return f"{value:.0f} 秒"
    if unit == "hms":
        total = int(round(value))
        hours, remainder = divmod(total, 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"
    if unit == "pace":
        total = int(round(value))
        minutes, seconds = divmod(total, 60)
        return f"{minutes}:{seconds:02d}/km"
    if unit == "bpm":
        return f"{int(round(value))} bpm"
    if unit == "score":
        return f"{value:g} 分"
    if unit == "spm":
        return f"{value:g} 步/分钟"
    if unit == "ms":
        return f"{value:g} ms"
    if unit in {"au", "pct"}:
        return f"{value:g}{' AU' if unit == 'au' else '%'}"
    return f"{value:g}"


def _verify_figure(figure: _Figure, evidence: list[ToolEvidence]) -> VerificationItem:
    if figure.parse_error:
        return VerificationItem(figure.figure_id, figure.label, "unverified", figure.parse_error)
    if figure.unit not in ALLOWED_UNITS:
        return VerificationItem(figure.figure_id, figure.label, "unverified", "不在允许的展示单位中")
    if figure.source_unit not in ALLOWED_SOURCE_UNITS:
        return VerificationItem(figure.figure_id, figure.label, "unverified", "不在允许的来源单位中")

    matching_tools = [item for item in evidence if item.name == figure.source_tool]
    if not matching_tools:
        return VerificationItem(figure.figure_id, figure.label, "unverified", "来源工具未在本轮执行")

    # 指标语义：由后端按 source_path 独立推导，模型只能"声明一致"，不能"定义"。
    professional = _PROFESSIONAL_METRICS.get(figure.source_tool)
    key = _path_key(figure.source_path)
    metric = professional.get(key) if professional is not None else metric_for_path(figure.source_path)
    if figure.source_tool == "activity_detail" and key == "training_load":
        metrics = set()
        for item in matching_tools:
            data = item.payload.get("data")
            source = data.get("training_load_source") if isinstance(data, dict) else None
            metrics.add(_ACTIVITY_LOAD_METRICS.get(source) if isinstance(source, str) else None)
        metric = metrics.pop() if len(metrics) == 1 else None
    if metric is None:
        return VerificationItem(
            figure.figure_id, figure.label, "unverified",
            "source_path 字段未登记指标语义（未知字段不允许作为可核验数值）",
        )
    spec = METRICS.get(metric)
    if spec is None:  # pragma: no cover - 白名单自洽性防御
        return VerificationItem(figure.figure_id, figure.label, "unverified", "指标语义未登记单位")
    if figure.source_metric != metric:
        return VerificationItem(
            figure.figure_id, figure.label, "unverified",
            "声明的 source_metric 与 source_path 的实际语义不一致",
        )
    if _normalize_label(figure.label) not in spec.labels:
        return VerificationItem(
            figure.figure_id, figure.label, "unverified",
            "label 不是该指标允许的展示名称",
        )
    if spec.unit != figure.source_unit:
        return VerificationItem(
            figure.figure_id, figure.label, "unverified",
            "声明的来源单位与字段实际单位不一致",
        )

    factor = UNIT_FACTORS.get((figure.source_unit, figure.unit))
    if factor is None:
        return VerificationItem(figure.figure_id, figure.label, "unverified", "不允许的单位换算")

    resolved: list[float] = []
    qualifiers: set[str] = set()
    dates: set[str] = set()
    for tool in matching_tools:
        try:
            raw_value = _resolve_path(tool.payload, figure.source_path)
        except (KeyError, TypeError, IndexError):
            continue
        number = _coerce_number(raw_value)
        if number is None:
            continue
        resolved.append(number)
        parent_path = figure.source_path.rsplit(".", 1)[0]
        parent = tool.payload["data"] if parent_path == "data" else _resolve_path(tool.payload, parent_path)
        if figure.source_tool in {"vendor_health", "training_context"} and parent.get("local_date"):
            dates.add(parent["local_date"])
        if figure.source_tool == "vendor_health":
            vendor = {"garmin_mcp": "Garmin", "coros_mcp": "COROS", "garmin": "Garmin", "coros": "COROS"}.get(
                parent.get("source_type"),
            )
            if vendor is None:
                return VerificationItem(figure.figure_id, figure.label, "unverified", "缺少厂商来源")
            qualifiers.add(vendor + (" 设备估计 " if metric.startswith("device_") else " "))
        if metric in {"garmin_atl", "garmin_ctl"}:
            if parent.get("source_type") != "garmin_mcp":
                return VerificationItem(figure.figure_id, figure.label, "unverified", "缺少 Garmin 来源")
            qualifiers.add("Garmin weekly load ")
        if metric == "training_load":
            qualifier = (
                "含近似的负荷 " if parent.get("avg_estimate_count") or parent.get("approximate_count")
                else "已计算负荷 "
            )
            if parent.get("uncomputable_count"):
                qualifier = "部分活动可计算，" + qualifier
            qualifiers.add(qualifier)

    if not resolved:
        return VerificationItem(figure.figure_id, figure.label, "unverified", "工具结果中不存在该字段或结果为空")

    # 同一工具被调用多次时，同一路径出现不同值视为冲突；相同值可合并。
    first = resolved[0]
    if any(not math.isclose(value, first, rel_tol=0.0, abs_tol=0.0) for value in resolved[1:]):
        return VerificationItem(figure.figure_id, figure.label, "unverified", "多个工具结果之间存在冲突")

    if len(dates) > 1:
        return VerificationItem(figure.figure_id, figure.label, "unverified", "多个工具结果的日期不一致")
    if figure.source_tool == "vendor_health" and len(qualifiers) != 1:
        return VerificationItem(figure.figure_id, figure.label, "unverified", "厂商来源不一致")
    actual_display_value = first * factor
    if not _close_enough(actual_display_value, figure.value, figure.unit):
        return VerificationItem(
            figure.figure_id,
            figure.label,
            "unverified",
            "声明的 value 与工具结果不一致或精度不符合规则",
        )
    return VerificationItem(
        figure.figure_id,
        figure.label,
        "verified",
        None,
        (next(iter(qualifiers)) if len(qualifiers) == 1 else
         "计算口径不一致的负荷 " if qualifiers else _VISIBLE_QUALIFIERS.get(metric, ""))
        + _format_value(actual_display_value, figure.unit)
        + (f"（{next(iter(dates))}）" if dates else ""),
    )


def _text_has_number(text: str) -> bool:
    """正文数字门禁：覆盖全部 Unicode 数字类别（Nd/No/Nl），再叠加中文数量词。

    口径：只要字符属于 Unicode 数字类别（含 ASCII、全角、阿拉伯-印度、天城文、上标、
    分数、罗马数字等）就判为"正文携带未登记数字"。因此字母数字标识符（如 ``Z2``、
    ``T10``）也会被拒绝——这是刻意的保守口径，模型应改用文字表达，不得放宽。
    """
    for char in text:
        if unicodedata.category(char) in _NUMBER_CATEGORIES:
            return True
    return bool(_CHINESE_NUMBER_WITH_UNIT_RE.search(text))


def verify_final_answer(content: str, evidence: list[ToolEvidence]) -> tuple[str, VerificationResult]:
    """把模型最终回答转换为后端可展示文本，并返回逐项核验状态。"""
    try:
        segments, figures = _parse_answer(content)
    except VerificationFormatError as exc:
        return (
            "回答未通过数值核验，未生成确定结论。",
            VerificationResult("failed", message=str(exc)),
        )

    # 正文中的任何数字都必须通过 figure 占位符进入；文本直出数字一律拒绝。
    for segment in segments:
        if segment["type"] == "text" and _text_has_number(segment["text"]):
            return (
                "回答未通过数值核验，未生成确定结论。",
                VerificationResult("failed", message="正文包含未登记的数值，已拒绝展示"),
            )

    items: list[VerificationItem] = []
    by_id: dict[str, VerificationItem] = {}
    for figure in figures:
        item = _verify_figure(figure, evidence)
        items.append(item)
        by_id[figure.figure_id] = item

    # 正文引用了未声明的 figure，也必须成为未验证项，不能当作“没有数值”放行。
    unknown_ids: list[str] = []
    for segment in segments:
        figure_id = segment.get("figure_id")
        if segment["type"] == "figure" and figure_id not in by_id and figure_id not in unknown_ids:
            unknown_ids.append(figure_id)
    for figure_id in unknown_ids:
        item = VerificationItem(figure_id, "未登记数值", "unverified", "figure 未在 figures 中登记")
        items.append(item)
        by_id[figure_id] = item

    rendered: list[str] = []
    for segment in segments:
        if segment["type"] == "text":
            rendered.append(segment["text"])
        else:
            item = by_id.get(segment["figure_id"])
            if item is None:
                rendered.append("（该数值未登记）")
            elif item.status == "verified" and item.display:
                rendered.append(item.display)
            else:
                rendered.append("（该数值未通过核验）")

    answer = "".join(rendered).strip()
    verified = sum(item.status == "verified" for item in items)
    unverified = len(items) - verified

    if not figures and not unknown_ids:
        return answer or "回答未包含数值声明。", VerificationResult(
            "not_applicable", message="未包含数值声明"
        )
    if verified == 0:
        return (
            "回答中的数值均未通过核验，未生成确定结论。",
            VerificationResult(
                "failed",
                figures_total=len(items),
                figures_verified=0,
                figures_unverified=unverified,
                items=items,
                message="全部数值均未通过核验",
            ),
        )
    if unverified:
        return (
            answer or "部分数值未通过核验。",
            VerificationResult(
                "partial",
                figures_total=len(items),
                figures_verified=verified,
                figures_unverified=unverified,
                items=items,
                message="部分数值未通过核验，已在回答中明确标注",
            ),
        )
    return (
        answer,
        VerificationResult(
            "verified",
            figures_total=len(items),
            figures_verified=verified,
            figures_unverified=0,
            items=items,
        ),
    )


__all__ = [
    "ALLOWED_SOURCE_UNITS",
    "ALLOWED_UNITS",
    "FIELD_METRICS",
    "FIELD_UNITS",
    "METRICS",
    "PATH_METRICS",
    "SOURCE_METRIC_FIELD",
    "ToolEvidence",
    "UNIT_FACTORS",
    "UNIT_TOLERANCE",
    "MetricSpec",
    "VerificationFormatError",
    "VerificationItem",
    "VerificationResult",
    "metric_for_path",
    "verify_final_answer",
]
