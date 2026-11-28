"""规则注册表与阈值常量（P2-T2）。

阈值唯一来源：`docs/02_DATA_MODEL.md` §4 / §5 / §6 与 `app/core/hr.py`；
标 DD 的设计决策见 `docs/development/P2_T2_VALIDATION_RULES_ENGINE_DESIGN.md` §8。
本模块只做登记与常量声明，不含判定逻辑（判定在 `engine.py`）。
"""

from __future__ import annotations

from app.core.hr import HR_MAX_BPM, HR_MIN_BPM
from app.services.validation.models import (
    SCOPE_COMMON,
    SCOPE_SOURCE_SPECIFIC,
    RuleSpec,
)

# ---- 阈值（既有设计依据，禁止散落硬编码到规则函数内）----

HR_MIN: int = HR_MIN_BPM  # 30，含边界
HR_MAX: int = HR_MAX_BPM  # 240，含边界

TIME_MIN_YEAR = 2000  # 早于 2000 年视为异常（02 §4）
FUTURE_TOLERANCE_DAYS = 1  # 不得晚于当前时间 + 1 天（02 §4）

MIN_DISTANCE_M = 100.0  # 短记录阈值：<100 m（02 §4）
MIN_DURATION_S = 60  # 短记录阈值：<60 s（02 §4）

PACE_MISMATCH_REL = 0.20  # 配速相对偏差 >20% 告警（02 §4；等于 20% 不命中）

TRACK_JUMP_M = 1000.0  # 轨迹单点跳跃 >1 km 判异常（02 §4）

REQUIRED_CANONICAL: tuple[str, ...] = ("started_at", "distance_m", "duration_s")

# 携带 GPS 轨迹的来源（V-TRACK-001 的适用范围；手动 CSV/JSON 无轨迹时不触发）
TRACK_SOURCE_TYPES: tuple[str, ...] = ("coros_mcp", "garmin_mcp")


RULES: tuple[RuleSpec, ...] = (
    RuleSpec(
        rule_id="V-REQ-001",
        code="required_missing",
        scope=SCOPE_COMMON,
        source_types=(),
        field="row",
        trigger="必需 canonical（started_at / distance_m / duration_s）缺失或为空字符串",
        level="error",
        auto_normalizable=False,
        blocking=True,
        threshold_source="02 §2.2 三必需列；02 §5 必填缺失；import_mapping.REQUIRED_CANONICAL",
        description="关键字段缺失，该行不可导入。",
    ),
    RuleSpec(
        rule_id="V-PARSE-001",
        code="parse_failed",
        scope=SCOPE_COMMON,
        source_types=(),
        field="row",
        trigger="已映射字段的值无法解析为对应数值类型（时长 / 距离 / 配速）",
        level="error",
        auto_normalizable=False,
        blocking=True,
        threshold_source="02 §5 类型错误 / 无法解析",
        description="数值无法解析，该行不可导入。",
    ),
    RuleSpec(
        rule_id="V-TIME-001",
        code="time_unparseable",
        scope=SCOPE_COMMON,
        source_types=(),
        field="started_at",
        trigger="started_at 无法按支持格式解析",
        level="error",
        auto_normalizable=False,
        blocking=True,
        threshold_source="02 §2.2 时间格式；normalization.parse_datetime 支持集",
        description="时间格式无法识别，该行不可导入。",
    ),
    RuleSpec(
        rule_id="V-TIME-002",
        code="time_out_of_range",
        scope=SCOPE_COMMON,
        source_types=(),
        field="started_at",
        trigger="解析后时间早于 2000-01-01 或晚于 now + 1 天",
        level="warning",
        auto_normalizable=False,
        blocking=False,
        threshold_source="02 §4 时间有效性；级别为 DD-1（warning，T3 可提升）",
        description="时间越界，保留原值并标记，不阻断。",
    ),
    RuleSpec(
        rule_id="V-UNIT-001",
        code="unit_unconfirmed",
        scope=SCOPE_COMMON,
        source_types=(),
        field="distance_m",
        trigger="距离为裸数字（无单位后缀）且无用户确认单位",
        level="error",
        auto_normalizable=False,
        blocking=True,
        threshold_source="P2-T1 严格模式语义；02 §2.2 单位必须确认；strict_units",
        description="单位未确认，不猜单位、不换算，该行不可导入。",
    ),
    RuleSpec(
        rule_id="V-PACE-001",
        code="pace_mismatch",
        scope=SCOPE_COMMON,
        source_types=(),
        field="avg_pace_s_per_km",
        trigger="声明配速与 duration/distance 推导配速相对偏差 >20%",
        level="warning",
        auto_normalizable=False,
        blocking=False,
        threshold_source="02 §4 配速一致性（>20% 标记 pace_mismatch）",
        description="配速与距离/时长不一致，标记待人工确认。",
    ),
    RuleSpec(
        rule_id="V-HR-001",
        code="hr_out_of_range",
        scope=SCOPE_COMMON,
        source_types=(),
        field="avg_hr",
        trigger="avg_hr / max_hr 越出 30–240 bpm（含边界）；非整数 / 非数值另记 hr_unparseable",
        level="warning",
        auto_normalizable=False,
        blocking=False,
        threshold_source="02 §4 心率区间；app/core/hr.py",
        description="心率越界保留原值，不截断不取整，不参与常规统计。",
    ),
    RuleSpec(
        rule_id="V-HR-002",
        code="hr_order_inverted",
        scope=SCOPE_COMMON,
        source_types=(),
        field="max_hr",
        trigger="max_hr < avg_hr，疑似字段错位",
        level="warning",
        auto_normalizable=False,
        blocking=False,
        threshold_source="normalization.py 既有告警；02 §5 一致性",
        description="保留原值，不自动交换两个心率字段。",
    ),
    RuleSpec(
        rule_id="V-DIST-001",
        code="distance_non_positive",
        scope=SCOPE_COMMON,
        source_types=(),
        field="distance_m",
        trigger="distance_m <= 0",
        level="warning",
        auto_normalizable=False,
        blocking=False,
        threshold_source="normalization.py 既有告警；02 §4 距离有效性",
        description="非正距离需人工确认是否有效记录。",
    ),
    RuleSpec(
        rule_id="V-DIST-002",
        code="distance_duration_too_short",
        scope=SCOPE_COMMON,
        source_types=(),
        field="distance_m",
        trigger="distance_m < 100 m 且 duration_s < 60 s",
        level="warning",
        auto_normalizable=False,
        blocking=False,
        threshold_source="02 §4 距离有效性；阻断策略为 DD-2（T3 可判跳过）",
        description="疑似无效短记录，标记待人工确认。",
    ),
    RuleSpec(
        rule_id="V-DUR-001",
        code="duration_non_positive",
        scope=SCOPE_COMMON,
        source_types=(),
        field="duration_s",
        trigger="duration_s <= 0",
        level="warning",
        auto_normalizable=False,
        blocking=False,
        threshold_source="normalization.py:414-415 现役 preview 既有告警；02 §4 时长有效性",
        description="时长非正需人工确认是否有效记录；与现役 preview 同为 warning，不阻断入库。",
    ),
    RuleSpec(
        rule_id="V-NULL-001",
        code="null_kept_missing",
        scope=SCOPE_COMMON,
        source_types=(),
        field="row",
        trigger="可选字段缺失（策略性登记：本轮引擎不产出 issue，缺失即留空）",
        level="info",
        auto_normalizable=True,
        blocking=False,
        threshold_source="02 §4 空值策略：不插值 / 不补零 / 不估算；02 §5 info 语义不含空值缺失",
        description="策略性登记规则：本轮不发 issue，缺失字段在 normalized 中留 None；不补零、不插值、不估算。",
        emits_issue=False,
    ),
    RuleSpec(
        rule_id="V-DUP-001",
        code="duplicate_row",
        scope=SCOPE_COMMON,
        source_types=(),
        field="row",
        trigger="同文件内与前序行原始值完全相同",
        level="info",
        auto_normalizable=False,
        blocking=False,
        threshold_source="02 §4 重复行；判定键为 DD-3",
        description="批次层识别；P2-T3 计入 skipped_duplicate，不直接删除。",
    ),
    RuleSpec(
        rule_id="V-TYPE-001",
        code="type_unmapped",
        scope=SCOPE_COMMON,
        source_types=(),
        field="activity_type",
        trigger="运动类型无法映射到内部枚举",
        level="info",
        auto_normalizable=True,
        blocking=False,
        threshold_source="02 §4 类型归一；不得凭距离 / 配速推断类型",
        description="保留原始串并兜底为 other。",
    ),
    RuleSpec(
        rule_id="V-CONV-001",
        code="conversion_auto_applied",
        scope=SCOPE_COMMON,
        source_types=(),
        field="row",
        trigger="距离单位换算成功 / 时区偏移成功应用（次级 code: distance_converted / tz_offset_applied）",
        level="info",
        auto_normalizable=True,
        blocking=False,
        threshold_source="02 §5 info 语义：单位已自动换算、时区已推断",
        description="记录已自动换算的成功动作；info 仅备查，不阻断。",
    ),
    RuleSpec(
        rule_id="V-TRACK-001",
        code="track_anomaly",
        scope=SCOPE_SOURCE_SPECIFIC,
        source_types=TRACK_SOURCE_TYPES,
        field="tracks",
        trigger="轨迹点时间倒退 / 坐标 (0,0) / 相邻有效点水平跳跃 >1 km",
        level="warning",
        auto_normalizable=True,
        blocking=False,
        threshold_source="02 §4 轨迹清洗；距离公式为 DD-4；无轨迹数据时规则不触发",
        description="计数剔除异常点，原始轨迹在来源载荷中保留。",
    ),
    RuleSpec(
        rule_id="V-STRUCT-001",
        code="unmapped_field",
        scope=SCOPE_COMMON,
        source_types=(),
        field="file",
        trigger="存在未映射列（平台独有字段）",
        level="info",
        auto_normalizable=True,
        blocking=False,
        threshold_source="02 §1.3 平台独有字段；02 §10 溯源",
        description="独有字段进入 raw_extras 原样保留。",
    ),
    RuleSpec(
        rule_id="V-STRUCT-002",
        code="invalid_record_structure",
        scope=SCOPE_COMMON,
        source_types=(),
        field="row",
        trigger="记录不是对象（非 dict）等未知结构",
        level="error",
        auto_normalizable=False,
        blocking=True,
        threshold_source="02 §5；解析层已在文件级拦截，引擎兜底",
        description="结构未知，该行不可导入。",
    ),
)


_RULE_BY_ID: dict[str, RuleSpec] = {spec.rule_id: spec for spec in RULES}


def list_rules() -> list[RuleSpec]:
    """枚举全部已登记规则（供测试与设计文档对齐）。"""
    return list(RULES)


def get_rule(rule_id: str) -> RuleSpec:
    return _RULE_BY_ID[rule_id]


__all__ = [
    "HR_MAX",
    "HR_MIN",
    "MIN_DISTANCE_M",
    "MIN_DURATION_S",
    "PACE_MISMATCH_REL",
    "REQUIRED_CANONICAL",
    "RULES",
    "TRACK_JUMP_M",
    "TRACK_SOURCE_TYPES",
    "get_rule",
    "list_rules",
]
