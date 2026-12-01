"""COROS 响应契约（Phase 2）：形状、字段映射、单位策略、运动类型码。

本模块只放**证据与被验证状态**，不放业务逻辑，也不做任何猜测：

- ``SHAPES``、``DEFAULT_FIELD_MAP`` 和 ``UNVERIFIED_POLICY`` 是未配置适配器的拒绝默认值。
- COROS 中国区生产适配器显式选用 ``PRODUCTION_*`` 契约，证据源为留存的
  摘要、详情卡片和圈组原始 HTTP 响应。通用 JSON 容器门禁继续独立生效。

依据来源：
- ``backend/tmp_pytest/spike05/spikeC_tools.json``（真实 ``tools/list`` 抓取）里
  ``querySportRecords`` 的 description 与 inputSchema；
- 首次 ``queryDevices`` 只留下摘要（HTTP 200 / isError=false / 188 字符 text），
  **响应 JSON 结构、字段名与单位均未观测**。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

#: 证据常量：所有"已确认"的断言都必须能指回这里。
EVIDENCE_TOOL_DESCRIPTION = "spikeC_tools.json: querySportRecords.description + inputSchema（tools/list 实测抓取）"
EVIDENCE_NO_SAMPLE = "无真实响应样本：首次 queryDevices 原文已丢失，querySportRecords 从未调用"

#: 输入侧单位（来自 inputSchema，已确认）。
#: - startDate/endDate: 字符串 yyyyMMdd
#: - sportTypeCodes: number[]
#: - minDistanceKm/maxDistanceKm: 公里
#: - minDurationMinutes/maxDurationMinutes: 分钟
#: - maxAveragePace: "5:30" 形态字符串
#: - limit: 整数，默认 20
INPUT_SCHEMA_EVIDENCE = (
    "spikeC_tools.json querySportRecords.inputSchema: "
    "startDate/endDate(yyyyMMdd), sportTypeCodes(number[]), "
    "minDistanceKm/maxDistanceKm(公里), minDurationMinutes/maxDurationMinutes(分钟), "
    "maxAveragePace('5:30'), limit(默认 20)"
)

ContractStatus = Literal["VERIFIED", "UNVERIFIED"]

#: 工具 schema 指纹（钉住 tools/list 的真实抓取结果，用于发现服务端契约漂移）。
#:
#: 证据：``backend/tmp_pytest/spike05/spikeC_tools.json``（真实 ``tools/list`` 抓取，
#: 收敛形态 name/description/required/parameters）。算法与
#: :func:`app.adapters.coros_gate.schema_hash` 一致；``queryDevices`` 的计算结果
#: ``69b402da53f7…`` 与 2026-11-16 真实调用批准记录中的指纹前缀完全一致，
#: 因此该指纹可视为"对真实服务端 schema 的观测"，而不是本地猜测。
#:
#: 漂移处置：指纹不一致时 ``verify_tools`` 报 ``SCHEMA_HASH_MISMATCH``，
#: 连接测试判失败、同步 fail-closed，需要一次受授权的新抓取重新钉住。
PINNED_SCHEMA_HASHES: dict[str, str] = {
    "queryDevices": "69b402da53f7528a86c3868d8235970bb06bbe4d00f54570442d53f565eb3838",
    "querySportRecords": "e87dc1b64b4610a7e16d8ed177f3aa8b92eba5cf3835088a53e511c303d06873",
}
EVIDENCE_PINNED = "spikeC_tools.json（真实 tools/list）；queryDevices=69b402da53f7 与历史批准记录一致"

# Historical normalized inventory does not contain the complete tool definition.
SPORT_RECORDS_FULL_TOOL_SHA256: str | None = None


@dataclass(frozen=True, slots=True)
class ShapeSpec:
    """一个工具的响应形状：容器路径（None 表示根即数组）与验证状态。"""

    tool: str
    container: tuple[str, ...] | None
    status: ContractStatus
    evidence: str
    format: Literal["json_rows", "records_text"] = "json_rows"

    @property
    def verified(self) -> bool:
        return self.status == "VERIFIED"


#: 只有观测到真实响应后，才能把某个工具改成 VERIFIED 并给出 container 路径。
SHAPES: dict[str, ShapeSpec] = {
    "queryDevices": ShapeSpec("queryDevices", None, "UNVERIFIED", EVIDENCE_NO_SAMPLE),
    "querySportRecords": ShapeSpec("querySportRecords", None, "UNVERIFIED", EVIDENCE_NO_SAMPLE),
}

DETAIL_TOOL = "getActivityDetail"
LAP_TOOL = "queryActivityLapData"
MAX_ENRICHMENT_ACTIVITIES = 10
# Normalized request definitions in the historical tools/list snapshot.
ACTIVITY_TOOL_SCHEMA_HASHES = {
    DETAIL_TOOL: "cf2ca352ae7e5a2680b9848a82124384934f0548ac143c34eb075cab17d66b64",
    LAP_TOOL: "0a3b9784dda4554d3ac93c664710fb6fa2f4ce25affaeeb14a3d1f44e4f026db",
}

#: FIT 文件下载工具：流数据的唯一通道。
#: 它与 detail/lap 不同——返回的是二进制资源而不是结构化行，因此单独一套钉住指纹，
#: 不放进 ``ACTIVITY_TOOL_SCHEMA_HASHES``（否则 enrich 会把它当成行数据解析）。
#: 指纹来自 2026-11-26 真机 tools/list（34 个工具），算法与 gate 一致。
FIT_TOOL = "downloadActivityFitFiles"
FIT_TOOL_SCHEMA_HASHES: dict[str, str] = {
    FIT_TOOL: "e0aa4e74dc4f8947ec5019a9a3fc3c246de9a389ab5da31c975d142aa3c6e9c6",
}
FIT_TOOL_FULL_SHA256 = "b63123b2a8d9cd4e5d05e5d92825c563b7582ef23b14e166d519167f002491f2"


@dataclass(frozen=True, slots=True)
class ActivityRows:
    """Map verified JSON fields already expressed in canonical units."""

    shape: ShapeSpec
    fields: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class ActivityToolSpec:
    full_tool_sha256: str
    # Detail rows are stream snapshots. The dedicated lap tool may use rows for laps.
    rows: Mapping[str, ActivityRows]
    lap_groups: Mapping[str, ActivityRows] = field(default_factory=dict)
    format: Literal["json_rows", "detail_text", "lap_json"] = "json_rows"

    def lap_mappings(self, tool: str) -> Mapping[str, ActivityRows]:
        return self.lap_groups or (self.rows if tool == LAP_TOOL else {})


# Add entries only after the complete raw tool definitions and responses are verified.
ACTIVITY_TOOL_SPECS: dict[str, ActivityToolSpec] = {}


def verified_activity_tool(tool: str, *, production: bool = False) -> ActivityToolSpec | None:
    specs = PRODUCTION_ACTIVITY_TOOLS if production else ACTIVITY_TOOL_SPECS
    spec = specs.get(tool)
    if (tool not in ACTIVITY_TOOL_SCHEMA_HASHES or spec is None or not spec.full_tool_sha256
            or (spec.format == "json_rows" and not (spec.rows or spec.lap_groups))
            or any(not row.shape.verified or row.shape.tool != tool
                   for row in (*spec.rows.values(), *spec.lap_groups.values()))):
        return None
    return spec


@dataclass(frozen=True, slots=True)
class FieldMap:
    """canonical 字段 → 真实 JSON 键；未确认时为 None。"""

    sport_type: str | None = None
    label_id: str | None = None
    started_at: str | None = None
    duration: str | None = None
    distance: str | None = None
    avg_hr: str | None = None
    calories: str | None = None
    #: 可选的扩展摘要字段；缺失时保持 None，不合成测量。
    max_hr: str | None = None
    avg_pace: str | None = None
    sport_name: str | None = None
    avg_cadence: str | None = None
    avg_power: str | None = None
    avg_stride: str | None = None
    training_load: str | None = None
    status: ContractStatus = "UNVERIFIED"
    evidence: str = EVIDENCE_NO_SAMPLE

    @property
    def verified(self) -> bool:
        return self.status == "VERIFIED"

    def missing_fields(self) -> list[str]:
        required = ("sport_type", "label_id", "started_at", "duration", "distance")
        return [name for name in required if getattr(self, name) is None]


#: 生产默认：没有任何字段名被确认。
DEFAULT_FIELD_MAP = FieldMap()


@dataclass(frozen=True, slots=True)
class LapFieldMap:
    """圈/分段 canonical 字段 → 原始 JSON 键；未确认时为 None。

    与活动摘要分开配置，因为两种响应来自不同工具，字段名不保证一致。
    """

    distance: str | None = None
    duration: str | None = None
    cumulative_time: str | None = None
    avg_pace: str | None = None
    avg_power: str | None = None
    avg_hr: str | None = None
    max_hr: str | None = None
    avg_cadence: str | None = None
    ground_contact_time: str | None = None
    avg_stride: str | None = None
    vertical_oscillation: str | None = None

    @property
    def verified(self) -> bool:
        return self.distance is not None and self.duration is not None


DistanceUnit = Literal["m", "km", "mi", "UNVERIFIED"]
DurationUnit = Literal["s", "ms", "min", "UNVERIFIED"]
TimestampUnit = Literal["s", "ms", "UNVERIFIED"]


@dataclass(frozen=True, slots=True)
class UnitPolicy:
    """单位策略：只有显式声明（并有证据）时才允许换算。"""

    distance_unit: DistanceUnit = "UNVERIFIED"
    duration_unit: DurationUnit = "UNVERIFIED"
    timestamp_unit: TimestampUnit = "UNVERIFIED"
    tz_offset_min: int = 0
    avg_hr_trusted: bool = False
    status: ContractStatus = "UNVERIFIED"
    evidence: str = EVIDENCE_NO_SAMPLE

    @property
    def verified(self) -> bool:
        return self.status == "VERIFIED"

    def unverified_units(self) -> list[str]:
        bad: list[str] = []
        if self.distance_unit == "UNVERIFIED":
            bad.append("distance_unit")
        if self.duration_unit == "UNVERIFIED":
            bad.append("duration_unit")
        if self.timestamp_unit == "UNVERIFIED":
            bad.append("timestamp_unit")
        return bad


#: 生产默认：单位全部未确认，规范化必须拒绝。
UNVERIFIED_POLICY = UnitPolicy()

LIVE_EVIDENCE = "evidence/coros-final-acceptance-20261126: verified COROS CN owner-reads"
PRODUCTION_RECORDS_SHAPE = ShapeSpec(
    "querySportRecords", None, "VERIFIED", LIVE_EVIDENCE, format="records_text",
)
PRODUCTION_RECORDS_FULL_SHA256 = "33c1511109859f89dc8da67e306bea8e11d62d33d8c04514060ac933dc54a21d"
PRODUCTION_FIELD_MAP = FieldMap(
    sport_type="sport_type", label_id="label_id", started_at="start_timestamp",
    duration="duration_s", distance="distance_m", avg_hr="avg_hr_bpm",
    calories="calories_kcal", avg_pace="avg_pace_s_per_km", sport_name="sport_name",
    status="VERIFIED", evidence=LIVE_EVIDENCE,
)
# 0 is the schema's UTC storage offset. The provider did not supply a source offset.
PRODUCTION_UNIT_POLICY = UnitPolicy(
    "m", "s", "s", avg_hr_trusted=True, status="VERIFIED", evidence=LIVE_EVIDENCE,
)
PRODUCTION_ACTIVITY_TOOLS = {
    DETAIL_TOOL: ActivityToolSpec(
        "fea367e552527e2125d1cb96b1dc2486afc63fdc177fb9b10843b11a5454aeea", {},
        format="detail_text",
    ),
    LAP_TOOL: ActivityToolSpec(
        "57c78067ea3500b87bbf40d1b44dd2a9d14f5a73e30548870b522d48e2db2cb0", {},
        format="lap_json",
    ),
}


#: COROS 运动类型码 → 内部 canonical 类型。**只收录工具描述里明确写出的码**；
#: 描述里没有的名字（如自定义/多项目）一律不猜，落到 ``sport_category()`` 的 UNKNOWN。
SPORT_CODE_TO_CATEGORY: dict[int, str] = {
    100: "running",            # outdoor run
    101: "treadmill_running",  # indoor run
    102: "trail_running",      # trail run
    103: "running",            # track run
    104: "hiking",             # hike
    200: "cycling",            # outdoor bike
    201: "cycling",            # indoor bike
    202: "cycling",            # e-bike
    203: "cycling",            # gravel bike
    204: "cycling",            # mountain bike
    205: "cycling",            # mountain e-bike
    299: "cycling",            # helmet bike
    300: "swimming",           # pool swim
    301: "swimming",           # open water swim
    # 2026-12-01 实测补录（records 文本自带英文运动名，不是猜测）：
    #   "401   GPS Cardio"  → 通用 GPS 有氧，归 other
    #   "901   Jump Rope"   → 跳绳（字段里是 Sets 不是 Distance），归 other
    #   "906   Boxing"      → 拳击（无距离），归 other
    #   "1002  Basketball"  → 篮球，归 other（不是跑步，绝不能混进跑量）
    #   "1003  Soccer"      → 足球，归 other
    #   "10001 Multisport"  → 多项运动，归 other
    401: "other",              # GPS cardio
    402: "strength_training",  # strength
    900: "walking",            # walk
    901: "other",              # jump rope
    906: "other",              # boxing
    1002: "other",             # basketball
    1003: "other",             # soccer
    10001: "other",            # multisport
}


def sport_category(code: Any) -> tuple[str | None, str]:
    """返回 ``(内部类型 | None, 状态)``；未收录的码不给猜测结果。"""
    if isinstance(code, bool) or not isinstance(code, int):
        return None, "INVALID_CODE"
    category = SPORT_CODE_TO_CATEGORY.get(code)
    if category is None:
        return None, "UNKNOWN_CODE"
    return category, "DOCUMENTED"


__all__ = [
    "DEFAULT_FIELD_MAP",
    "EVIDENCE_NO_SAMPLE",
    "EVIDENCE_PINNED",
    "EVIDENCE_TOOL_DESCRIPTION",
    "FieldMap",
    "INPUT_SCHEMA_EVIDENCE",
    "LapFieldMap",
    "PINNED_SCHEMA_HASHES",
    "SHAPES",
    "SPORT_CODE_TO_CATEGORY",
    "ShapeSpec",
    "UNVERIFIED_POLICY",
    "UnitPolicy",
    "sport_category",
]
