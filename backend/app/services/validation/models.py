"""P2-T2 规则引擎数据结构（纯数据容器，无副作用）。

分层对应 `docs/02_DATA_MODEL.md` §3：
- `ValidatableRow.raw` 是原始层引用，引擎只读不改写；
- `RowValidationResult.normalized` 是标准层字段视图，与原始行分离；
- 问题列表机读化（rule_id / code / level / blocking），供 P2-T3 入库管线消费。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

IssueLevel = Literal["error", "warning", "info"]

SCOPE_COMMON = "common"
SCOPE_SOURCE_SPECIFIC = "source_specific"


@dataclass(frozen=True, slots=True)
class RuleSpec:
    """一条规则的静态登记信息（与设计文档规则清单表一一对应）。"""

    rule_id: str
    code: str
    scope: str  # SCOPE_COMMON / SCOPE_SOURCE_SPECIFIC
    source_types: tuple[str, ...]  # 通用规则为空元组；来源特定规则显式列出适用来源
    field: str
    trigger: str
    level: IssueLevel
    auto_normalizable: bool
    blocking: bool
    threshold_source: str
    description: str
    emits_issue: bool = True  # False＝策略性登记，本轮引擎不产出该规则 issue（见设计文档 §4 备注）


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """一条结构化质量问题。

    `raw_value` 保留命中时的原始值引用（不复制、不改写），用于溯源与消息展示。
    """

    rule_id: str
    code: str
    level: IssueLevel
    field: str
    row: int
    message: str
    source_type: str
    auto_normalizable: bool
    blocking: bool
    raw_value: Any = None


@dataclass(frozen=True, slots=True)
class ValidatableRow:
    """引擎输入：解析 + 映射之后的一条待校验记录。

    - `raw`：原始行（原列名 → 原始值），引擎承诺只读；
    - `mapping`：canonical 字段 → 原列名；
    - `unit_hints`：用户显式确认的单位（如 `{"distance_m": "km"}`）；
    - `tracks`：可选采样流（GPS 等），无轨迹数据时为 None。
    """

    row_number: int
    source_type: str
    raw: dict[str, Any]
    mapping: dict[str, str]
    unit_hints: dict[str, str] = field(default_factory=dict)
    tz_offset_min: int = 0
    tracks: dict[str, list[dict[str, Any]]] | None = None


@dataclass(slots=True)
class RowValidationResult:
    """单行校验结果。"""

    issues: list[ValidationIssue]
    normalized: dict[str, Any]
    raw: dict[str, Any]
    blocking: bool
    skipped_duplicate: bool
    track_points_removed: int = 0


@dataclass(slots=True)
class BatchValidationResult:
    """批次校验结果：行级结果 + 文件级问题 + 汇总计数。"""

    rows: list[RowValidationResult]
    file_level_issues: list[ValidationIssue]
    counters: dict[str, int]


__all__ = [
    "BatchValidationResult",
    "IssueLevel",
    "RuleSpec",
    "RowValidationResult",
    "SCOPE_COMMON",
    "SCOPE_SOURCE_SPECIFIC",
    "ValidatableRow",
    "ValidationIssue",
]
