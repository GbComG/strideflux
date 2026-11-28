"""心率区间计算（D-18）：仅为分析提供纯函数，Phase 1 不接业务页面。

区间模型：
- percent_max：占最大心率百分比（Z1 50–60%、Z2 60–70%、Z3 70–80%、Z4 80–90%、Z5 90–100%）
- karvonen：储备心率法（(HRmax−HRrest)×% + HRrest）
- lthr：以乳酸阈心率百分比划分
- manual：使用 user_profiles.hr_zones_json 自定义边界
"""

from __future__ import annotations

from typing import Any

HR_ZONES = ("Z1", "Z2", "Z3", "Z4", "Z5")

_PERCENT_MAX = [(0.50, 0.60), (0.60, 0.70), (0.70, 0.80), (0.80, 0.90), (0.90, 1.00)]
_KARVONEN = [(0.50, 0.60), (0.60, 0.70), (0.70, 0.80), (0.80, 0.90), (0.90, 1.00)]
_LTHR = [(0.65, 0.80), (0.80, 0.89), (0.89, 0.94), (0.94, 1.00), (1.00, 1.06)]


def can_compute_hr_zones(profile: Any) -> bool:
    """是否具备区间计算前置条件（缺失时返回 False，调用方给 409 + 原因）。"""
    if profile is None:
        return False
    model = getattr(profile, "hr_zone_model", None) or "percent_max"
    hr_max = getattr(profile, "hr_max", None)
    hr_rest = getattr(profile, "hr_rest", None)
    hr_lthr = getattr(profile, "hr_lthr", None)
    custom = getattr(profile, "hr_zones", None) or getattr(profile, "hr_zones_json", None)

    if model == "manual":
        return bool(custom)
    if model == "percent_max":
        return bool(hr_max)
    if model == "karvonen":
        return bool(hr_max and hr_rest)
    if model == "lthr":
        return bool(hr_lthr or hr_max)
    return False


def missing_baseline_reason(profile: Any) -> str:
    if profile is None:
        return "尚未创建身体指标档案"
    model = getattr(profile, "hr_zone_model", None) or "percent_max"
    if model == "karvonen" and not (getattr(profile, "hr_max", None) and getattr(profile, "hr_rest", None)):
        return "karvonen 模型需要 hr_max 与 hr_rest"
    if model == "lthr" and not (getattr(profile, "hr_lthr", None) or getattr(profile, "hr_max", None)):
        return "lthr 模型需要 hr_lthr"
    return "缺少 hr_max（或自定义区间），请先在系统设置→身体指标中维护"


def compute_hr_zones(profile: Any) -> list[dict[str, Any]]:
    """返回 5 个区间的 bpm 边界；不具备条件时抛 ValueError。"""
    if not can_compute_hr_zones(profile):
        raise ValueError(missing_baseline_reason(profile))

    model = getattr(profile, "hr_zone_model", None) or "percent_max"
    hr_max = getattr(profile, "hr_max", None)
    hr_rest = getattr(profile, "hr_rest", None) or 0
    hr_lthr = getattr(profile, "hr_lthr", None) or hr_max
    custom = getattr(profile, "hr_zones", None) or getattr(profile, "hr_zones_json", None)

    if model == "manual":
        zones = []
        for item in custom or []:
            if isinstance(item, dict):
                zones.append(
                    {
                        "zone": item.get("zone"),
                        "lower_bpm": int(item.get("lower_bpm", 0)),
                        "upper_bpm": int(item.get("upper_bpm", 0)),
                    }
                )
                continue
            zones.append(
                {
                    "zone": getattr(item, "zone", None),
                    "lower_bpm": int(getattr(item, "lower_bpm", 0)),
                    "upper_bpm": int(getattr(item, "upper_bpm", 0)),
                }
            )
        return zones

    if model == "karvonen":
        bounds = [(hr_rest + (hr_max - hr_rest) * lo, hr_rest + (hr_max - hr_rest) * hi) for lo, hi in _KARVONEN]
    elif model == "lthr":
        bounds = [(hr_lthr * lo, hr_lthr * hi) for lo, hi in _LTHR]
    else:
        bounds = [(hr_max * lo, hr_max * hi) for lo, hi in _PERCENT_MAX]

    return [
        {"zone": zone, "lower_bpm": int(round(lo)), "upper_bpm": int(round(hi))}
        for zone, (lo, hi) in zip(HR_ZONES, bounds, strict=True)
    ]


def zone_of(bpm: float, zones: list[dict[str, Any]]) -> str | None:
    for zone in zones:
        if zone["lower_bpm"] <= bpm < zone["upper_bpm"]:
            return zone["zone"]
    if zones and bpm >= zones[-1]["upper_bpm"]:
        return zones[-1]["zone"]
    return None
