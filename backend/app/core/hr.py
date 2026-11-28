"""RunnerData 心率数据质量规则（单一来源）。

这里的边界是**项目数据质量规则**，不是医学诊断标准：
- 30 <= heart_rate <= 240 bpm 为有效摘要；
- 30、240 均包含在有效区间内；
- 缺失值保持缺失，不按 0 处理；
- 越界值可保留原始整数，但不得参与常规心率统计；
- 不截断、不取整、不强制替换异常值。
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import TypeGuard

HR_MIN_BPM = 30
HR_MAX_BPM = 240
HR_RANGE_TEXT = f"{HR_MIN_BPM}–{HR_MAX_BPM} bpm（含边界）"


def is_valid_hr_bpm(value: object) -> TypeGuard[int]:
    """判断已经规范化为整数的活动级心率摘要是否有效。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    return HR_MIN_BPM <= value <= HR_MAX_BPM


def parse_hr_bpm(value: object, field: str) -> tuple[int | None, str | None]:
    """解析一个活动级心率字段，返回 ``(可存储整数, 质量警告)``。

    - 缺失/空字符串：``(None, None)``；
    - 合法整数或等值小数：``(整数, None)``；
    - 越界整数：返回原整数和质量警告，供保留原始值、统计侧排除；
    - 超出 64 位整数的数值：在警告中保留输入证据，不展开为大整数；
    - 非整数、布尔、坏文本、NaN/Infinity：返回 ``(None, 警告)``，不抛异常。

    对非整数不执行四舍五入，避免把 29.9 或 240.1 静默变成有效值。
    """
    if value is None:
        return None, None
    if isinstance(value, str) and not value.strip():
        return None, None
    if isinstance(value, bool):
        return None, f"{field} 不能是布尔值"

    try:
        number = Decimal(str(value).strip().lower().removesuffix("bpm").strip())
    except InvalidOperation:
        return None, f"{field} 无法解析为数值：{value!r}"
    if not number.is_finite():
        return None, f"{field} 必须是有限数值：{value!r}"
    if number != number.to_integral_value():
        return None, f"{field} 必须是整数 bpm（原值 {value!r}，未取整）"
    if not -(2**63) <= number < 2**63:
        return None, f"{field} 超出有效范围 {HR_RANGE_TEXT}（原值 {value!r}）"

    integer = int(number)
    if is_valid_hr_bpm(integer):
        return integer, None
    return (
        integer,
        f"{field} 超出有效范围 {HR_RANGE_TEXT}；保留原值 {integer}，不参与心率统计",
    )
