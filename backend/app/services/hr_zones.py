"""心率区间计算：默认按心率储备（HRR / Karvonen 法），不做最大心率百分比回退。

口径（工作包 B §5）：
- 目标心率 = HRrest + HRR × 强度，HRR = HRmax − HRrest；
- 五区间强度百分比沿用既有切分点（50/60/70/80/90/100%），只把计算基准由
  「最大心率 × 百分比」换成「HRR × 百分比」；
- 百分比只在本模块的 ``HRR_INTENSITY_BANDS`` 一处定义，其它模块不得各自硬编码；
- 内部保留未舍入边界用于区间归类，展示边界再统一按十进制四舍五入取整；
- 缺失 HRmax 或 HRrest、或 HRmax ≤ HRrest 时标记为不可计算并说明缺哪一项，
  绝不回退到最大心率百分比、也绝不用年龄公式推算最大心率；
- 乳酸阈心率 ``hr_lthr`` 是独立指标：默认 HRR 区间不使用它，LTHR 模型与
  乳酸阈分析保持独立（见 ``threshold_analysis``）。
- 历史值 ``percent_max`` 是旧的计算基准，读取时按 HRR 解释（同一套百分比），
  不再以最大心率为基准计算。

边界归属：Z1–Z4 为 [下界, 上界)，Z5 为 [下界, +∞)（超过 HRmax 仍归 Z5），
低于 Z1 下界的心率不归入任何区间。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

HR_ZONES = ("Z1", "Z2", "Z3", "Z4", "Z5")

# 唯一的区间强度配置：五区间的 (下界, 上界) 强度比例，顺序对应 Z1…Z5。
HRR_INTENSITY_BANDS: tuple[tuple[float, float], ...] = (
    (0.50, 0.60),
    (0.60, 0.70),
    (0.70, 0.80),
    (0.80, 0.90),
    (0.90, 1.00),
)
LTHR_INTENSITY_BANDS: tuple[tuple[float, float], ...] = (
    (0.65, 0.80),
    (0.80, 0.89),
    (0.89, 0.94),
    (0.94, 1.00),
    (1.00, 1.06),
)

DEFAULT_HR_ZONE_MODEL = "karvonen"
# 旧口径映射：percent_max 曾经是默认值，产品已改为 HRR 基准，读取时按 HRR 计算。
LEGACY_ZONE_MODELS = {"percent_max": DEFAULT_HR_ZONE_MODEL}
SUPPORTED_ZONE_MODELS = ("karvonen", "lthr", "manual")


def zone_model(profile: Any) -> str:
    """档案实际生效的区间模型；旧值按 HRR 解释，未知值按默认 HRR 解释。"""
    stored = (getattr(profile, "hr_zone_model", None) or "").strip() if profile is not None else ""
    model = LEGACY_ZONE_MODELS.get(stored, stored)
    return model if model in SUPPORTED_ZONE_MODELS else DEFAULT_HR_ZONE_MODEL


def _positive_int(value: Any) -> int | None:
    return value if type(value) is int and value > 0 else None


def can_compute_hr_zones(profile: Any) -> bool:
    """是否具备区间计算前置条件（缺失时返回 False，调用方给 409 + 原因）。"""
    if profile is None:
        return False
    model = zone_model(profile)
    if model == "manual":
        return bool(getattr(profile, "hr_zones", None) or getattr(profile, "hr_zones_json", None))
    if model == "lthr":
        return _positive_int(getattr(profile, "hr_lthr", None)) is not None
    hr_max = _positive_int(getattr(profile, "hr_max", None))
    hr_rest = _positive_int(getattr(profile, "hr_rest", None))
    return hr_max is not None and hr_rest is not None and hr_max > hr_rest


def missing_baseline_reason(profile: Any) -> str:
    """指出具体缺失项；不使用任何默认值替用户补参数。"""
    if profile is None:
        return "尚未创建身体指标档案"
    model = zone_model(profile)
    if model == "manual":
        return "尚未配置自定义心率区间边界"
    if model == "lthr":
        if _positive_int(getattr(profile, "hr_lthr", None)) is None:
            return "缺少乳酸阈心率 hr_lthr，请先在系统设置→身体指标中填写"
        return "心率区间基线不完整"
    hr_max = _positive_int(getattr(profile, "hr_max", None))
    hr_rest = _positive_int(getattr(profile, "hr_rest", None))
    if hr_max is None:
        return "缺少最大心率 hr_max，请先在系统设置→身体指标中填写（不会按年龄推算）"
    if hr_rest is None:
        return "缺少静息心率 hr_rest，心率储备区间无法计算，请在身体指标中补充"
    if hr_max <= hr_rest:
        return "最大心率必须大于静息心率，请核对身体指标中的 hr_max 与 hr_rest"
    return "心率区间基线不完整"


def _round_display(value: float) -> int:
    """展示用十进制四舍五入（half-up），与后端其它展示精度口径一致。"""
    return int(Decimal(repr(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _manual_zones(profile: Any) -> list[dict[str, Any]]:
    custom = getattr(profile, "hr_zones", None) or getattr(profile, "hr_zones_json", None)
    zones: list[dict[str, Any]] = []
    for item in custom or []:
        if isinstance(item, dict):
            zone, lower, upper = item.get("zone"), item.get("lower_bpm", 0), item.get("upper_bpm", 0)
        else:
            zone = getattr(item, "zone", None)
            lower, upper = getattr(item, "lower_bpm", 0), getattr(item, "upper_bpm", 0)
        zones.append({
            "zone": zone,
            "lower_bpm": int(lower),
            "upper_bpm": int(upper),
            "lower_bpm_exact": float(lower),
            "upper_bpm_exact": float(upper),
        })
    return zones


def _boundaries(profile: Any, model: str) -> list[float]:
    if model == "lthr":
        lthr = _positive_int(getattr(profile, "hr_lthr", None))
        if lthr is None:
            raise ValueError(missing_baseline_reason(profile))
        return [lthr * band[0] for band in LTHR_INTENSITY_BANDS] + [lthr * LTHR_INTENSITY_BANDS[-1][1]]
    hr_max = _positive_int(getattr(profile, "hr_max", None))
    hr_rest = _positive_int(getattr(profile, "hr_rest", None))
    if hr_max is None or hr_rest is None or hr_max <= hr_rest:
        raise ValueError(missing_baseline_reason(profile))
    reserve = hr_max - hr_rest
    # 未舍入边界：区间归类使用这些值，展示时才取整。
    return [hr_rest + reserve * band[0] for band in HRR_INTENSITY_BANDS] + [
        hr_rest + reserve * HRR_INTENSITY_BANDS[-1][1]
    ]


def compute_hr_zones(profile: Any) -> list[dict[str, Any]]:
    """返回 5 个区间的边界；不具备条件时抛 ValueError（附带缺失项说明）。

    每个区间同时给出展示边界（``lower_bpm``/``upper_bpm``，int）与未舍入边界
    （``lower_bpm_exact``/``upper_bpm_exact``，float）。同一用户、同一参数下，
    活动详情、训练分析与 Agent 工具使用同一份结果。
    """
    if not can_compute_hr_zones(profile):
        raise ValueError(missing_baseline_reason(profile))
    model = zone_model(profile)
    if model == "manual":
        return _manual_zones(profile)

    boundaries = _boundaries(profile, model)
    display = [_round_display(value) for value in boundaries]
    return [
        {
            "zone": zone,
            "lower_bpm": display[index],
            "upper_bpm": display[index + 1],
            "lower_bpm_exact": boundaries[index],
            "upper_bpm_exact": boundaries[index + 1],
            "model": model,
        }
        for index, zone in enumerate(HR_ZONES)
    ]


def display_zones(zones: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """契约投影：只保留对外展示字段（整数 bpm），未舍入边界仅用于内部归类。"""
    return [
        {"zone": zone["zone"], "lower_bpm": zone["lower_bpm"], "upper_bpm": zone["upper_bpm"]}
        for zone in zones
    ]


def _bounds(zone: dict[str, Any]) -> tuple[float, float]:
    lower = zone.get("lower_bpm_exact")
    upper = zone.get("upper_bpm_exact")
    if isinstance(lower, (int, float)) and isinstance(upper, (int, float)):
        return float(lower), float(upper)
    return float(zone.get("lower_bpm", 0)), float(zone.get("upper_bpm", 0))


def zone_of(bpm: float, zones: list[dict[str, Any]]) -> str | None:
    """按未舍入边界归类：[下界, 上界)；超过最上界的仍归 Z5，低于 Z1 下界返回 None。"""
    if not zones:
        return None
    for zone in zones:
        lower, upper = _bounds(zone)
        if lower <= bpm < upper:
            return zone["zone"]
    last_lower, _ = _bounds(zones[-1])
    if bpm >= last_lower:
        return zones[-1]["zone"]
    return None
