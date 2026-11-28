"""指标定义注册表（T09-R1）：首个正式指标的幂等注册与冲突报告。

口径来源（只读引用，不在本模块重写公式）：
- ``docs/02_DATA_MODEL.md`` §9「心率覆盖率（活动级摘要）」——业务语义；
- 负责人 2026-11-22 的解阻断决策 2——``metric_code`` / 版本 / 单位 / 输入字段。

边界：
- 只写 ``metric_definitions``，**不写** ``computed_metrics``（D-03：派生指标实时计算）；
- 不改 ORM / 迁移 / ``schema.sql``；
- 注册入口是幂等的：同一 ``(metric_code, algorithm_version)`` 已存在且元数据一致时直接复用；
  元数据不一致时抛 ``MetricDefinitionConflict``，**不静默覆盖**；
- 本模块不 commit 外层事务：``ensure_registered_definitions`` 只 flush，事务边界由调用方持有。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.metric import MetricDefinition

#: 首个正式指标（负责人已批准）。
HR_SUMMARY_COVERAGE_CODE = "activity.hr_summary_coverage"
HR_SUMMARY_COVERAGE_VERSION = "1.0.0"

RegistryOutcome = Literal["created", "exists"]


class MetricDefinitionConflict(RuntimeError):
    """同一 ``(metric_code, algorithm_version)`` 已存在但元数据不一致。

    不做任何写入，把差异字段名与已存在行 id 暴露给调用方，由人工裁定。
    """

    def __init__(self, metric_code: str, algorithm_version: str, existing_id: int, mismatched: list[str]) -> None:
        self.metric_code = metric_code
        self.algorithm_version = algorithm_version
        self.existing_id = existing_id
        self.mismatched = tuple(mismatched)
        super().__init__(
            f"指标定义冲突：{metric_code} / {algorithm_version} 已存在（id={existing_id}），"
            f"元数据不一致字段：{', '.join(mismatched)}"
        )


@dataclass(frozen=True, slots=True)
class MetricDefinitionSpec:
    """一个算法版本的声明式定义（与 ``MetricDefinition`` 列一一对应）。"""

    metric_code: str
    name: str
    algorithm_version: str
    formula_ref: str
    inputs_json: dict[str, Any]
    unit: str
    status: str
    notes: str

    @property
    def identity(self) -> tuple[str, str]:
        return self.metric_code, self.algorithm_version

    def metadata(self) -> dict[str, Any]:
        """参与冲突判定的元数据（不含 id / created_at 等数据库维护列）。"""
        return {
            "name": self.name,
            "formula_ref": self.formula_ref,
            "inputs_json": self.inputs_json,
            "unit": self.unit,
            "status": self.status,
            "notes": self.notes,
        }


HR_SUMMARY_COVERAGE = MetricDefinitionSpec(
    metric_code=HR_SUMMARY_COVERAGE_CODE,
    name="活动级摘要心率覆盖率",
    algorithm_version=HR_SUMMARY_COVERAGE_VERSION,
    formula_ref="docs/02_DATA_MODEL.md §9 心率覆盖率（活动级摘要）",
    inputs_json={"fields": ["Activity.avg_hr", "Activity.duration_s"]},
    unit="ratio",
    status="active",
    notes=(
        "活动级摘要覆盖率，不代表采样级心率覆盖率。"
        "单活动粒度下结果为 0 或 1，可供未来周期级加权覆盖率聚合使用。"
    ),
)

#: 本轮注册的全部正式定义（只允许这一项）。
SEED_DEFINITIONS: tuple[MetricDefinitionSpec, ...] = (HR_SUMMARY_COVERAGE,)


def _as_metadata(definition: MetricDefinition) -> dict[str, Any]:
    return {
        "name": definition.name,
        "formula_ref": definition.formula_ref,
        "inputs_json": definition.inputs_json,
        "unit": definition.unit,
        "status": definition.status,
        "notes": definition.notes,
    }


def _mismatched(existing: MetricDefinition, spec: MetricDefinitionSpec) -> list[str]:
    actual = _as_metadata(existing)
    return [key for key, value in spec.metadata().items() if actual.get(key) != value]


def _find(db: Session, spec: MetricDefinitionSpec) -> MetricDefinition | None:
    stmt = select(MetricDefinition).where(
        MetricDefinition.metric_code == spec.metric_code,
        MetricDefinition.algorithm_version == spec.algorithm_version,
    )
    return db.scalars(stmt).one_or_none()


def _assert_compatible(existing: MetricDefinition, spec: MetricDefinitionSpec) -> None:
    mismatched = _mismatched(existing, spec)
    if mismatched:
        raise MetricDefinitionConflict(spec.metric_code, spec.algorithm_version, existing.id, mismatched)


def register_definition(db: Session, spec: MetricDefinitionSpec) -> RegistryOutcome:
    """幂等注册一个算法定义；返回 ``created`` / ``exists``；冲突抛异常且不写入。

    - 已存在且元数据一致 → 直接复用，不更新任何列；
    - 已存在但元数据不一致 → ``MetricDefinitionConflict``（fail-closed，不覆盖）；
    - 不存在 → 插入；并发下由 ``uk_metric_def`` 兜底，冲突后回读比较。
    """
    existing = _find(db, spec)
    if existing is not None:
        _assert_compatible(existing, spec)
        return "exists"

    definition = MetricDefinition(
        metric_code=spec.metric_code,
        name=spec.name,
        algorithm_version=spec.algorithm_version,
        formula_ref=spec.formula_ref,
        inputs_json=spec.inputs_json,
        unit=spec.unit,
        status=spec.status,
        notes=spec.notes,
    )
    try:
        with db.begin_nested():
            db.add(definition)
    except IntegrityError:
        # 并发旁路：唯一键由数据库兜底，回读后再判定一致 / 冲突。
        raced = _find(db, spec)
        if raced is None:
            raise
        _assert_compatible(raced, spec)
        return "exists"
    return "created"


def ensure_registered_definitions(db: Session, specs: tuple[MetricDefinitionSpec, ...] = SEED_DEFINITIONS) -> dict[str, RegistryOutcome]:
    """按清单注册；返回 ``{metric_code@version: outcome}``。只 flush，不 commit。"""
    outcomes: dict[str, RegistryOutcome] = {}
    for spec in specs:
        outcomes[f"{spec.metric_code}@{spec.algorithm_version}"] = register_definition(db, spec)
    return outcomes


def _version_key(version: str) -> tuple[tuple[int, ...], str]:
    """语义化版本排序键：数字段按数值比较，缺段按 0；非数字整体退化为字符串比较。"""
    parts = re.findall(r"\d+", version)
    return (tuple(int(part) for part in parts) or (0,), version)


def get_active_definition(
    db: Session, metric_code: str, algorithm_version: str | None = None
) -> MetricDefinition | None:
    """取 active 算法定义；不指定版本时取版本最高的一条（deprecated 永不参与）。"""
    stmt = select(MetricDefinition).where(
        MetricDefinition.metric_code == metric_code,
        MetricDefinition.status == "active",
    )
    if algorithm_version is not None:
        stmt = stmt.where(MetricDefinition.algorithm_version == algorithm_version)
        return db.scalars(stmt).one_or_none()

    candidates = list(db.scalars(stmt))
    if not candidates:
        return None
    return max(candidates, key=lambda row: (_version_key(row.algorithm_version), row.id))


def count_definitions(db: Session) -> int:
    """注册表行数（证据与幂等测试用）。"""
    return int(db.scalar(select(func.count()).select_from(MetricDefinition)) or 0)


__all__ = [
    "HR_SUMMARY_COVERAGE",
    "HR_SUMMARY_COVERAGE_CODE",
    "HR_SUMMARY_COVERAGE_VERSION",
    "MetricDefinitionConflict",
    "MetricDefinitionSpec",
    "RegistryOutcome",
    "SEED_DEFINITIONS",
    "count_definitions",
    "ensure_registered_definitions",
    "get_active_definition",
    "register_definition",
]
