"""Garmin MCP 契约（工具白名单、响应形状、字段映射、类型与单位）。

**证据来源**（本轮只读核验，未发起任何真实 Garmin 请求）：
- 上游实现：https://github.com/Taxuspt/garmin_mcp
  - L175-284 `get_activities_by_date`：参数 `start_date/end_date/activity_type/page/page_size`，
    返回 `{"count","page","page_size","has_more","date_range","activities":[...],"next_page"?}`
    的 **JSON 字符串**（`json.dumps(..., indent=2)`），每条活动收敛为固定键
    `id/name/type/event_type/start_time/distance_meters/duration_seconds/calories/
    avg_hr_bpm/max_hr_bpm/steps/elevation_gain_meters/elevation_loss_meters`
    （值为 None 的键被剔除）。
  - L336-435 `get_activity`：单条详情，键名同上并扩展
    `start_time_local/start_time_gmt/moving_duration_seconds/avg_cadence/...`。
  - L665-750 `get_activity_splits`：`{"activity_id","lap_count","laps":[...]}`。
- 工具唯一性与只读标记：`src/garmin_mcp/tool_annotations.py` 的 `READ_ONLY_TOOLS`
  显式列出上述只读工具并返回 `readOnlyHint=True`。

**证据强度说明**：以上是"服务端收敛代码"证据，不是"真实响应样本"证据。
即：字段名与单位是服务端代码里写死的（`distance_meters` 来自 Garmin 的 `distance`，
`duration_seconds` 来自 `duration`），但没有一条真实的 MCP 往返被记录。
真实值域（例如 `duration` 是否含暂停、`start_time` 的格式）仍需一次受授权的真实
调用核对，本轮以 fake 响应验证协议与适配逻辑，并如实标注为"待真实请求验证"。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field

#: 证据常量（任何"已确认"的断言都必须能指回这里）。
EVIDENCE_LIST = "garmin_mcp-main/src/garmin_mcp/activity_management.py L175-284（get_activities_by_date 收敛输出）"
EVIDENCE_DETAIL = "garmin_mcp-main/src/garmin_mcp/activity_management.py L336-435（get_activity 收敛输出）"
EVIDENCE_SPLITS = "garmin_mcp-main/src/garmin_mcp/activity_management.py L665-750（get_activity_splits）"
EVIDENCE_ANNOTATIONS = "garmin_mcp-main/src/garmin_mcp/tool_annotations.py READ_ONLY_TOOLS"
EVIDENCE_NO_REAL_CALL = "无真实响应样本：本轮未获授权发起 Garmin 请求，仅以本地源码 + fake 响应验证"

#: T10-A1 的源码证据（只读核验，未发起真实请求）。
#: 注意：这些是服务端“收敛后”的字段名，不是真实响应样本。
EVIDENCE_T10_STATUS = (
    "garmin_mcp-main/src/garmin_mcp/training.py L957-1080"
    "（get_training_status 收敛输出；training_status=原始状态值，"
    "training_status_feedback=原始反馈短语）"
)
EVIDENCE_T10_TREND = (
    "garmin_mcp-main/src/garmin_mcp/training.py L1240-1372"
    "（get_training_load_trend 收敛输出；training_status=原始反馈短语，"
    "training_status_code=原始状态码；最大 90 天）"
)
EVIDENCE_T10_ANNOTATIONS = (
    "garmin_mcp-main/src/garmin_mcp/tool_annotations.py READ_ONLY_TOOLS"
    "（get_training_status / get_training_load_trend 均为 readOnlyHint=True）"
)

#: 现有活动链路白名单：保持不变，避免改变既有同步行为。
READ_TOOLS: tuple[str, ...] = (
    "get_activities_by_date",
    "get_activity",
    "get_activity_splits",
)

# 历史 tools/list 和本机源码均提供该可选工具；每次同步按当前服务能力启用。
FIT_TOOL = "get_activity_fit_data"
FIT_TOOL_FINGERPRINT = "696aacdae43abdca3134c2458707d4af29062f4fb258af3d52b2c9b717ff52b2"

#: T10-A1 独立只读工具集：不并入 READ_TOOLS，避免连接校验突然要求旧数据源
#: 必须具备训练负荷工具。T10 方法在调用前单独执行这套门禁。
T10_READ_TOOLS: tuple[str, ...] = (
    "get_training_status",
    "get_training_load_trend",
)

#: T10 单工具最大日期窗口（服务端源码 L1257 明确 MAX_DAYS=90）。
T10_MAX_TREND_DAYS = 90
T10_TREND_CONTAINER: tuple[str, ...] = ("trend",)

#: R4 活动同步的授权窗口策略（R4-C1 新增，见 docs/R4_C1_STATIC_REMEDIATION_REPORT.md）。
#: - 窗口 padding 固定 0：7 天授权窗口就是 7 天，不再前后各放宽 1 天；
#: - 活动条数硬上限 10：这是来源侧策略常量，装配点无法把它调高（adapter 内部还会再钳一次）。
#: 这两个值属于"授权边界"，不是可调参数：任何配置都不能放宽它们。
R4_WINDOW_PAD_DAYS = 0
R4_MAX_ACTIVITIES = 10

#: 已核验工具的安全基线（来源：evidence/r4_b/tools_contract.json 的真实 annotations）。
#: 逐调用门禁在缺少 live tools/list 结果时回落到本表；表里没有的工具一律拒绝。
TOOL_SAFETY: dict[str, dict[str, bool]] = {
    "get_activities_by_date": {"read_only": True, "destructive": False},
    "get_activity": {"read_only": True, "destructive": False},
    "get_activity_splits": {"read_only": True, "destructive": False},
    "get_training_status": {"read_only": True, "destructive": False},
    "get_training_load_trend": {"read_only": True, "destructive": False},
    "get_devices": {"read_only": True, "destructive": False},
}

#: 指纹中不参与计算的自由文本键（描述性文字变化不应让门禁误报）。
_FP_IGNORED_KEYS = frozenset({"title", "description", "$comment", "examples"})


def _canonical_schema(node: object) -> object:
    """递归规范化 JSON Schema 片段：保留 anyOf / 数值边界 / pattern 等约束。"""
    if isinstance(node, Mapping):
        out: dict[str, object] = {}
        for key in sorted(node):
            if key in _FP_IGNORED_KEYS:
                continue
            value = node[key]
            if key == "anyOf" and isinstance(value, list):
                variants = [_canonical_schema(item) for item in value]
                out[key] = sorted(
                    variants,
                    key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True),
                )
            else:
                out[key] = _canonical_schema(value)
        return out
    if isinstance(node, list):
        return [_canonical_schema(item) for item in node]
    return node


def fingerprint_tool(tool: Mapping[str, object]) -> str:
    """Garmin 专用工具指纹：比 ``coros_gate.sanitize_tool`` 覆盖更多输入约束。

    与 COROS 的 ``schema_hash`` 故意分开：
    - COROS 的指纹已被 Spike 审批钉住，算法不得改动；
    - Garmin 需要能发现 ``anyOf`` 组成、``minimum``/``maximum``/``pattern`` 的变化，
      因此额外保留这些结构约束（仅忽略 title/description 等自由文本）。
    """
    schema = tool.get("inputSchema")
    schema = schema if isinstance(schema, Mapping) else {}
    properties = schema.get("properties")
    properties = properties if isinstance(properties, Mapping) else {}
    annotations = tool.get("annotations")
    annotations = annotations if isinstance(annotations, Mapping) else {}
    canonical = {
        "name": tool.get("name"),
        "required": sorted(schema.get("required") or []),
        "properties": {
            name: _canonical_schema(properties[name]) for name in sorted(properties)
        },
        "annotations": {
            "readOnlyHint": annotations.get("readOnlyHint"),
            "destructiveHint": annotations.get("destructiveHint"),
        },
    }
    text = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


#: 已核验工具的结构指纹（由 ``fingerprint_tool`` 对 R4-B 真实 ``tools/list`` 条目计算）。
#: 服务端 Schema 漂移时逐调用门禁会失败关闭，而不是带着错误契约继续调用。
PINNED_FINGERPRINTS: dict[str, str] = {
    "get_activities_by_date": "c9f5419757b3fbf44002bb89bd3ddf56c79ed045c0afeef4835e31b02f0f505d",
    "get_activity": "c20bc43f800457a45c4348e2d08657af9ef7672030e9dadee46b8b421947416d",
    "get_activity_splits": "83e9e58347407c157bced10214b23f4dc7aa2a2f117e07419c12bffb27bd775e",
    "get_training_status": "51806c01e9afe487081df1e326971da476fadbf204a41eeb9cb30058cb779e16",
    "get_training_load_trend": "fc78c41cd9613a6f545f86813e57f98727fea81ad09fab888527a07944c43fd6",
    "get_devices": "1d34611d976c4cc650eeade44784ceed64b878492eb45c4f2c816d9634a42010",
}

#: get_training_status 收敛对象允许的键（源码 L1014-1075）。
T10_STATUS_ALLOWED_KEYS: tuple[str, ...] = (
    "date",
    "reporting_device_id",
    "reporting_device_name",
    "load_device_id",
    "training_status",
    "training_status_feedback",
    "sport",
    "fitness_trend",
    "vo2_max",
    "vo2_max_precise",
    "cycling_vo2_max",
    "cycling_vo2_max_precise",
    "monthly_load_aerobic_low",
    "monthly_load_aerobic_high",
    "monthly_load_anaerobic",
    "training_balance_feedback",
    "acute_load",
    "chronic_load",
    "load_ratio",
    "acwr_status",
    "acwr_percent",
    "optimal_chronic_load_min",
    "optimal_chronic_load_max",
    "acute_load_source",
    "acute_load_unavailable_reason",
    "load_source",
    "load_unavailable_reason",
)

#: 状态对象必须能定位到一天；状态值本身允许缺失（缺失时由调用方标记 insufficient）。
T10_STATUS_REQUIRED_KEYS: tuple[str, ...] = ("date",)
T10_STATUS_MARKERS: tuple[str, ...] = ("training_status", "training_status_feedback")

#: get_training_load_trend 根对象（源码 L1367-1372）。
T10_TREND_ALLOWED_KEYS: tuple[str, ...] = (
    "start_date",
    "end_date",
    "days_with_data",
    "trend",
)
T10_TREND_REQUIRED_KEYS: tuple[str, ...] = (
    "start_date",
    "end_date",
    "days_with_data",
    "trend",
)

#: get_training_load_trend 的 trend[] 日项（源码 L1296-1359）。
T10_TREND_ENTRY_ALLOWED_KEYS: tuple[str, ...] = (
    "date",
    "reporting_device_id",
    "reporting_device_name",
    "atl",
    "ctl",
    "tsb",
    "acwr",
    "acwr_status",
    "acwr_percent",
    "optimal_chronic_load_min",
    "optimal_chronic_load_max",
    "training_status",
    "training_status_code",
    "fitness_trend",
    "vo2_max",
    "readiness_error",
    "atl_source",
    "atl_unavailable_reason",
)
T10_TREND_ENTRY_REQUIRED_KEYS: tuple[str, ...] = ("date",)

#: 两个工具的字段命名**不一致**，这里显式分开，绝不能混用：
#: - status: training_status 是原始状态值；training_status_feedback 是原始反馈短语。
#: - trend:  training_status 是原始反馈短语；training_status_code 是原始状态码。
T10_STATUS_FIELD_MAP: dict[str, str] = {
    "raw_status_code": "training_status",
    "raw_status_name": "training_status_feedback",
    "acute_load": "acute_load",
    "chronic_load": "chronic_load",
    "load_ratio": "load_ratio",
    "acwr_status": "acwr_status",
    "acwr_percent": "acwr_percent",
    "optimal_chronic_load_min": "optimal_chronic_load_min",
    "optimal_chronic_load_max": "optimal_chronic_load_max",
}
T10_TREND_FIELD_MAP: dict[str, str] = {
    "raw_status_code": "training_status_code",
    "raw_status_name": "training_status",
    "acute_load": "atl",
    "chronic_load": "ctl",
    "load_ratio": "acwr",
    "acwr_status": "acwr_status",
    "acwr_percent": "acwr_percent",
    "optimal_chronic_load_min": "optimal_chronic_load_min",
    "optimal_chronic_load_max": "optimal_chronic_load_max",
}

#: 缺失时保留 None，绝不填 0。
T10_STATUS_LOAD_FIELDS: tuple[str, ...] = (
    "acute_load",
    "chronic_load",
    "load_ratio",
    "acwr_status",
    "acwr_percent",
    "optimal_chronic_load_min",
    "optimal_chronic_load_max",
)
T10_TREND_LOAD_FIELDS: tuple[str, ...] = (
    "atl",
    "ctl",
    "acwr",
    "acwr_status",
    "acwr_percent",
    "optimal_chronic_load_min",
    "optimal_chronic_load_max",
)

#: 列表工具的响应容器路径（根对象下的 `activities` 数组）。
LIST_CONTAINER: tuple[str, ...] = ("activities",)
DETAIL_CONTAINER: tuple[str, ...] = ()  # 详情是根对象，不是数组

#: 服务端未返回该字段时的判定：单条记录必须能独立失败，不拖垮整批。
REQUIRED_FIELDS: tuple[str, ...] = (
    "id", "type", "start_time", "distance_meters", "duration_seconds",
)

#: canonical 字段 → Garmin 收敛键（不在本表里的键进入 raw_extras，不丢但不参与标准化）。
FIELD_MAP: dict[str, str] = {
    "id": "id",
    "name": "name",
    "type": "type",
    "event_type": "event_type",
    "start_time": "start_time",
    "distance": "distance_meters",
    "duration": "duration_seconds",
    "avg_hr": "avg_hr_bpm",
    "max_hr": "max_hr_bpm",
    "calories": "calories",
    "steps": "steps",
    "elevation_gain": "elevation_gain_meters",
    "elevation_loss": "elevation_loss_meters",
}

#: Garmin `typeKey` → 内部 canonical 类型。
#: 未收录的 typeKey 不拒绝记录，落 `other` 并附告警（拒绝会丢真实训练数据；
#: 与 COROS 的"未知运动码直接拒绝"不同，因为 COROS 的运动码同时决定单位语义，
#: 而 Garmin 的距离/时长单位与运动类型无关）。
SPORT_TYPE_MAP: dict[str, str] = {
    "running": "running",
    "track_running": "running",
    "virtual_run": "treadmill_running",
    "indoor_running": "treadmill_running",
    "treadmill_running": "treadmill_running",
    "trail_running": "trail_running",
    "ultra_run": "trail_running",
    "hiking": "hiking",
    "mountaineering": "hiking",
    "walking": "walking",
    "casual_walking": "walking",
    "speed_walking": "walking",
    "cycling": "cycling",
    "road_biking": "cycling",
    "indoor_cycling": "cycling",
    "mountain_biking": "cycling",
    "gravel_cycling": "cycling",
    "cyclocross": "cycling",
    "swimming": "swimming",
    "lap_swimming": "swimming",
    "open_water_swimming": "swimming",
    "strength_training": "strength_training",
    "cross_training": "strength_training",
}


def normalize_sport_type(type_key: object) -> tuple[str, bool]:
    """返回 ``(canonical 类型, 是否未知)``；未知一律落 ``other``，不做猜测性归类。"""
    if type_key is None:
        return "other", True
    key = str(type_key).strip().lower()
    mapped = SPORT_TYPE_MAP.get(key)
    if mapped is None:
        return "other", True
    return mapped, False


#: 单位策略：字段名本身已声明单位（服务端代码 `distance_meters` / `duration_seconds`）。
#: `start_time` 是设备本地时间字符串（`startTimeLocal`），**不含时区**，
#: 因此时区偏移必须由数据源配置提供，缺失时拒绝该批记录而不是猜 +08:00。
UNIT_POLICY_NOTE = "distance=meters, duration=seconds, start_time=local wall-clock(无时区)"


@dataclass(frozen=True, slots=True)
class ResponseShape:
    """一个工具的响应形状声明。"""

    tool: str
    container: tuple[str, ...]
    is_list: bool
    evidence: str
    verified: bool = True
    allowed_keys: tuple[str, ...] = ()
    required_keys: tuple[str, ...] = ()

    def note(self) -> str:
        return f"{self.tool}: {'list' if self.is_list else 'object'} @ {self.container or 'root'}｜{self.evidence}"


SHAPES: dict[str, ResponseShape] = {
    "get_activities_by_date": ResponseShape(
        "get_activities_by_date", LIST_CONTAINER, True, EVIDENCE_LIST
    ),
    "get_activity": ResponseShape("get_activity", DETAIL_CONTAINER, False, EVIDENCE_DETAIL),
    "get_activity_splits": ResponseShape(
        "get_activity_splits", ("laps",), True, EVIDENCE_SPLITS
    ),
    FIT_TOOL: ResponseShape(
        FIT_TOOL, ("records",), True, "activity_analysis.py: get_activity_fit_data(include_records=True)"
    ),
}

#: T10 形状：`verified=False` 是刻意的——没有真实响应样本，生产门禁不得把它当已验收。
T10_SHAPES: dict[str, ResponseShape] = {
    "get_training_status": ResponseShape(
        tool="get_training_status",
        container=(),
        is_list=False,
        evidence=EVIDENCE_T10_STATUS,
        verified=False,
        allowed_keys=T10_STATUS_ALLOWED_KEYS,
        required_keys=T10_STATUS_REQUIRED_KEYS,
    ),
    "get_training_load_trend": ResponseShape(
        tool="get_training_load_trend",
        container=T10_TREND_CONTAINER,
        is_list=True,
        evidence=EVIDENCE_T10_TREND,
        verified=False,
        allowed_keys=T10_TREND_ALLOWED_KEYS,
        required_keys=T10_TREND_REQUIRED_KEYS,
    ),
}


@dataclass(frozen=True, slots=True)
class GarminContract:
    """契约聚合：证据、工具、映射都从这里取，适配器不再自己硬编码。"""

    tools: tuple[str, ...] = READ_TOOLS
    field_map: dict[str, str] = field(default_factory=lambda: dict(FIELD_MAP))
    shapes: dict[str, ResponseShape] = field(default_factory=lambda: dict(SHAPES))
    evidence: tuple[str, ...] = (EVIDENCE_LIST, EVIDENCE_DETAIL, EVIDENCE_SPLITS,
                                 EVIDENCE_ANNOTATIONS, EVIDENCE_NO_REAL_CALL)
    t10_tools: tuple[str, ...] = T10_READ_TOOLS
    t10_shapes: dict[str, ResponseShape] = field(default_factory=lambda: dict(T10_SHAPES))
    t10_status_field_map: dict[str, str] = field(
        default_factory=lambda: dict(T10_STATUS_FIELD_MAP)
    )
    t10_trend_field_map: dict[str, str] = field(
        default_factory=lambda: dict(T10_TREND_FIELD_MAP)
    )


CONTRACT = GarminContract()


__all__ = [
    "CONTRACT",
    "DETAIL_CONTAINER",
    "EVIDENCE_ANNOTATIONS",
    "EVIDENCE_DETAIL",
    "EVIDENCE_LIST",
    "EVIDENCE_NO_REAL_CALL",
    "EVIDENCE_SPLITS",
    "EVIDENCE_T10_ANNOTATIONS",
    "EVIDENCE_T10_STATUS",
    "EVIDENCE_T10_TREND",
    "FIELD_MAP",
    "GarminContract",
    "LIST_CONTAINER",
    "PINNED_FINGERPRINTS",
    "R4_MAX_ACTIVITIES",
    "R4_WINDOW_PAD_DAYS",
    "READ_TOOLS",
    "REQUIRED_FIELDS",
    "ResponseShape",
    "SHAPES",
    "SPORT_TYPE_MAP",
    "T10_MAX_TREND_DAYS",
    "T10_READ_TOOLS",
    "T10_SHAPES",
    "T10_STATUS_ALLOWED_KEYS",
    "T10_STATUS_FIELD_MAP",
    "T10_STATUS_LOAD_FIELDS",
    "T10_STATUS_MARKERS",
    "T10_STATUS_REQUIRED_KEYS",
    "T10_TREND_ALLOWED_KEYS",
    "T10_TREND_CONTAINER",
    "T10_TREND_ENTRY_ALLOWED_KEYS",
    "T10_TREND_ENTRY_REQUIRED_KEYS",
    "T10_TREND_FIELD_MAP",
    "T10_TREND_LOAD_FIELDS",
    "T10_TREND_REQUIRED_KEYS",
    "TOOL_SAFETY",
    "UNIT_POLICY_NOTE",
    "fingerprint_tool",
    "normalize_sport_type",
]
