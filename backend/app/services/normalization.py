"""NormalizationService：各来源原始记录 → 统一模型字段。

边界（docs/01 §9、docs/02 §2）：
- 只做字段映射、单位换算、时间归一、类型映射与基础校验；
- 不查库、不去重、不落库（去重与入库由 SyncService / ImportService 复用同一管线）；
- 平台专有字段名只允许出现在本模块的映射表与适配器内。
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Callable

from app.core.hr import parse_hr_bpm

# 活动子结构（T06）统一单位约定：
# pace = 秒/公里；hr = bpm；elev = 米；cadence = 步/分钟；gps = 十进制度 + 米制海拔。
STREAM_TYPES: tuple[str, ...] = ("gps", "pace", "hr", "elev", "cadence")
MAX_STREAM_POINTS = 200_000

# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class RawRecord:
    """适配器输出的原始记录（未标准化）。"""

    source_type: str
    source_record_id: str
    payload: dict[str, Any]
    source_name: str | None = None
    fetched_at: datetime | None = None

    def get(self, key: str, default: Any = None) -> Any:
        return self.payload.get(key, default)


def _number_or_none(value: Any, *, field_name: str) -> float | None:
    """数值字段宽松解析：None/空串 → None，数字与数字字符串 → float，其余报错。

    P2-02：非空数值必须是有限数，NaN / Infinity 一律拒绝（None 仍表示缺失）。
    """
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    if isinstance(value, bool):
        raise NormalizationError(f"字段不接受布尔值: {value!r}", field_name=field_name)
    if isinstance(value, (int, float, Decimal)):
        number = float(value)
    else:
        try:
            number = float(str(value).strip())
        except ValueError as exc:
            raise NormalizationError(f"无法解析数值: {value!r}", field_name=field_name) from exc
    if not math.isfinite(number):
        raise NormalizationError(f"字段必须为有限数值: {value!r}", field_name=field_name)
    return number


def _seconds_int(value: Any, *, field_name: str = "duration_s") -> int:
    """秒数统一转换（P2-05）：直接构造与 build_laps 共用 round，禁止截断。"""
    if isinstance(value, bool):
        raise NormalizationError(f"字段不接受布尔值: {value!r}", field_name=field_name)
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise NormalizationError(f"无法解析秒数: {value!r}", field_name=field_name) from exc
    if not math.isfinite(number):
        raise NormalizationError(f"字段必须为有限数值: {value!r}", field_name=field_name)
    return int(round(number))


def _int_or_none_strict(value: Any, *, field_name: str) -> int | None:
    number = _number_or_none(value, field_name=field_name)
    if number is None:
        return None
    if number != int(number):
        raise NormalizationError(f"字段必须为整数: {value!r}", field_name=field_name)
    return int(number)


@dataclass(slots=True)
class LapRecord:
    """一个训练分段（对应 `activity_laps`，字段与 ORM 一一对应）。

    单位：distance_m 米、duration_s 秒、avg_pace_s_per_km 秒/公里、心率 bpm、爬升米。
    """

    lap_index: int
    distance_m: float
    duration_s: int
    avg_pace_s_per_km: float | None = None
    avg_hr: int | None = None
    max_hr: int | None = None
    elevation_gain_m: float | None = None

    def __post_init__(self) -> None:
        if self.lap_index < 1:
            raise NormalizationError("lap_index 必须从 1 开始", field_name="lap_index")
        self.distance_m = float(self.distance_m)
        # P2-05：与 build_laps 统一为 round 后再取整，避免两条路径一条截断一条四舍五入。
        self.duration_s = _seconds_int(self.duration_s, field_name="duration_s")
        if not math.isfinite(self.distance_m):
            raise NormalizationError("distance_m 必须为有限数值", field_name="distance_m")
        if self.distance_m < 0:
            raise NormalizationError("distance_m 不能为负", field_name="distance_m")
        if self.duration_s < 0:
            raise NormalizationError("duration_s 不能为负", field_name="duration_s")
        if self.avg_pace_s_per_km is not None:
            self.avg_pace_s_per_km = float(self.avg_pace_s_per_km)
            if not math.isfinite(self.avg_pace_s_per_km):
                raise NormalizationError("avg_pace_s_per_km 必须为有限数值", field_name="avg_pace_s_per_km")
            if self.avg_pace_s_per_km <= 0:
                raise NormalizationError("avg_pace_s_per_km 必须为正", field_name="avg_pace_s_per_km")
        for name in ("avg_hr", "max_hr"):
            value = getattr(self, name)
            if value is not None:
                setattr(self, name, int(value))
                if getattr(self, name) < 0:
                    raise NormalizationError(f"{name} 不能为负", field_name=name)
        if self.elevation_gain_m is not None:
            self.elevation_gain_m = float(self.elevation_gain_m)
            if not math.isfinite(self.elevation_gain_m):
                raise NormalizationError("elevation_gain_m 必须为有限数值", field_name="elevation_gain_m")


@dataclass(slots=True)
class StreamRecord:
    """一个采样点（对应 `activity_streams`）。

    - `sample_index` 按每种 Stream 的原始顺序从 0 生成，降采样后仍保留原值；
    - `t_offset_s` 为相对活动开始的秒数，缺失就是缺失，不补 0；
    - gps 必须有 lat/lon（altitude_m 可选），其余类型必须有 value 且地理字段为空。
    """

    stream_type: str
    sample_index: int
    t_offset_s: int | None = None
    value: float | None = None
    lat: float | None = None
    lon: float | None = None
    altitude_m: float | None = None

    def __post_init__(self) -> None:
        if self.stream_type not in STREAM_TYPES:
            raise NormalizationError(
                f"不支持的 stream_type: {self.stream_type!r}（仅允许 {STREAM_TYPES}）",
                field_name="stream_type",
            )
        self.sample_index = int(self.sample_index)
        if self.sample_index < 0:
            raise NormalizationError("sample_index 必须从 0 开始", field_name="sample_index")
        if self.t_offset_s is not None:
            self.t_offset_s = int(self.t_offset_s)
            if self.t_offset_s < 0:
                raise NormalizationError("t_offset_s 不能为负", field_name="t_offset_s")
        if self.value is not None:
            self.value = float(self.value)
        if self.lat is not None:
            self.lat = float(self.lat)
        if self.lon is not None:
            self.lon = float(self.lon)
        if self.altitude_m is not None:
            self.altitude_m = float(self.altitude_m)

        # P2-02：所有非空浮点字段必须是有限数；None 仍表示合法的缺失。
        for name in ("value", "lat", "lon", "altitude_m"):
            number = getattr(self, name)
            if number is not None and not math.isfinite(number):
                raise NormalizationError(f"{name} 必须为有限数值", field_name=name)
        if self.lat is not None and not -90.0 <= self.lat <= 90.0:
            raise NormalizationError("lat 超出 [-90, 90]", field_name="lat")
        if self.lon is not None and not -180.0 <= self.lon <= 180.0:
            raise NormalizationError("lon 超出 [-180, 180]", field_name="lon")

        if self.stream_type == "gps":
            if self.lat is None or self.lon is None:
                raise NormalizationError("gps 采样点必须同时提供 lat 与 lon", field_name="lat")
            if self.value is not None:
                raise NormalizationError("gps 采样点不应携带 value", field_name="value")
        else:
            if self.value is None:
                raise NormalizationError(
                    f"{self.stream_type} 采样点必须提供 value", field_name="value"
                )
            if self.lat is not None or self.lon is not None or self.altitude_m is not None:
                raise NormalizationError(
                    f"{self.stream_type} 采样点不应携带地理坐标字段", field_name="lat"
                )


@dataclass(slots=True)
class NormalizedRecord:
    """标准化后的统一模型字段（未落库）。"""

    source_type: str
    source_record_id: str
    activity_type: str
    started_at: datetime  # UTC aware
    tz_offset_min: int
    duration_s: int
    distance_m: float
    moving_duration_s: int | None = None
    avg_hr: int | None = None
    max_hr: int | None = None
    elevation_gain_m: float | None = None
    elevation_loss_m: float | None = None
    calories: int | None = None
    title: str | None = None
    note: str | None = None
    avg_pace_s_per_km: float | None = None
    best_pace_s_per_km: float | None = None
    #: Summary values used for source versioning when COROS enrichment fills missing values.
    source_summary_metrics: dict[str, int | float | None] | None = None
    #: 来源特有、无独立 Activity 列但已标准化单位的摘要指标；null=缺失或零值不可信。
    avg_cadence_spm: int | None = None
    avg_power_w: float | None = None
    avg_stride_m: float | None = None
    training_load: float | None = None
    raw_extras: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    hr_warnings: list[tuple[str, str]] = field(default_factory=list)
    unmapped_fields: list[str] = field(default_factory=list)
    # T06：None = 来源没有提供；[] = 来源明确提供了空数据。两者语义不同，不得合并。
    laps: list[LapRecord] | None = None
    #: 同一活动的多套圈分组（例如 4×1km 与 10×400m）；不得合并成一串连续圈。
    lap_groups: dict[str, list[LapRecord]] | None = None
    lap_group_primary: str | None = None
    #: 与 lap_groups 同序的来源专属圈字段（功率/步频/触地/步幅/垂直振幅等）。
    lap_group_extras: dict[str, list[dict[str, Any]]] | None = None
    streams: list[StreamRecord] | None = None
    #: 原始来源载荷（只写入 activity_sources.raw_payload；不参与来源版本哈希）。
    source_payload: dict[str, Any] | None = None
    is_simulated: bool = False

    @property
    def record_hash(self) -> str:
        """内容指纹（D-14）：无平台 ID 时的去重兜底。"""
        import hashlib

        basis = (
            f"{self.activity_type}|{self.started_at.isoformat()}|"
            f"{self.duration_s}|{round(self.distance_m, 1)}"
        )
        if self.is_simulated:
            basis = "simulated|" + basis
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()


class NormalizationError(ValueError):
    """标准化失败：字段缺失或无法换算。"""

    def __init__(self, message: str, *, field_name: str | None = None) -> None:
        super().__init__(message)
        self.field_name = field_name


def _parse_simulation_flag(value: Any) -> bool:
    if value is None:
        return False
    if type(value) is bool:
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        flag = value.strip().lower()
        if flag in ("", "false", "0"):
            return False
        if flag in ("true", "1"):
            return True
    raise NormalizationError("is_simulated 必须是 true、false、1 或 0", field_name="is_simulated")


# ---------------------------------------------------------------------------
# 单位与时间换算
# ---------------------------------------------------------------------------

_PACE_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
_DURATION_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}(?:\.\d+)?))?$")
_DISTANCE_WITH_UNIT_RE = re.compile(r"^\s*\d+(?:\.\d+)?\s*(km|m|mi|公里|千米|米|英里)\s*$", re.IGNORECASE)
_PLACEHOLDER_VALUES = {"--", "—", "-", "n/a", "na", "null", "none"}


def is_placeholder_value(value: Any) -> bool:
    """Garmin 等平台用 `--` / `N/A` 表示空值；可选字段按缺失处理。"""
    return isinstance(value, str) and value.strip().lower() in _PLACEHOLDER_VALUES



def has_distance_unit(value: Any) -> bool:
    """单元格自带距离单位（如 '5.2 km'）时为真；纯数字视为未确认单位。"""
    return bool(isinstance(value, str) and _DISTANCE_WITH_UNIT_RE.match(value))


def seconds_from_any(value: Any) -> int:
    """秒：支持 int/float 秒、'HH:MM:SS'、'MM:SS'、'3600s'，允许末位小数秒。"""
    if value is None or value == "":
        raise NormalizationError("时长字段为空", field_name="duration_s")
    if isinstance(value, (int, float, Decimal)):
        return int(round(float(value)))
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    match = _DURATION_RE.match(text)
    if match:
        h, m, s = match.group(1), match.group(2), match.group(3)
        if s is None:
            return int(h) * 60 + int(round(float(m)))
        return int(h) * 3600 + int(m) * 60 + int(round(float(s)))
    try:
        return int(float(text))
    except ValueError as exc:
        raise NormalizationError(f"无法解析时长: {value!r}", field_name="duration_s") from exc


def meters_from_distance(value: Any, unit_hint: str | None = None) -> float:
    """距离：带 km/公里/英里 单位或按 unit_hint 换算为米。"""
    if value is None or value == "":
        raise NormalizationError("距离字段为空", field_name="distance_m")
    if isinstance(value, (int, float, Decimal)):
        number = float(value)
        text = ""
    else:
        text = str(value).strip().lower().replace(" ", "")
        match = re.match(r"^([0-9.,]+)([a-z\u4e00-\u9fff]*)$", text)
        if not match:
            raise NormalizationError(f"无法解析距离: {value!r}", field_name="distance_m")
        number_text = match.group(1)
        text = match.group(2)
        # 单位确认后决定逗号语义：km/mi 的“2,320”是小数逗号（2.320 km），
        # 米的“2,320”是千分位（2320 m）；不在这里猜单位，只服从用户已确认的单位。
        unit_for_number = text or (unit_hint or "m").lower()
        if "," in number_text:
            if unit_for_number in ("km", "公里", "千米", "mi", "英里") and number_text.count(",") == 1:
                number_text = number_text.replace(",", ".")
            else:
                number_text = number_text.replace(",", "")
        number = float(number_text)

    unit = text or (unit_hint or "m").lower()
    # Garmin 导出中，间歇/分段距离会以「110」这类无小数、无千分位的整数米出现，
    # 而同列其余值用「2.320」/「11.00」表示公里。仅当用户已确认公里、且值为
    # 100–999 的三位裸整数时按米解释，避免把 110 米误读成 110 公里。
    if (
        unit in ("km", "公里", "千米")
        and isinstance(value, str)
        and re.fullmatch(r"\d{3}", value.strip())
        and 100 <= int(value.strip()) < 1000
    ):
        unit = "m"

    if unit in ("km", "公里", "千米"):
        return round(number * 1000.0, 2)
    if unit in ("mi", "mile", "miles", "英里"):
        return round(number * 1609.344, 2)
    if unit in ("m", "米", "meter", "meters", ""):
        return round(number, 2)
    raise NormalizationError(f"未知距离单位: {unit}", field_name="distance_m")


def pace_to_seconds_per_km(value: Any) -> float:
    """配速：'5:30'、'330'（秒/km）、'5:30/km'、小数分钟 → 秒/公里。"""
    if value is None or value == "":
        raise NormalizationError("配速字段为空", field_name="avg_pace_s_per_km")
    if isinstance(value, (int, float, Decimal)):
        number = float(value)
        # <60 视为分钟/公里，>=60 视为秒/公里
        return round(number * 60.0, 2) if number < 60 else round(number, 2)
    text = str(value).strip().lower().replace("/km", "").replace("每公里", "")
    match = _PACE_RE.match(text)
    if not match:
        try:
            return pace_to_seconds_per_km(float(text))
        except ValueError as exc:
            raise NormalizationError(f"无法解析配速: {value!r}", field_name="avg_pace_s_per_km") from exc
    minutes, seconds = int(match.group(1)), int(match.group(2))
    return round(minutes * 60 + seconds, 2)


def parse_datetime(value: Any, tz_offset_min: int = 0) -> datetime:
    """时间：ISO 8601 / 'YYYY-MM-DD HH:MM:SS' → UTC aware。无时区按 tz_offset_min 解释。"""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d", "%Y-%m-%d"):
                try:
                    dt = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
            else:
                raise NormalizationError(f"无法解析时间: {value!r}", field_name="started_at")
    else:
        raise NormalizationError("开始时间为空", field_name="started_at")

    if dt.tzinfo is None:
        # 无时区信息：按来源给出的 tz_offset_min（分钟，东为正）换算到 UTC
        dt = dt.replace(tzinfo=UTC) - timedelta(minutes=tz_offset_min)
    return dt.astimezone(UTC)


def explicit_tz_offset_minutes(value: Any) -> int | None:
    """原始时间自带显式时区偏移时返回其分钟数，否则返回 None。

    只用于"这段文本是否声明了时区"，不参与换算本身（换算仍由 ``parse_datetime`` 完成）。
    """
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            # 其余受支持格式（%Y-%m-%d …）本身不携带时区
            return None
    else:
        return None
    offset = dt.utcoffset()
    return None if offset is None else int(offset.total_seconds() // 60)


def row_tz_offset_minutes(source_type: str, payload: Any) -> int | None:
    """读取行内时区偏移列（按来源别名表），无该列或为空时返回 None。"""
    if not isinstance(payload, dict):
        return None
    try:
        aliases = get_normalization_service().field_aliases(source_type)
    except NormalizationError:
        return None
    for alias in aliases.get("tz_offset_min", ()):
        if alias in payload and payload[alias] not in (None, ""):
            value = int_or_none(payload[alias])
            if value is not None:
                return value
    return None


def effective_tz_offset_minutes(
    value: Any, *, row_offset_min: int | None, fallback_min: int
) -> int:
    """时区有效偏移：显式偏移 > 行内偏移列 > 调用方解析结果。"""
    explicit = explicit_tz_offset_minutes(value)
    if explicit is not None:
        return explicit
    if row_offset_min is not None:
        return row_offset_min
    return fallback_min


def _clean_text(value: Any) -> str | None:
    """展示文本归一：None / 空白串 → None，其余去首尾空白。"""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def int_or_none(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(round(float(str(value).strip().rstrip("bpm"))))
    except (TypeError, ValueError):
        return None


def float_or_none(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# 训练类型映射
# ---------------------------------------------------------------------------

ACTIVITY_TYPES = (
    "running",
    "trail_running",
    "treadmill_running",
    "cycling",
    "swimming",
    "walking",
    "hiking",
    "strength_training",
    "other",
)

_ACTIVITY_TYPE_MAP: dict[str, str] = {
    "run": "running",
    "running": "running",
    "跑步": "running",
    "操场跑步": "running",
    "跑步机": "treadmill_running",
    "treadmill": "treadmill_running",
    "indoor_running": "treadmill_running",
    "trail": "trail_running",
    "trail_running": "trail_running",
    "越野跑": "trail_running",
    "骑": "cycling",
    "cycling": "cycling",
    "bike": "cycling",
    "骑行": "cycling",
    "swim": "swimming",
    "swimming": "swimming",
    "游泳": "swimming",
    "walk": "walking",
    "walking": "walking",
    "步行": "walking",
    "hike": "hiking",
    "hiking": "hiking",
    "徒步": "hiking",
    "strength": "strength_training",
    "strength_training": "strength_training",
    "力量": "strength_training",
    "力量训练": "strength_training",
}


def map_activity_type(value: Any) -> str:
    if value is None or str(value).strip() == "":
        return "other"
    key = str(value).strip().lower().replace(" ", "_").replace("-", "_")
    return _ACTIVITY_TYPE_MAP.get(key, "other")


# ---------------------------------------------------------------------------
# 字段映射注册表
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FieldMapping:
    """一个来源的字段映射：canonical 字段 → 候选原始键。"""

    aliases: dict[str, tuple[str, ...]]
    unit_hints: dict[str, str] = field(default_factory=dict)


def _allocate_quotas(sizes: list[int], limit: int) -> list[int]:
    """按「内部点数」比例把上限分配给各类型，端点配额先行锁定。

    每类先锁定首点（n≥1）与末点（n≥2），剩余预算按 ``n-2`` 的比例分配；
    余数用最大余数法（同余数时权重大者优先，再按类型顺序）分配，保证配额和
    恰为 ``limit``，且任何配额都不超过该类原始点数。

    当 ``limit`` 小于端点总数时退化为「每类 1 点」（P2-01 已登记，本轮不扩大范围）。
    """
    endpoints: list[int] = []
    weights: list[int] = []
    for size in sizes:
        if size <= 0:
            endpoints.append(0)
            weights.append(0)
        elif size == 1:
            endpoints.append(1)
            weights.append(0)
        else:
            endpoints.append(2)
            weights.append(size - 2)

    remaining = limit - sum(endpoints)
    if remaining <= 0:
        return [1 if size > 0 else 0 for size in sizes]

    weight_sum = sum(weights)
    if weight_sum == 0:
        return [min(size, quota) for size, quota in zip(sizes, endpoints)]

    base = [remaining * weight // weight_sum for weight in weights]
    fractions = [remaining * weight % weight_sum for weight in weights]
    spare = remaining - sum(base)
    order = sorted(
        range(len(sizes)),
        key=lambda index: (-fractions[index], -weights[index], index),
    )
    for index in order[:spare]:
        base[index] += 1

    return [min(size, endpoint + extra) for size, endpoint, extra in zip(sizes, endpoints, base)]


def _evenly_spaced_indices(size: int, quota: int) -> list[int]:
    """在 ``[0, size-1]`` 上取 ``quota`` 个近似等距的原始下标，必含首尾。"""
    if quota <= 0 or size <= 0:
        return []
    if quota >= size:
        return list(range(size))
    if quota == 1:
        return [0]
    denominator = 2 * (quota - 1)
    return [(2 * step * (size - 1) + (quota - 1)) // denominator for step in range(quota)]


def downsample_streams(
    streams: Sequence[StreamRecord], limit: int = MAX_STREAM_POINTS
) -> tuple[list[StreamRecord], dict[str, Any]]:
    """确定性等距抽稀：先保留每类首尾，再分配内部预算。

    - 未超限：原样返回，``sample_stride=1``；
    - 超限：每类先占 1~2 个端点配额（n≥2 时首末各一），剩余预算按各类内部点数
      ``n-2`` 的比例用最大余数法分配，因此点数多的类型不会挤掉小类型的端点；
    - 每类在 ``[0, n-1]`` 上按 ``j*(n-1)/(m-1)`` 四舍五入取 m 个下标，首尾必然命中；
    - ``sample_stride = ceil(总点数/上限)``，表示全局名义抽样步长（类内实际间隔为
      stride 或 stride±1），仅作降采样强度说明，不改变筛选结果语义；
    - 只做筛选，不改 ``sample_index``；相同输入输出恒定。
    """
    if limit <= 0:
        raise NormalizationError("stream 点数上限必须为正", field_name="limit")

    grouped: dict[str, list[StreamRecord]] = {}
    for point in streams:
        grouped.setdefault(point.stream_type, []).append(point)

    total = len(streams)
    by_type = {stream_type: len(points) for stream_type, points in grouped.items()}
    stride = max(1, math.ceil(total / limit)) if total > limit else 1

    if total <= limit:
        ordered = [point for stream_type in STREAM_TYPES for point in grouped.get(stream_type, [])]
        return ordered, {
            "original_points": total,
            "original_points_by_type": by_type,
            "sample_stride": 1,
        }

    sizes = [len(grouped.get(stream_type, [])) for stream_type in STREAM_TYPES]
    non_empty_types = sum(1 for size in sizes if size > 0)
    # P2-01：limit 连“每个非空类型至少 1 个端点”都无法满足时 fail-closed，
    # 绝不返回超过 limit 的结果，也不静默丢弃某个类型。
    if non_empty_types > limit:
        raise NormalizationError(
            f"stream 点数上限 {limit} 小于非空类型数 {non_empty_types}，无法保留各类型端点",
            field_name="limit",
        )
    quotas = _allocate_quotas(sizes, limit)
    kept: list[StreamRecord] = []
    for stream_type, size, quota in zip(STREAM_TYPES, sizes, quotas):
        if size == 0:
            continue
        points = grouped[stream_type]
        kept.extend(points[index] for index in _evenly_spaced_indices(size, quota))

    meta: dict[str, Any] = {
        "original_points": total,
        "original_points_by_type": by_type,
        "sample_stride": stride,
    }
    return kept, meta


class NormalizationService:
    """标准化服务（骨架阶段：映射表 + 换算 + 校验，可单测）。"""

    def __init__(self) -> None:
        self._mappings: dict[str, FieldMapping] = {}
        self._register_builtin()

    # -- 注册 --------------------------------------------------------------
    def register_mapping(self, source_type: str, mapping: FieldMapping) -> None:
        self._mappings[source_type] = mapping

    def registered_sources(self) -> list[str]:
        return sorted(self._mappings)

    def field_aliases(self, source_type: str) -> dict[str, tuple[str, ...]]:
        """只读暴露别名表，供 ImportService 的"表头 → canonical"映射复用，避免第二份别名表。"""
        mapping = self._mappings.get(source_type)
        if mapping is None:
            raise NormalizationError(f"未注册的来源类型: {source_type}", field_name="source_type")
        return dict(mapping.aliases)

    def _register_builtin(self) -> None:
        # 手动 CSV 最小 6 个核心字段（Phase 1 DoD）
        manual_mapping = FieldMapping(
            aliases={
                "started_at": ("started_at", "start_time", "date", "日期", "开始时间"),
                "tz_offset_min": ("tz_offset_min", "tz", "时区偏移"),
                "activity_type": ("activity_type", "type", "sport", "类型", "运动类型", "活动类型"),
                "duration_s": ("duration_s", "duration", "time", "时长", "时间"),
                "distance_m": ("distance_m", "distance", "距离"),
                "avg_hr": ("avg_hr", "average_heart_rate", "平均心率"),
                "max_hr": ("max_hr", "max_heart_rate", "最大心率"),
                "avg_pace_s_per_km": ("avg_pace_s_per_km", "pace", "avg_pace", "平均配速"),
                "title": ("title", "name", "标题", "名称"),
                "note": ("note", "备注"),
            },
            unit_hints={"distance_m": "km"},
        )
        self.register_mapping("manual", manual_mapping)
        # Mock 与手动导入共用同一套规范化字段（仅用于测试/异常注入）
        self.register_mapping("mock", manual_mapping)
        # Garmin / COROS 映射表在 Phase 3 按真实字段补全，当前只登记来源占位。
        self.register_mapping("garmin_mcp", FieldMapping(aliases={}))
        self.register_mapping("coros_mcp", FieldMapping(aliases={}))

    # -- 子结构（T06）------------------------------------------------------
    def build_laps(self, raw_laps: Sequence[Mapping[str, Any]]) -> list[LapRecord]:
        """分段对象列表 → LapRecord；lap_index 按分段顺序从 1 重新编号（不信来源自带序号）。"""
        laps: list[LapRecord] = []
        for position, item in enumerate(raw_laps, start=1):
            if not isinstance(item, Mapping):
                raise NormalizationError(
                    f"第 {position} 个分段不是对象: {type(item).__name__}", field_name="laps"
                )
            distance_m = _number_or_none(item.get("distance_m"), field_name="distance_m")
            if distance_m is None:
                raise NormalizationError("分段缺少必填字段 distance_m", field_name="distance_m")
            duration_raw = _number_or_none(item.get("duration_s"), field_name="duration_s")
            if duration_raw is None:
                raise NormalizationError("分段缺少必填字段 duration_s", field_name="duration_s")
            laps.append(
                LapRecord(
                    lap_index=position,
                    distance_m=distance_m,
                    duration_s=_seconds_int(duration_raw, field_name="duration_s"),
                    avg_pace_s_per_km=_number_or_none(
                        item.get("avg_pace_s_per_km"), field_name="avg_pace_s_per_km"
                    ),
                    avg_hr=_int_or_none_strict(item.get("avg_hr"), field_name="avg_hr"),
                    max_hr=_int_or_none_strict(item.get("max_hr"), field_name="max_hr"),
                    elevation_gain_m=_number_or_none(
                        item.get("elevation_gain_m"), field_name="elevation_gain_m"
                    ),
                )
            )
        return laps

    def build_streams(
        self,
        raw_streams: Mapping[str, Sequence[Mapping[str, Any]]],
        *,
        limit: int = MAX_STREAM_POINTS,
    ) -> tuple[list[StreamRecord], dict[str, Any]]:
        """按类型分组的采样点 → StreamRecord；sample_index 按每类原始顺序从 0 生成。"""
        if not isinstance(raw_streams, Mapping):
            raise NormalizationError("streams 必须是「类型 → 采样点列表」映射", field_name="streams")

        streams: list[StreamRecord] = []
        for stream_type, points in raw_streams.items():
            if stream_type not in STREAM_TYPES:
                raise NormalizationError(
                    f"不支持的 stream_type: {stream_type!r}（仅允许 {STREAM_TYPES}）",
                    field_name="stream_type",
                )
            for sample_index, item in enumerate(points or ()):
                if not isinstance(item, Mapping):
                    raise NormalizationError(
                        f"{stream_type} 第 {sample_index} 个采样点不是对象", field_name=stream_type
                    )
                streams.append(
                    StreamRecord(
                        stream_type=stream_type,
                        sample_index=sample_index,
                        t_offset_s=_int_or_none_strict(item.get("t_offset_s"), field_name="t_offset_s"),
                        value=_number_or_none(item.get("value"), field_name="value"),
                        lat=_number_or_none(item.get("lat"), field_name="lat"),
                        lon=_number_or_none(item.get("lon"), field_name="lon"),
                        altitude_m=_number_or_none(item.get("altitude_m"), field_name="altitude_m"),
                    )
                )
        return downsample_streams(streams, limit=limit)

    # -- 主流程 ------------------------------------------------------------
    def normalize(
        self,
        raw: RawRecord,
        *,
        field_mapping: dict[str, str] | None = None,
        unit_hints: dict[str, str] | None = None,
        allow_unit_defaults: bool = True,
        strict_units: bool = False,
        tz_offset_min: int = 0,
        raw_laps: Sequence[Mapping[str, Any]] | None = None,
        raw_streams: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
        stream_limit: int = MAX_STREAM_POINTS,
        synthetic: bool = False,
    ) -> NormalizedRecord:
        """标准化一条原始记录。

        参数（P2-T1 追加，默认保持 Phase 1 行为不变）：
        - `field_mapping`：预览最终的目标字段到原列名映射，缺少的字段不回退别名；
          时区偏移列不属于用户可映射字段，继续读取来源别名。
        - `unit_hints`：调用方显式确认的单位（如 `{"distance_m": "km"}`），覆盖来源默认；
        - `allow_unit_defaults`：是否沿用来源映射表里的默认单位（预览阶段应传 False，
          避免"未确认就按公里算"的猜测）；
        - `strict_units`：距离既无单位后缀、又没有任何单位提示时直接抛错，
          由调用方转成"单位未确认"问题，而不是静默按米处理。
        - `synthetic`：手动导入的 JSON 根级声明，true 时覆盖逐行的 false。
        - `tz_offset_min`：调用方解析出的回退偏移（请求参数 → 档案时区 → 默认），
          默认 0 保持向后兼容。时区有效值优先级为：时间值自身携带的显式偏移 >
          行内时区偏移列 > 本参数；`NormalizedRecord.tz_offset_min` 保存实际参与
          解释的有效偏移。
        """
        mapping = self._mappings.get(raw.source_type)
        if mapping is None:
            raise NormalizationError(f"未注册的来源类型: {raw.source_type}", field_name="source_type")
        if not mapping.aliases:
            raise NormalizationError(
                f"来源 {raw.source_type} 的字段映射尚未核实（⚠待验证），不得猜测字段",
                field_name="mapping",
            )

        effective_units: dict[str, str] = dict(mapping.unit_hints) if allow_unit_defaults else {}
        if unit_hints:
            effective_units.update(unit_hints)

        payload = raw.payload
        used: set[str] = set()

        def pick(canonical: str) -> Any:
            if field_mapping is not None and canonical != "tz_offset_min":
                column = field_mapping.get(canonical)
                if column is None:
                    return None
                used.add(column)
                return payload.get(column)
            for alias in mapping.aliases.get(canonical, ()):
                if alias in payload and payload[alias] not in (None, ""):
                    used.add(alias)
                    return payload[alias]
            return None

        is_simulated = False
        if raw.source_type == "manual":
            row_simulated = _parse_simulation_flag(payload.get("is_simulated"))
            is_simulated = synthetic or row_simulated
            used.add("is_simulated")

        started_raw = pick("started_at")
        row_tz_offset = int_or_none(pick("tz_offset_min"))
        tz_offset_min = effective_tz_offset_minutes(
            started_raw, row_offset_min=row_tz_offset, fallback_min=tz_offset_min
        )
        warnings: list[str] = []

        started_at = parse_datetime(started_raw, tz_offset_min)
        duration_s = seconds_from_any(pick("duration_s"))

        distance_raw = pick("distance_m")
        distance_hint = effective_units.get("distance_m")
        if strict_units and not distance_hint and not has_distance_unit(distance_raw):
            raise NormalizationError(
                "距离单位未确认（米 / 公里 / 英里），请先确认单位再预览",
                field_name="distance_m",
            )
        distance_m = meters_from_distance(distance_raw, distance_hint)

        activity_type = map_activity_type(pick("activity_type"))

        pace_raw = pick("avg_pace_s_per_km")
        if is_placeholder_value(pace_raw):
            pace_raw = None
        avg_pace = pace_to_seconds_per_km(pace_raw) if pace_raw not in (None, "") else self._derive_pace(duration_s, distance_m)

        avg_hr_raw = pick("avg_hr")
        max_hr_raw = pick("max_hr")
        avg_hr, avg_hr_issue = parse_hr_bpm(avg_hr_raw, "avg_hr")
        max_hr, max_hr_issue = parse_hr_bpm(max_hr_raw, "max_hr")

        normalized = NormalizedRecord(
            source_type=raw.source_type,
            source_record_id=raw.source_record_id,
            activity_type=activity_type,
            started_at=started_at,
            tz_offset_min=tz_offset_min,
            duration_s=duration_s,
            distance_m=distance_m,
            avg_hr=avg_hr,
            max_hr=max_hr,
            avg_pace_s_per_km=avg_pace,
            title=_clean_text(pick("title")),
            note=_clean_text(pick("note")),
            is_simulated=is_simulated,
        )

        if avg_hr_issue:
            normalized.hr_warnings.append(("avg_hr", avg_hr_issue))
        if max_hr_issue:
            normalized.hr_warnings.append(("max_hr", max_hr_issue))
        if avg_hr is not None and max_hr is not None and max_hr < avg_hr:
            warnings.append("max_hr < avg_hr，疑似字段错位；保留原值，不自动交换")
        if normalized.distance_m <= 0:
            warnings.append("distance_m <= 0，需人工确认是否有效记录")
        if normalized.duration_s <= 0:
            warnings.append("duration_s <= 0，需人工确认是否有效记录")

        normalized.warnings = warnings
        normalized.unmapped_fields = sorted(k for k in payload if k not in used)
        normalized.raw_extras = {k: payload[k] for k in normalized.unmapped_fields}

        # T06：子结构只做标准化，不落库；None 与 [] 语义严格区分。
        if raw_laps is not None:
            normalized.laps = self.build_laps(raw_laps)
        if raw_streams is not None:
            streams, streams_meta = self.build_streams(raw_streams, limit=stream_limit)
            normalized.streams = streams
            normalized.raw_extras["streams_meta"] = streams_meta
        return normalized

    @staticmethod
    def _derive_pace(duration_s: int, distance_m: float) -> float | None:
        if distance_m <= 0:
            return None
        return round(duration_s / (distance_m / 1000.0), 2)


_default_service: NormalizationService | None = None


def get_normalization_service() -> NormalizationService:
    global _default_service
    if _default_service is None:
        _default_service = NormalizationService()
    return _default_service


# 便于类型检查的调用签名示例
NormalizeFn = Callable[[RawRecord], NormalizedRecord]

__all__ = [
    "ACTIVITY_TYPES",
    "MAX_STREAM_POINTS",
    "STREAM_TYPES",
    "FieldMapping",
    "LapRecord",
    "NormalizationError",
    "NormalizationService",
    "NormalizedRecord",
    "RawRecord",
    "StreamRecord",
    "downsample_streams",
    "get_normalization_service",
    "has_distance_unit",
    "is_placeholder_value",
    "map_activity_type",
    "meters_from_distance",
    "parse_datetime",
    "pace_to_seconds_per_km",
    "seconds_from_any",
]
