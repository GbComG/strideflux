"""指标服务（T09-R1）：单活动指标实时计算，不落 ``computed_metrics``。

本轮只实现一个指标：``activity.hr_summary_coverage`` / ``1.0.0``。

口径（docs/02_DATA_MODEL.md §9「心率覆盖率（活动级摘要）」+ 解阻断决策 2）：

- ``hr_valid_duration_s / total_elapsed_s``；单活动且 ``duration_s > 0`` 时，
  心率摘要有效 → ``1.0``，缺失/无效 → ``0.0``；
- ``duration_s`` 缺失或 <= 0 → ``status = insufficient_data``、``value = NULL``；
- 心率有效性**复用** ``app.core.hr.parse_hr_bpm`` / ``is_valid_hr_bpm``（30–240 bpm 含边界），
  不另造阈值；
- 只读 ``Activity.avg_hr`` / ``Activity.duration_s``（canonical 数据、主来源合并后的值），
  不读 HR Streams 推算采样覆盖率，不读非主来源行；
- 0.0 是覆盖率结果，不是"平均心率为 0"。

边界：
- 每次调用按当前数据实时计算，不读历史快照（D-03）；
- 一律按 ``user_id`` 隔离，跨用户查询视为活动不存在；
- 不 commit / rollback 外层事务，不修改 Activity / Lap / Streams 任何既有行；
- 不写 ``computed_metrics``，不生成/修改 ``idem_key``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from sqlalchemy.orm import Session

from app.core.hr import is_valid_hr_bpm, parse_hr_bpm
from app.models.activity import Activity
from app.models.metric import MetricDefinition
from app.repository import activities as activities_repo
from app.services.metric_registry import (
    HR_SUMMARY_COVERAGE_CODE,
    get_active_definition,
)

STATUS_OK: Final = "ok"
STATUS_INSUFFICIENT: Final = "insufficient_data"


class MetricError(RuntimeError):
    """指标计算失败的基类（不继承 HTTP 异常，服务层与 API 层解耦）。"""


class ActivityNotFound(MetricError):
    """活动不存在，或不属于该 user_id。"""


class MetricDefinitionUnavailable(MetricError):
    """没有可用的 active 算法定义（未注册 / 全部 deprecated）。"""


class MetricAlgorithmUnsupported(MetricError):
    """定义已注册，但本服务尚未实现其算法（防止"注册了就算得出"）。"""


@dataclass(frozen=True, slots=True)
class MetricResult:
    """结构化指标结果：算法可追溯 + 值 + 状态。"""

    metric_code: str
    name: str
    algorithm_version: str
    value: float | None
    unit: str | None
    status: str
    formula_ref: str | None


_SUPPORTED_CODES: Final = frozenset({HR_SUMMARY_COVERAGE_CODE})


def _hr_summary_coverage(activity: Activity) -> tuple[float | None, str]:
    """单活动摘要心率覆盖率；返回 ``(value, status)``。"""
    duration_s = activity.duration_s
    if duration_s is None or int(duration_s) <= 0:
        return None, STATUS_INSUFFICIENT

    avg_hr, _warning = parse_hr_bpm(activity.avg_hr, "avg_hr")
    if avg_hr is None or not is_valid_hr_bpm(avg_hr):
        # 缺失或越界：该活动的心率摘要不进分子 → 覆盖率 0.0（不是心率 0）。
        return 0.0, STATUS_OK
    return 1.0, STATUS_OK


def _compute(definition: MetricDefinition, activity: Activity) -> tuple[float | None, str]:
    if definition.metric_code not in _SUPPORTED_CODES:
        raise MetricAlgorithmUnsupported(
            f"指标 {definition.metric_code}@{definition.algorithm_version} 尚未实现算法"
        )
    if definition.metric_code == HR_SUMMARY_COVERAGE_CODE:
        return _hr_summary_coverage(activity)
    raise MetricAlgorithmUnsupported(definition.metric_code)  # pragma: no cover - 防御性兜底


def compute_activity_metric(
    user_id: int,
    db: Session,
    activity_id: int,
    metric_code: str = HR_SUMMARY_COVERAGE_CODE,
    *,
    algorithm_version: str | None = None,
) -> MetricResult:
    """单活动指标实时计算入口。

    参数：
    - ``user_id``：必填，所有查询按此隔离；
    - ``db``：调用方持有的事务会话，本函数不 commit；
    - ``metric_code``：默认本轮唯一支持的 ``activity.hr_summary_coverage``；
    - ``algorithm_version``：不传则取最高版本的 active 定义。
    """
    definition = get_active_definition(db, metric_code, algorithm_version)
    if definition is None:
        raise MetricDefinitionUnavailable(
            f"没有可用的 active 指标定义：{metric_code}"
            + (f"@{algorithm_version}" if algorithm_version else "")
        )

    activity = activities_repo.get_activity(user_id, db, activity_id)
    if activity is None:
        raise ActivityNotFound(f"活动不存在或不属于 user_id={user_id}：activity_id={activity_id}")

    value, status = _compute(definition, activity)
    return MetricResult(
        metric_code=definition.metric_code,
        name=definition.name,
        algorithm_version=definition.algorithm_version,
        value=value,
        unit=definition.unit,
        status=status,
        formula_ref=definition.formula_ref,
    )


__all__ = [
    "ActivityNotFound",
    "MetricAlgorithmUnsupported",
    "MetricDefinitionUnavailable",
    "MetricError",
    "MetricResult",
    "STATUS_INSUFFICIENT",
    "STATUS_OK",
    "compute_activity_metric",
]
