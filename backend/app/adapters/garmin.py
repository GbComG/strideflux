"""Garmin MCP 适配器（只读活动列表、详情、圈与可选采样）。

职责边界：取数（``get_activities_by_date``）+ 工具门禁 + 字段标准化。
**不落库**、不写 ``activities`` / ``activity_sources``、不做事务与幂等（由
``SyncService`` + ``sync_persist`` 统一负责，与 COROS / 手动导入共用同一条链路）。

默认行为：

- 未注入传输（``http=None``）时不发起任何网络请求，``test_connection`` 返回
  "未配置传输"，绝不会在导入、测试或文档生成过程中偷偷连本机服务；
- 真实请求只发生在用户主动"测试连接 / 同步"时（由 API 层注入传输）；
- 时区偏移缺失时整批拒绝（``TZ_OFFSET_UNKNOWN``），不猜 ``+08:00``。

契约证据见 :mod:`app.adapters.garmin_contract`（本地 MCP 源码的收敛代码）。
"""

from __future__ import annotations

import math
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.adapters import coros_gate as gate
from app.adapters import garmin_mcp_client as client
from app.adapters import garmin_health
from app.adapters.base import (
    AdapterError,
    CapabilitySet,
    ConnectionResult,
    PageCursor,
    PageResult,
    SourceConfig,
    ToolInfo,
)
from app.adapters.garmin_contract import (
    CONTRACT,
    FIT_TOOL,
    FIT_TOOL_FINGERPRINT,
    PINNED_FINGERPRINTS,
    R4_MAX_ACTIVITIES,
    R4_WINDOW_PAD_DAYS,
    T10_MAX_TREND_DAYS,
    T10_STATUS_MARKERS,
    T10_TREND_ENTRY_ALLOWED_KEYS,
    T10_TREND_ENTRY_REQUIRED_KEYS,
    T10_STATUS_LOAD_FIELDS,
    TOOL_SAFETY,
    fingerprint_tool,
    normalize_sport_type,
)
from app.core.hr import parse_hr_bpm
from app.services.normalization import (
    NormalizationError,
    NormalizedRecord,
    get_normalization_service,
    explicit_tz_offset_minutes,
    float_or_none,
    parse_datetime,
)

#: 单页上界由服务端强制 [1, 200]（见契约证据 L218）；这里做相同的本地防呆。
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 200
#: 一次同步最多翻多少页（100 × 10 = 1000 条/次），防止无界翻页。
DEFAULT_MAX_PAGES = 10
#: 页数上限的最高允许值：配置写错也不该让同步无限翻页（条数另有硬上限）。
MAX_PAGES_CEILING = 50
#: 日期窗口按天粒度：前后各放宽 1 天，避免时区导致的边界漏取（重复由幂等键折叠）。
WINDOW_PAD_DAYS = 1

# ---- 拒绝原因（映射到 SyncService 的 skipped_invalid + SyncEvent）----
ACTIVITY_ID_INVALID = "ACTIVITY_ID_INVALID"
FIELD_MISSING = "FIELD_MISSING"
FIELD_TYPE_INVALID = "FIELD_TYPE_INVALID"
TIMESTAMP_INVALID = "TIMESTAMP_INVALID"
TZ_OFFSET_UNKNOWN = "TZ_OFFSET_UNKNOWN"
VALUE_OUT_OF_RANGE = "VALUE_OUT_OF_RANGE"
#: 用户时区配置存在但无法解析（fail-closed，绝不回落到猜测）。
TZ_INVALID = "TZ_INVALID"
#: 活动时间落在授权窗口之外（R4-C1：越界不得入库）。
ACTIVITY_OUT_OF_WINDOW = "ACTIVITY_OUT_OF_WINDOW"
#: 活动条数超过来源侧硬上限（防御性断言，正常路径不应触发）。
ACTIVITY_LIMIT_EXCEEDED = "ACTIVITY_LIMIT_EXCEEDED"

# ---- 逐调用门禁 / 分页门禁的错误码 ----
TOOL_NOT_ALLOWED = "TOOL_NOT_ALLOWED"
TOOL_NOT_VERIFIED = "TOOL_NOT_VERIFIED"
TOOL_NOT_READ_ONLY = "TOOL_NOT_READ_ONLY"
TOOL_DESTRUCTIVE = "TOOL_DESTRUCTIVE"
TOOL_FINGERPRINT_MISMATCH = "TOOL_FINGERPRINT_MISMATCH"
GATE_PAGE_CURSOR_MISSING = "GATE_PAGE_CURSOR_MISSING"
GATE_PAGE_CURSOR_INVALID = "GATE_PAGE_CURSOR_INVALID"
GATE_PAGE_LOOP = "GATE_PAGE_LOOP"
GATE_PAGE_OVERFLOW = "GATE_PAGE_OVERFLOW"
GATE_PAGINATION_INVALID = "GATE_PAGINATION_INVALID"

# ---- T10-A1 只读能力的拒绝码（不落库；默认未验证即拒绝）----
T10_UNVERIFIED = "T10_UNVERIFIED"
T10_TOOL_MISSING = "T10_TOOL_MISSING"
T10_NOT_READ_ONLY = "T10_NOT_READ_ONLY"
T10_DESTRUCTIVE_TOOL = "T10_DESTRUCTIVE_TOOL"
T10_DATE_REQUIRED = "T10_DATE_REQUIRED"
T10_INVALID_DATE_FORMAT = "T10_INVALID_DATE_FORMAT"
T10_INVALID_DATE_RANGE = "T10_INVALID_DATE_RANGE"
T10_DATE_RANGE_TOO_LARGE = "T10_DATE_RANGE_TOO_LARGE"
T10_DATE_MISMATCH = "T10_DATE_MISMATCH"
T10_ENTRY_DATE_OUT_OF_RANGE = "T10_ENTRY_DATE_OUT_OF_RANGE"
T10_UNKNOWN_FIELD = "T10_UNKNOWN_FIELD"
T10_REQUIRED_FIELD_MISSING = "T10_REQUIRED_FIELD_MISSING"
T10_STATUS_MISSING = "T10_STATUS_MISSING"
T10_FIELD_TYPE_INVALID = "T10_FIELD_TYPE_INVALID"
T10_DEVICE_MISMATCH = "T10_DEVICE_MISMATCH"
T10_MIXED_DEVICES = "T10_MIXED_DEVICES"
T10_DAYS_WITH_DATA_MISMATCH = "T10_DAYS_WITH_DATA_MISMATCH"
T10_JSONRPC_ERROR = "T10_JSONRPC_ERROR"
T10_HTTP_ERROR = "T10_HTTP_ERROR"

#: 状态/趋势中必须为数值的字段（缺失允许，类型错误拒绝）。
T10_NUMERIC_FIELDS: tuple[str, ...] = (
    "acute_load",
    "chronic_load",
    "load_ratio",
    "acwr_percent",
    "optimal_chronic_load_min",
    "optimal_chronic_load_max",
    "atl",
    "ctl",
    "tsb",
    "acwr",
    "vo2_max",
    "vo2_max_precise",
    "cycling_vo2_max",
    "cycling_vo2_max_precise",
    "monthly_load_aerobic_low",
    "monthly_load_aerobic_high",
    "monthly_load_anaerobic",
)

#: 时长上界：48 小时（超马/长距离徒步之外视为异常，不静默入库）。
MAX_DURATION_S = 48 * 3600
MAX_DISTANCE_M = 1_000_000.0
RUNNING_TYPES = {"running", "trail_running", "treadmill_running"}


def _number(value: object) -> float | None:
    number = float_or_none(value)
    return number if number is not None and math.isfinite(number) and number >= 0 else None


def _pace_from_speed(value: object) -> float | None:
    speed = _number(value)
    if not speed or speed <= 0.001:
        return None
    pace = round(1000.0 / speed, 2)
    return pace if 0 < pace < 1_000_000 else None


def _seconds(value: object) -> int | None:
    seconds = _number(value)
    return round(seconds) if seconds is not None and seconds <= MAX_DURATION_S else None


def _as_utc_naive(value: datetime) -> datetime:
    """带时区的 datetime 先换算到 UTC 再去 tzinfo；naive 值按 UTC 语义原样保留。"""
    if value.tzinfo is not None:
        value = value.astimezone(UTC)
    return value.replace(tzinfo=None)


@dataclass(slots=True)
class FetchOutcome:
    ok: bool
    records: list[dict] = field(default_factory=list)
    pages: int = 0
    next_page: int = 0
    truncated: bool = False
    reason: str | None = None
    http_meta: dict = field(default_factory=dict)
    #: R4-C1：来源侧条数上限（None = 未启用）。达到上限且服务端还有更多 → ``limit_reached``。
    limit: int | None = None
    limit_reached: bool = False
    #: R4-C1：窗口外被剔除的记录（``{index, reason, field}``），由 SyncService 计入拒绝数。
    excluded: list[dict] = field(default_factory=list)
    #: 本次取数使用的工具验证模式（``live`` / ``baseline``），用于审计事件。
    verification: str | None = None
    pagination_warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class NormalizeOutcome:
    ok: bool
    records: list[NormalizedRecord] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    reason: str | None = None

    @property
    def partial(self) -> bool:
        return bool(self.records) and bool(self.rejected)


@dataclass(frozen=True, slots=True)
class TrainingStatusSnapshot:
    """T10 只读训练状态；字段缺失为 None，不填 0。"""

    date: str
    raw_status_code: str | int | None
    raw_status_name: str | None
    reporting_device_id: str | int | None
    load_device_id: str | int | None
    acute_load: float | None
    chronic_load: float | None
    load_ratio: float | None
    acwr_status: str | None
    acwr_percent: float | None
    optimal_chronic_load_min: float | None
    optimal_chronic_load_max: float | None
    data: dict[str, Any]
    missing_fields: tuple[str, ...]
    verified: bool = False


@dataclass(frozen=True, slots=True)
class TrainingLoadPoint:
    """T10 只读趋势日项；保留原始 data，标准化字段缺失为 None。"""

    date: str
    reporting_device_id: str | int | None
    raw_status_code: str | int | None
    raw_status_name: str | None
    acute_load: float | None
    chronic_load: float | None
    acwr: float | None
    acwr_status: str | None
    acwr_percent: float | None
    optimal_chronic_load_min: float | None
    optimal_chronic_load_max: float | None
    data: dict[str, Any]
    missing_fields: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TrainingLoadTrend:
    """T10 只读训练负荷趋势；空趋势是合法结果，不是 0。"""

    start_date: str
    end_date: str
    days_with_data: int
    points: list[TrainingLoadPoint]
    verified: bool = False


class _Rejected(Exception):
    """内部：单条记录被拒绝（不携带任何原始取值）。"""

    def __init__(self, reason: str, field: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.field_name = field


class GarminMCPAdapter:
    """Garmin（佳明）MCP 适配器：只读、可注入传输、未配置传输时 fail-closed。"""

    source_type = "garmin_mcp"

    def __init__(
        self,
        *,
        http: client.HttpCall | None = None,
        endpoint: str = client.DEFAULT_ENDPOINT,
        token: str | None = None,
        page_size: int = DEFAULT_PAGE_SIZE,
        max_pages: int = DEFAULT_MAX_PAGES,
        tz_offset_min: int | None = None,
        session: client.GarminSession | None = None,
        allow_unverified: bool = False,
        t10_http: client.HttpCall | None = None,
        t10_enabled: bool = False,
        timezone_name: str | None = None,
        window_pad_days: int | None = None,
        max_activities: int | None = None,
        enforce_window: bool = False,
        require_next_page: bool = False,
        enforce_pinned_fingerprints: bool = False,
    ) -> None:
        self._endpoint = endpoint
        self._http = http
        self._session = session or (
            client.GarminSession(http=http, endpoint=endpoint, token=token) if http else None
        )
        self._t10_http = t10_http
        self._t10_session = (
            client.GarminSession(http=t10_http, endpoint=endpoint, token=token)
            if t10_http else None
        )
        self._page_size = max(1, min(int(page_size), MAX_PAGE_SIZE))
        # 页数上限也做钳制：配置错误不应该让一次同步无限翻页（条数另有硬上限）。
        self._max_pages = max(1, min(int(max_pages), MAX_PAGES_CEILING))
        self._tz_offset_min = tz_offset_min
        # R4-C1：用户业务时区（IANA）。给了它就按每条活动自己的本地日期取偏移，
        # 不能再拿"当前时刻的固定偏移"处理历史活动。
        self._timezone_name: str | None = None
        self._zone: ZoneInfo | None = None
        self._zone_error: str | None = None
        self.set_timezone(timezone_name)
        # R4-C1：窗口策略。默认保持历史行为（前后各放宽 1 天），R4 装配点显式传 0；
        # 一旦启用窗口强制，padding 结构性固定为 0（授权边界不靠装配约定）。
        self._enforce_window = bool(enforce_window)
        self._window_pad_days = (
            0 if self._enforce_window
            else (WINDOW_PAD_DAYS if window_pad_days is None else max(0, int(window_pad_days)))
        )
        # R4-C1：来源侧条数硬上限。硬天花板是 R4_MAX_ACTIVITIES，任何装配都无法调高。
        self._max_activities = (
            None if max_activities is None
            else max(1, min(int(max_activities), R4_MAX_ACTIVITIES))
        )
        self._require_next_page = bool(require_next_page)
        # live tools/list 的结构指纹比对开关（生产装配开启；fake 测试默认关闭）。
        self._enforce_pinned_fingerprints = bool(enforce_pinned_fingerprints)
        # 工具验证状态：None 表示尚未验证；live=真实 tools/list 通过；baseline=已钉住基线。
        self._tool_verification: dict[str, Any] | None = None
        # T10 产品路径：契约与趋势字段已由真实样本验证；不调用 tools/list。
        # 但"不调用 tools/list"不等于"跳过门禁"：逐调用仍要求有效验证状态（baseline 或 live）。
        self._t10_enabled = bool(t10_enabled)
        self._allow_unverified = bool(allow_unverified)

    # ---------------------------------------------------------------- 时区
    def set_timezone(self, name: str | None) -> None:
        """注入用户业务时区（IANA 名称）。无效名称不会被猜成本地时间而是 fail-closed。"""
        self._timezone_name = (str(name).strip() if name else None) or None
        self._zone = None
        self._zone_error = None
        if self._timezone_name is None:
            return
        try:
            self._zone = ZoneInfo(self._timezone_name)
        except Exception:  # noqa: BLE001 - ZoneInfoNotFoundError/ValueError 统一收敛
            self._zone_error = self._timezone_name

    @property
    def timezone_name(self) -> str | None:
        return self._timezone_name

    @property
    def tz_offset_min(self) -> int | None:
        """数据源显式配置的固定偏移（没有用户时区时的兜底依据）。"""
        return self._tz_offset_min

    def _require_zone(self) -> ZoneInfo | None:
        if self._zone_error is not None:
            raise AdapterError(
                f"用户时区配置无效：{self._zone_error!r}（无法解析为 IANA 时区）",
                code=TZ_INVALID,
            )
        return self._zone

    def _local_offset_minutes(self, local_naive: datetime) -> int | None:
        """按"该活动自己的本地日期"取 UTC 偏移；zoneinfo 自动处理夏令时与历史变更。"""
        zone = self._require_zone()
        if zone is None:
            return None
        offset = local_naive.replace(tzinfo=zone).utcoffset()
        return int(offset.total_seconds() // 60) if offset is not None else None

    def _local_date(self, value: datetime) -> date:
        """把 UTC（或 naive-UTC）时刻换算成用户本地日期；无时区配置时退回日期原值。"""
        zone = self._require_zone()
        naive_utc = _as_utc_naive(value)
        if zone is not None:
            return naive_utc.replace(tzinfo=UTC).astimezone(zone).date()
        if self._tz_offset_min is not None:
            fixed = timezone(timedelta(minutes=self._tz_offset_min))
            return naive_utc.replace(tzinfo=UTC).astimezone(fixed).date()
        return naive_utc.date()

    # ---------------------------------------------------------- 工具验证状态
    def _verification_state(self) -> dict[str, Any]:
        """返回有效验证状态；既无 live 结果也无钉住基线时 fail-closed。

        baseline 的可靠性来源：真实 `tools/list` 证据 + 结构指纹钉住（见
        `garmin_contract.PINNED_FINGERPRINTS`）。它不发起请求，但也不是"跳过验证"：
        白名单、只读、非破坏、指纹四项都必须有记录，缺一项就拒绝。
        """
        if self._tool_verification is not None:
            return self._tool_verification
        required = list(dict.fromkeys([*CONTRACT.tools, *CONTRACT.t10_tools]))
        tools: dict[str, dict[str, Any]] = {}
        for name in required:
            safety = TOOL_SAFETY.get(name)
            pinned = PINNED_FINGERPRINTS.get(name)
            if safety is None or pinned is None:
                raise AdapterError(
                    f"工具 {name} 没有有效验证状态（缺少安全基线或结构指纹）",
                    code=TOOL_NOT_VERIFIED,
                )
            tools[name] = {
                "read_only": bool(safety.get("read_only")),
                "destructive": bool(safety.get("destructive")),
                "fingerprint": pinned,
            }
        self._tool_verification = {"mode": "baseline", "ok": True, "tools": tools}
        return self._tool_verification

    def _record_live_verification(self, check: gate.ToolsGateResult,
                                  fingerprints_ok: dict[str, bool] | None = None) -> None:
        ok_map = fingerprints_ok or {}
        tools: dict[str, dict[str, Any]] = {}
        for name, spec in check.tools.items():
            annotations = spec.get("annotations") or {}
            tools[name] = {
                "read_only": annotations.get("readOnlyHint") is True,
                "destructive": annotations.get("destructiveHint") is True,
                "fingerprint": check.hashes.get(name),
                "fingerprint_ok": ok_map.get(name),
            }
        self._tool_verification = {"mode": "live", "ok": check.ok, "tools": tools}

    def _assert_fingerprints(self, tools: Iterable[Mapping[str, Any]]) -> dict[str, bool]:
        """用真实 ``tools/list`` 条目核对钉住的结构指纹（含 anyOf / 数值边界）。

        只有拿到**原始**工具条目才能做这一步：``verify_tools`` 返回的 ``check.tools``
        已经过 ``sanitize_tool``，结构约束在那一步就被剥掉了。指纹漂移一律 fail-closed。
        """
        by_name: dict[str, Mapping[str, Any]] = {}
        for tool in tools:
            name = tool.get("name")
            if isinstance(name, str):
                by_name[name] = tool
        results: dict[str, bool] = {}
        for name in [*CONTRACT.tools, *CONTRACT.t10_tools]:
            pinned = PINNED_FINGERPRINTS.get(name)
            raw = by_name.get(name)
            if pinned is None or raw is None:
                raise AdapterError(
                    f"工具 {name} 缺少结构指纹基线，无法确认契约未漂移",
                    code=TOOL_NOT_VERIFIED,
                )
            observed = fingerprint_tool(raw)
            if observed != pinned:
                raise AdapterError(
                    f"工具 {name} 结构指纹漂移（anyOf/数值边界/必填项可能已变化）："
                    f"pinned={pinned[:12]}… observed={observed[:12]}…",
                    code=TOOL_FINGERPRINT_MISMATCH,
                )
            results[name] = True
        return results

    def _assert_tool_allowed(self, name: str, allowed: tuple[str, ...]) -> dict[str, Any]:
        """逐调用门禁：白名单 + 只读 + 非破坏 + 有效验证状态，缺一即拒绝。"""
        if name not in allowed:
            raise AdapterError(
                f"工具 {name} 不在本来源白名单内：{list(allowed)}", code=TOOL_NOT_ALLOWED
            )
        state = self._verification_state()
        info = (state.get("tools") or {}).get(name)
        if not info:
            raise AdapterError(f"工具 {name} 缺少验证记录", code=TOOL_NOT_VERIFIED)
        if info.get("read_only") is not True:
            raise AdapterError(f"工具 {name} 未标注只读", code=TOOL_NOT_READ_ONLY)
        if info.get("destructive") is not False:
            raise AdapterError(f"工具 {name} 被标记为破坏性", code=TOOL_DESTRUCTIVE)
        if state.get("mode") == "live" and state.get("ok") is False:
            raise AdapterError(
                "工具清单校验未通过，拒绝发起业务调用", code=TOOL_NOT_VERIFIED
            )
        if not info.get("fingerprint"):
            raise AdapterError(f"工具 {name} 缺少结构指纹", code=TOOL_NOT_VERIFIED)
        if (self._enforce_pinned_fingerprints
                and state.get("mode") == "live"
                and not info.get("fingerprint_ok")):
            raise AdapterError(
                f"工具 {name} 的 live 结构指纹未通过钉住基线比对",
                code=TOOL_FINGERPRINT_MISMATCH,
            )
        return info


    @property
    def verification_mode(self) -> str | None:
        state = self._tool_verification
        return None if state is None else str(state.get("mode"))

    # ------------------------------------------------------------------ 基础
    def _require_session(self) -> client.GarminSession:
        if self._session is None:
            raise AdapterError(
                f"Garmin MCP 传输未配置（endpoint={self._endpoint}）；"
                "未配置时不会发起任何真实请求",
                code="TRANSPORT_NOT_CONFIGURED",
            )
        return self._session

    def _cfg_endpoint(self, cfg: SourceConfig) -> str:
        endpoint = cfg.options.get("endpoint") if cfg.options else None
        return str(endpoint) if endpoint else self._endpoint

    def _cfg_tz(self, cfg: SourceConfig) -> int | None:
        raw = (cfg.options or {}).get("tz_offset_min")
        if raw is None:
            return self._tz_offset_min
        try:
            return int(raw)
        except (TypeError, ValueError):
            return self._tz_offset_min

    # ------------------------------------------------------------- 协议能力
    def test_connection(self, cfg: SourceConfig) -> ConnectionResult:
        endpoint = self._cfg_endpoint(cfg)
        if self._session is None:
            return ConnectionResult(
                reachable=False,
                authenticated=False,
                message=(
                    f"未配置 MCP 传输，未发起真实请求；目标端点 {endpoint}。"
                    "配置数据源后由界面「测试连接」触发一次真实握手。"
                ),
                details={"verified": False, "endpoint": endpoint, "transport": "streamable-http"},
            )
        started = time.time()
        try:
            session_id = self._session.ensure()
            tools, warnings = self._session.tools_list()
            check = gate.verify_tools(tools, required=CONTRACT.tools)
            try:
                fingerprints_ok = (
                    self._assert_fingerprints(tools)
                    if self._enforce_pinned_fingerprints else None
                )
            except AdapterError:
                # 先把 live 状态记下来（fingerprint_ok 缺失），否则逐调用门禁会
                # 回落到 baseline 而放行，等于指纹门禁没生效。
                self._record_live_verification(check)
                raise
            self._record_live_verification(check, fingerprints_ok)
            latency = int((time.time() - started) * 1000)
            if not check.ok:
                return ConnectionResult(
                    reachable=True,
                    authenticated=True,
                    message=f"Garmin MCP 已连接，但工具校验未通过：{sorted(set(check.violations))}",
                    latency_ms=latency,
                    details={
                        "verified": False,
                        "endpoint": endpoint,
                        "session": bool(session_id),
                        "violations": check.violations,
                        "hashes": check.hashes,
                    },
                )
            return ConnectionResult(
                reachable=True,
                authenticated=True,
                message=f"Garmin MCP 已连接；只读工具 {len(check.tools)} 个通过校验",
                latency_ms=latency,
                details={
                    "verified": True,
                    "endpoint": endpoint,
                    "session": bool(session_id),
                    "hashes": check.hashes,
                    "warnings": warnings,
                },
            )
        except AdapterError as exc:
            reachable = exc.code not in ("TRANSPORT_ERROR", "AUTH_REQUIRED", "TRANSPORT_NOT_CONFIGURED")
            return ConnectionResult(
                reachable=reachable,
                authenticated=False,
                message=f"{exc.code}: {exc}",
                details={"verified": False, "endpoint": endpoint, "code": exc.code},
            )

    def list_capabilities(self, cfg: SourceConfig) -> CapabilitySet:
        if self._session is None:
            return CapabilitySet(
                tools=[],
                supports_incremental=False,
                supports_pagination=True,
                page_size_max=self._page_size,
                notes=[
                    "未配置 MCP 传输，工具清单未在线核验；契约证据见 garmin_contract.py",
                    "Garmin 无水位字段：按日期区间重取 + 分页，不支持断点续传",
                ],
            )
        try:
            tools, warnings = self._session.tools_list()
            fingerprints_ok = (
                self._assert_fingerprints(tools) if self._enforce_pinned_fingerprints else None
            )
        except AdapterError as exc:
            if exc.code in (TOOL_FINGERPRINT_MISMATCH, TOOL_NOT_VERIFIED):
                try:
                    self._record_live_verification(
                        gate.verify_tools(tools, required=CONTRACT.tools)
                    )
                except Exception:  # noqa: BLE001 - 记录失败不掩盖原始错误
                    pass
            return CapabilitySet(
                tools=[],
                supports_incremental=False,
                supports_pagination=True,
                page_size_max=self._page_size,
                notes=[f"{exc.code}: Garmin 工具清单未通过校验"],
            )
        check = gate.verify_tools(tools, required=CONTRACT.tools)
        self._record_live_verification(check, fingerprints_ok)
        blocked = {item.get("tool") for item in check.violations_detail
                   if item.get("reason") in (gate.NOT_READ_ONLY, gate.DESTRUCTIVE_TOOL)}
        return CapabilitySet(
            tools=[
                ToolInfo(name=name, description=(spec.get("description") or "")[:120],
                         verified=name not in blocked)
                for name, spec in check.tools.items()
            ],
            supports_incremental=False,
            supports_pagination=True,
            page_size_max=self._page_size,
            notes=[
                "按日期区间（YYYY-MM-DD）+ page/page_size 取数，单页上限 200",
                "无水位/游标续传：重复拉取由 payload_hash 幂等折叠",
                *warnings,
                *(["工具校验未通过：" + ",".join(sorted(set(check.violations)))] if not check.ok else []),
            ],
        )

    # ------------------------------------------------------------------ 取数
    def fetch_page(self, cfg: SourceConfig, cursor: PageCursor | None,
                   since: datetime | None, until: datetime | None) -> PageResult:
        self._tz_offset_min = self._cfg_tz(cfg)
        self._require_zone()
        if self._enforce_window and self._zone is None and self._tz_offset_min is None:
            # 启用窗口强制但没有可靠时区来源：先失败，不发一次"按 UTC 猜日期"的请求。
            raise AdapterError(
                "启用授权窗口校验但缺少用户时区与数据源偏移，无法确定本地日期边界",
                code=TZ_OFFSET_UNKNOWN,
            )
        fallback_since = datetime.now(UTC) - timedelta(days=30)
        fallback_until = datetime.now(UTC)
        # R4-C1（P2-08）：since/until 是 UTC 时刻，先换算成**用户本地日期**，
        # 再交给窗口策略；避免"UTC 日期"把边界日错算一天。
        since_date = self._local_date(since if since is not None else fallback_since)
        until_date = self._local_date(until if until is not None else fallback_until)
        outcome = self.fetch_activities(
            since=since_date,
            until=until_date,
            tz_offset_min=self._tz_offset_min,
            start_page=(cursor.page if cursor else 0),
        )
        return PageResult(
            records=outcome.records,
            next_cursor=(PageCursor(page=outcome.next_page) if outcome.truncated else None),
            has_more=outcome.truncated,
            server_meta={
                "http": outcome.http_meta,
                "truncated": outcome.truncated,
                "pages": outcome.pages,
                "limit": outcome.limit,
                "limit_reached": outcome.limit_reached,
                "excluded": outcome.excluded,
                "verification": outcome.verification,
                "pagination_warnings": outcome.pagination_warnings,
                "window": {"since": since_date.isoformat(), "until": until_date.isoformat(),
                           "pad_days": self._window_pad_days},
            },
        )

    def fetch_activities(self, *, since: date, until: date,
                         tz_offset_min: int | None = None,
                         start_page: int = 0, limit: int | None = None) -> FetchOutcome:
        """翻页取活动列表。

        R4-C1 行为（装配点显式传 ``window_pad_days=0`` / ``max_activities=10`` 时）：

        - 请求日期窗口 = 授权窗口，不再前后各放宽一天；
        - 条数上限在**取数过程内**生效：首请求 page_size ≤ 上限，多页累计不超过上限，
          剩余额度不足时下一页请求量相应缩小；
        - 服务端返回条数超过请求条数 → 判定异常响应并拒绝（不静默接收）；
        - 达到上限且服务端仍声明有更多 → ``limit_reached`` + ``truncated``（不伪装完整）；
        - 取回后再按本地日期做一次边界过滤，越界记录进入 ``excluded``（不入库）。

        未传策略时保持历史行为（pad=1、无条数上限），以免影响其他调用方。
        """
        if since > until:
            raise AdapterError("since 不能晚于 until", code="INVALID_DATE_RANGE")
        # 配置级错误优先暴露：时区无效时不必也不应先建立会话。
        self._require_zone()
        session = self._require_session()
        if tz_offset_min is not None:
            # 显式传入的偏移优先；未传时保留构造期配置，避免直接调用方把偏移"清空"。
            self._tz_offset_min = tz_offset_min
        # 逐调用门禁：必须在任何 tools/call 之前完成（白名单/只读/非破坏/指纹）。
        self._assert_tool_allowed("get_activities_by_date", CONTRACT.tools)

        requested_cap = None if limit is None else max(1, int(limit))
        cap = self._max_activities if requested_cap is None else min(requested_cap, self._max_activities or requested_cap)

        base_page_size = max(1, min(int(self._page_size), MAX_PAGE_SIZE))
        if cap is not None:
            base_page_size = min(base_page_size, cap)
        start = max(0, int(start_page))

        window_start = since - timedelta(days=self._window_pad_days)
        window_end = until + timedelta(days=self._window_pad_days)

        records: list[dict] = []
        excluded: list[dict] = []
        warnings: list[str] = []
        pages = 0
        has_more = False
        limit_reached = False
        last_page = start - 1
        last_meta: dict = {}
        seen_pages: set[int] = set()
        next_page: int | None = start

        while next_page is not None:
            if pages >= self._max_pages:
                has_more = True
                warnings.append("MAX_PAGES_REACHED")
                break
            page = next_page
            if page in seen_pages:
                raise AdapterError(
                    f"分页出现重复页码 {page}，拒绝继续（可能死循环）", code=GATE_PAGE_LOOP
                )
            seen_pages.add(page)
            last_page = page
            if cap is not None:
                remaining = cap - len(records)
                if remaining <= 0:
                    limit_reached = True
                    break
                request_size = min(base_page_size, remaining)
            else:
                request_size = base_page_size

            # 逐调用门禁：每一次 tools/call 之前都重新断言一次（不是循环前只断言一次）；
            # 会话恢复后的重试由 guard 在同一处再断言，底层客户端无法绕过。
            gate_check = lambda: self._assert_tool_allowed(  # noqa: E731
                "get_activities_by_date", CONTRACT.tools
            )
            gate_check()
            body, meta = session.call_tool(
                "get_activities_by_date",
                {
                    "start_date": window_start.isoformat(),
                    "end_date": window_end.isoformat(),
                    "page": page,
                    "page_size": request_size,
                },
                guard=gate_check,
            )
            last_meta = meta.as_dict()
            if meta.status == 401:
                raise AdapterError("Garmin MCP 需要重新授权（HTTP 401）", code="AUTH_EXPIRED")
            if meta.status != 200:
                raise AdapterError(f"get_activities_by_date 失败（HTTP {meta.status}）",
                                   code=f"HTTP_{meta.status}", retryable=meta.status >= 500)
            payload = self._parse(body, "get_activities_by_date")
            activities = payload.get("activities")
            if not isinstance(activities, list):
                raise AdapterError("Garmin 响应缺少 activities 数组",
                                   code="GATE_RESPONSE_SHAPE_UNKNOWN")
            if cap is not None and len(activities) > request_size:
                raise AdapterError(
                    f"服务端返回 {len(activities)} 条，超过请求的 {request_size} 条；"
                    "拒绝异常响应（不做截断猜测）",
                    code=GATE_PAGE_OVERFLOW,
                )
            page_records = [item for item in activities if isinstance(item, dict)]
            records.extend(page_records)
            pages += 1

            raw_has_more = payload.get("has_more")
            if self._require_next_page and not isinstance(raw_has_more, bool):
                raise AdapterError(
                    f"has_more 不是布尔值：{raw_has_more!r}", code=GATE_PAGINATION_INVALID
                )
            has_more = bool(raw_has_more)
            raw_next = payload.get("next_page")

            if cap is not None and len(records) >= cap:
                limit_reached = has_more
                if has_more:
                    warnings.append("ACTIVITY_LIMIT_REACHED")
                break
            if not has_more:
                if raw_next is not None:
                    warnings.append("NEXT_PAGE_IGNORED_WITHOUT_HAS_MORE")
                next_page = None
                break

            next_page = self._resolve_next_page(
                page=page, raw_next=raw_next, seen=seen_pages, warnings=warnings
            )

        filtered, window_excluded = self._apply_window_filter(
            records, since=since, until=until
        ) if self._enforce_window else (records, [])
        excluded.extend(window_excluded)

        return FetchOutcome(
            ok=True,
            records=filtered,
            pages=pages,
            next_page=last_page + 1,
            truncated=bool(has_more),
            http_meta={**last_meta, "gate": "ok"},
            limit=cap,
            limit_reached=bool(limit_reached),
            excluded=excluded,
            verification=str(self._verification_state().get("mode") or "") or None,
            pagination_warnings=warnings,
        )

    def _resolve_next_page(self, *, page: int, raw_next: object,
                           seen: set[int], warnings: list[str]) -> int:
        """解析服务端 ``next_page``；缺失/非法时严格模式拒绝，宽松模式保留旧行为。"""
        if raw_next is None:
            if self._require_next_page:
                raise AdapterError(
                    "has_more=true 但响应缺少 next_page；按严格分页策略拒绝，不猜测下一页",
                    code=GATE_PAGE_CURSOR_MISSING,
                )
            warnings.append("NEXT_PAGE_MISSING_FALLBACK")
            return page + 1
        if isinstance(raw_next, bool) or not isinstance(raw_next, int):
            raise AdapterError(
                f"next_page 不是整数：{raw_next!r}", code=GATE_PAGE_CURSOR_INVALID
            )
        if raw_next < 0 or raw_next == page:
            raise AdapterError(
                f"next_page 非法（page={page}, next_page={raw_next}）",
                code=GATE_PAGE_CURSOR_INVALID,
            )
        if raw_next in seen:
            raise AdapterError(
                f"next_page={raw_next} 指向已请求过的页，拒绝继续", code=GATE_PAGE_LOOP
            )
        return raw_next

    def _apply_window_filter(self, records: list[dict], *, since: date,
                             until: date) -> tuple[list[dict], list[dict]]:
        """按本地日期二次过滤：只有 [since, until] 内的活动允许进入标准化与入库。"""
        kept: list[dict] = []
        excluded: list[dict] = []
        for index, record in enumerate(records):
            raw_start = record.get(CONTRACT.field_map["start_time"])
            if not isinstance(raw_start, str) or not raw_start.strip():
                excluded.append({"index": index, "reason": TIMESTAMP_INVALID,
                                 "field": "start_time"})
                continue
            try:
                parsed_utc = parse_datetime(raw_start, 0)  # 始终拿到 UTC aware 值
            except Exception:  # noqa: BLE001 - 时间不可解析即拒绝，不猜测
                excluded.append({"index": index, "reason": TIMESTAMP_INVALID,
                                 "field": "start_time"})
                continue
            local_day = self._window_local_date(raw_start, parsed_utc)
            if local_day is None:
                excluded.append({"index": index, "reason": ACTIVITY_OUT_OF_WINDOW,
                                 "field": "start_time"})
                continue
            if local_day < since or local_day > until:
                excluded.append({"index": index, "reason": ACTIVITY_OUT_OF_WINDOW,
                                 "field": "start_time"})
                continue
            kept.append(record)
        return kept, excluded

    def _window_local_date(self, raw: str, parsed_utc: datetime) -> date | None:
        """窗口判定用的本地日期。

        - 无时区文本：``start_time`` 就是设备本地墙钟，直接取日期；
        - 带 ``Z``/``+02:00`` 等显式偏移：先用**已换算好的 UTC aware 值**转到用户时区，
          不能把 UTC 墙钟再当成"某个固定偏移下的本地时间"二次换算（会多减一次偏移）；
        - 没有用户时区时，退到数据源显式固定偏移（不是丢弃记录）。
        """
        if explicit_tz_offset_minutes(raw) is None:
            return parsed_utc.replace(tzinfo=None).date()
        zone = self._require_zone()
        if zone is not None:
            return parsed_utc.astimezone(zone).date()
        if self._tz_offset_min is not None:
            fixed = timezone(timedelta(minutes=self._tz_offset_min))
            return parsed_utc.astimezone(fixed).date()
        return None

    def enrich_activities(self, records: list[NormalizedRecord]) -> dict[str, int]:
        """补齐已通过窗口校验、标准化与去重的活动。各部分失败互不影响。"""
        failures: Counter[str] = Counter()
        session = self._require_session()
        for record in records:
            for tool, apply in (
                ("get_activity", self._apply_detail),
                ("get_activity_splits", self._apply_splits),
            ):
                try:
                    payload = self._read_activity_tool(session, tool, record.source_record_id)
                    apply(record, payload)
                except (AdapterError, NormalizationError) as exc:
                    failures[f"{tool.upper()}_{getattr(exc, 'code', 'INVALID_DATA')}"] += 1

        running = [record for record in records if record.activity_type in RUNNING_TYPES]
        if running:
            try:
                fit_available = self._discover_fit_tool(session)
            except AdapterError as exc:
                failures[f"GARMIN_FIT_DISCOVERY_{exc.code}"] += 1
                fit_available = False
            if fit_available:
                for record in running:
                    try:
                        payload = self._read_activity_tool(
                            session, FIT_TOOL, record.source_record_id, include_records=True
                        )
                        self._apply_samples(record, payload)
                    except (AdapterError, NormalizationError) as exc:
                        failures[f"GARMIN_FIT_{getattr(exc, 'code', 'INVALID_DATA')}"] += 1
        return dict(failures)

    def _verify_optional_tool(self, tools: list[dict], name: str, fingerprint: str) -> bool:
        candidates = [tool for tool in tools if isinstance(tool, dict) and tool.get("name") == name]
        if not candidates:
            return False
        check = gate.verify_tools(candidates, required=(name,))
        if not check.ok or len(candidates) != 1 or fingerprint_tool(candidates[0]) != fingerprint:
            raise AdapterError("Garmin 工具契约未通过校验", code=TOOL_NOT_VERIFIED)
        self._verification_state()["tools"][name] = {
            "read_only": True, "destructive": False,
            "fingerprint": fingerprint, "fingerprint_ok": True,
        }
        return True

    def _discover_fit_tool(self, session: client.GarminSession) -> bool:
        tools, _ = session.tools_list()
        return self._verify_optional_tool(tools, FIT_TOOL, FIT_TOOL_FINGERPRINT)

    def fetch_health(self, since: date, until: date, *, latest: bool = False):
        session = self._require_session()
        tools, _ = session.tools_list()
        verified = set()
        issues = {}
        for name, fingerprint in garmin_health.TOOL_PINS.items():
            try:
                if self._verify_optional_tool(tools, name, fingerprint):
                    verified.add(name)
            except AdapterError as exc:
                issues[name] = exc.code

        def call(name: str, args: dict):
            body, meta = session.call_tool(
                name, args, guard=lambda: self._assert_tool_allowed(name, tuple(garmin_health.TOOL_PINS)),
            )
            if meta.status != 200:
                code = "AUTH_EXPIRED" if meta.status == 401 else f"HTTP_{meta.status}"
                raise AdapterError("Garmin health request failed", code=code)
            parsed, failure, _, layers = gate.parse_payload(body)
            if failure is None and layers == 1 and isinstance(parsed, list if name == "get_body_battery" else dict):
                return parsed
            result = body.get("result")
            result = result if isinstance(result, dict) else {}
            content = result.get("content")
            text = (content[0].get("text") if isinstance(content, list) and len(content) == 1
                    and isinstance(content[0], dict) and content[0].get("type") == "text" else None)
            empty = {
                "get_sleep_data": f"No sleep data found for {args.get('date')}",
                "get_hrv_data": f"No HRV data found for {args.get('date')}.",
                "get_lactate_threshold": ("No lactate threshold data found" if latest else
                                          f"No lactate threshold data found between {since} and {until}"),
                "get_body_battery": f"No body battery data found between {since} and {until}",
            }
            if (name in empty and result.get("isError", False) is False and text == empty[name]
                    and not body.get("error") and result.get("structuredContent") is None):
                return None
            raise AdapterError("Garmin health response failed validation", code="HEALTH_SHAPE_INVALID")

        def local_time(value):
            if not isinstance(value, str) or len(value) <= 10:
                return None
            try:
                offset = self._effective_offset_minutes(value, self._tz_offset_min)
                if offset is not None:
                    return parse_datetime(value, offset).replace(tzinfo=None, microsecond=0)
            except NormalizationError:
                pass
            return None

        result = garmin_health.fetch_health(since, until, verified, call, local_time, latest=latest)
        result.issues.update(issues)
        return result

    def _read_activity_tool(self, session: client.GarminSession, tool: str,
                            record_id: str, **options: Any) -> dict:
        def guard() -> None:
            self._assert_tool_allowed(tool, (*CONTRACT.tools, FIT_TOOL))

        body, meta = session.call_tool(
            tool, {"activity_id": int(record_id), **options}, guard=guard,
        )
        if meta.status != 200:
            code = "AUTH_EXPIRED" if meta.status == 401 else f"HTTP_{meta.status}"
            raise AdapterError(f"{tool} 失败（HTTP {meta.status}）", code=code)
        payload = self._parse(body, tool)
        returned_id = payload.get("id" if tool == "get_activity" else "activity_id")
        if str(returned_id) != record_id:
            raise AdapterError(f"{tool} 返回的活动 ID 不匹配", code="ACTIVITY_ID_MISMATCH")
        return payload

    @staticmethod
    def _apply_detail(record: NormalizedRecord, payload: dict) -> None:
        record.source_payload["detail"] = payload
        summary_start = record.source_payload["summary"]["start_time"]
        if explicit_tz_offset_minutes(summary_start) is None and payload.get("start_time_gmt"):
            try:
                utc_start = parse_datetime(payload["start_time_gmt"]).replace(tzinfo=None)
                local_start = parse_datetime(summary_start).replace(tzinfo=None)
                offset = (local_start - utc_start).total_seconds()
            except NormalizationError:
                pass
            else:
                if abs(offset) <= 14 * 3600 and offset % 60 == 0:
                    record.started_at = utc_start
                    record.tz_offset_min = int(offset // 60)
                    record.source_payload["_runnerdata"]["detail_time_verified"] = True
        record.moving_duration_s = _seconds(payload.get("moving_duration_seconds"))
        for field, key in (
            ("avg_hr", "avg_hr_bpm"), ("max_hr", "max_hr_bpm"), ("calories", "calories"),
            ("elevation_gain_m", "elevation_gain_meters"),
            ("elevation_loss_m", "elevation_loss_meters"),
        ):
            if getattr(record, field) is not None:
                continue
            if field in {"avg_hr", "max_hr"}:
                value, issue = parse_hr_bpm(payload.get(key), field)
                if issue:
                    record.hr_warnings.append((field, issue))
            else:
                value = _number(payload.get(key))
                if field == "calories" and value is not None:
                    value = round(value)
            setattr(record, field, value)
        if record.activity_type in RUNNING_TYPES:
            record.best_pace_s_per_km = _pace_from_speed(payload.get("max_speed_mps"))
            stride = _number(payload.get("avg_stride_length_cm"))
            record.avg_stride_m = stride / 100 if stride is not None else None
            cadence = _number(payload.get("avg_cadence"))
            record.avg_cadence_spm = round(cadence) if cadence is not None else None
        record.avg_power_w = _number(payload.get("avg_power_watts"))
        record.training_load = _number(payload.get("training_load"))
        record.raw_extras["garmin_metrics"] = {
            key: value for key, value in (
                ("aerobic_te", _number(payload.get("training_effect"))),
                ("anaerobic_te", _number(payload.get("anaerobic_training_effect"))),
                ("min_elevation_m", float_or_none(payload.get("min_elevation_meters"))),
                ("max_elevation_m", float_or_none(payload.get("max_elevation_meters"))),
            ) if value is not None and math.isfinite(value)
        }

    @staticmethod
    def _apply_splits(record: NormalizedRecord, payload: dict) -> None:
        rows = payload["laps"]
        if len(rows) > 32767 or any(not isinstance(row, dict) for row in rows):
            raise NormalizationError("Garmin 圈记录必须是对象", field_name="laps")
        laps = get_normalization_service().build_laps([
            {
                "distance_m": _number(row.get("distance_meters")),
                "duration_s": _seconds(row.get("duration_seconds")),
                "avg_pace_s_per_km": _pace_from_speed(row.get("avg_speed_mps")),
                "avg_hr": parse_hr_bpm(row.get("avg_hr_bpm"), "avg_hr")[0],
                "max_hr": parse_hr_bpm(row.get("max_hr_bpm"), "max_hr")[0],
                "elevation_gain_m": _number(row.get("elevation_gain_meters")),
            }
            for row in rows
        ])
        record.laps = laps
        record.source_payload["splits"] = payload
        record.raw_extras["garmin_lap_metrics"] = {
            str(lap.lap_index): {
                "avg_cadence_spm": _number(row.get("avg_cadence")),
                "avg_power_w": _number(row.get("avg_power_watts")),
                "elevation_loss_m": _number(row.get("elevation_loss_meters")),
            }
            for lap, row in zip(laps, rows, strict=True)
        }

    @staticmethod
    def _apply_samples(record: NormalizedRecord, payload: dict) -> None:
        streams: dict[str, list[dict]] = defaultdict(list)
        started = record.started_at.replace(tzinfo=UTC)
        for sample in payload["records"]:
            if not isinstance(sample, dict):
                raise NormalizationError("Garmin FIT 采样必须是对象", field_name="records")
            offset = int((parse_datetime(sample.get("timestamp")) - started).total_seconds())
            if offset < 0:
                continue
            for stream_type, value in (
                ("hr", _number(sample.get("heart_rate_bpm"))),
                ("pace", _pace_from_speed(sample.get("speed_mps"))),
                ("elev", float_or_none(sample.get("altitude_m"))),
            ):
                if value is not None and math.isfinite(value):
                    streams[stream_type].append({"t_offset_s": offset, "value": value})
            lat = float_or_none(sample.get("lat_deg"))
            lon = float_or_none(sample.get("lon_deg"))
            if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
                streams["gps"].append({"t_offset_s": offset, "lat": lat, "lon": lon})
        record.streams, _ = get_normalization_service().build_streams(streams)
        record.source_payload["fit_records"] = payload["records"]

    # ----------------------------------------------------------- T10 只读
    @property
    def supports_training_metrics(self) -> bool:
        return bool(self._t10_enabled and (self._t10_session is not None or self._session is not None))

    def _require_t10_capability(self) -> client.GarminSession:
        """T10 能力门禁。

        R4-C1（P2-03）：``t10_enabled=True`` **不再等于跳过验证**。它只是声明
        "产品路径已具备契约基线"，逐调用门禁仍要求有效验证状态（live 或 baseline），
        并且每次调用都会再断言一次白名单/只读/非破坏/指纹。
        """
        if self._t10_enabled:
            # 触发一次状态构建：缺少基线或指纹时在这里就失败关闭。
            self._verification_state()
            if self._t10_session is not None:
                return self._t10_session
            return self._require_session()
        if not self._allow_unverified:
            raise AdapterError(
                "T10 训练负荷/状态工具尚无真实响应样本；默认拒绝调用。"
                "仅 fake/受控测试可显式设置 allow_unverified=True。",
                code=T10_UNVERIFIED,
            )
        session = self._require_session()
        tools, _ = session.tools_list()
        check = gate.verify_tools(tools, required=CONTRACT.t10_tools)
        fingerprints_ok = (
            self._assert_fingerprints(tools) if self._enforce_pinned_fingerprints else None
        )
        self._record_live_verification(check, fingerprints_ok)
        if not check.ok:
            reasons = set(check.violations)
            if gate.MISSING_TOOL in reasons:
                code = T10_TOOL_MISSING
            elif gate.NOT_READ_ONLY in reasons:
                code = T10_NOT_READ_ONLY
            elif gate.DESTRUCTIVE_TOOL in reasons:
                code = T10_DESTRUCTIVE_TOOL
            else:
                code = "T10_TOOL_GATE_FAILED"
            raise AdapterError(
                f"T10 工具门禁失败：{sorted(reasons)}", code=code
            )
        return session

    @staticmethod
    def _t10_date(value: object, field_name: str) -> str:
        if value is None or not isinstance(value, str) or not value.strip():
            raise AdapterError(f"{field_name} 缺失", code=T10_DATE_REQUIRED)
        try:
            return date.fromisoformat(value.strip()).isoformat()
        except ValueError as exc:
            raise AdapterError(
                f"{field_name} 不是 YYYY-MM-DD：{value!r}",
                code=T10_INVALID_DATE_FORMAT,
            ) from exc

    def _call_t10(self, session: client.GarminSession,
                  tool: str, arguments: dict[str, str]) -> dict:
        # R4-C1（P2-04）：逐调用门禁必须在真正发起 tools/call 之前执行；
        # R4-C1-R1：会话恢复后的重试同样要过门禁（guard 交给底层客户端调用）。
        gate_check = lambda: self._assert_tool_allowed(tool, CONTRACT.t10_tools)  # noqa: E731
        gate_check()
        body, meta = session.call_tool(tool, arguments, guard=gate_check)
        if meta.status == 401:
            raise AdapterError("Garmin MCP 需要重新授权（HTTP 401）", code="AUTH_EXPIRED")
        if meta.status >= 500:
            raise AdapterError(
                f"{tool} 失败（HTTP {meta.status}）",
                code=f"HTTP_{meta.status}", retryable=True,
            )
        if meta.status != 200:
            raise AdapterError(
                f"{tool} 失败（HTTP {meta.status}）", code=f"HTTP_{meta.status}"
            )
        if body.get("error"):
            raise AdapterError(
                f"{tool} 返回 JSON-RPC 错误", code=T10_JSONRPC_ERROR
            )
        parsed, failure, _, layers = gate.parse_payload(body)
        if failure is not None or not isinstance(parsed, dict):
            reason = failure.reason if failure is not None else gate.NOT_OBJECT_BODY
            raise AdapterError(
                f"{tool} 响应未通过信封校验：{reason}",
                code=f"T10_GATE_{reason}",
            )
        if layers > 1:
            raise AdapterError(
                f"{tool} 响应嵌套层数异常：{layers}", code="T10_GATE_JSON_LAYERS"
            )
        return parsed

    @staticmethod
    def _t10_check_keys(data: dict, *, tool: str, allowed: tuple[str, ...],
                        required: tuple[str, ...]) -> None:
        unknown = sorted(set(data) - set(allowed))
        if unknown:
            raise AdapterError(
                f"{tool} 出现未登记字段：{unknown}", code=T10_UNKNOWN_FIELD
            )
        missing = [key for key in required if data.get(key) is None]
        if missing:
            raise AdapterError(
                f"{tool} 缺少必填字段：{missing}", code=T10_REQUIRED_FIELD_MISSING
            )

    @staticmethod
    def _t10_number(value: object, field_name: str) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise AdapterError(
                f"{field_name} 必须是数值或 null，实际 {type(value).__name__}",
                code=T10_FIELD_TYPE_INVALID,
            )
        return float(value)

    @staticmethod
    def _t10_code(value: object, field_name: str) -> str | int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise AdapterError(
                f"{field_name} 必须是字符串/整数或 null，实际 {type(value).__name__}",
                code=T10_FIELD_TYPE_INVALID,
            )
        return value

    @staticmethod
    def _t10_text(value: object, field_name: str) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise AdapterError(
                f"{field_name} 必须是字符串或 null，实际 {type(value).__name__}",
                code=T10_FIELD_TYPE_INVALID,
            )
        return value

    @staticmethod
    def _t10_device(value: object, field_name: str) -> str | int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise AdapterError(
                f"{field_name} 必须是字符串/整数或 null，实际 {type(value).__name__}",
                code=T10_FIELD_TYPE_INVALID,
            )
        return value

    def _t10_validate_numeric(self, data: dict, tool: str) -> None:
        for key in T10_NUMERIC_FIELDS:
            if key in data and data[key] is not None:
                self._t10_number(data[key], f"{tool}.{key}")

    @staticmethod
    def _t10_missing(data: dict, fields: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(key for key in fields if data.get(key) is None)

    def _t10_trend_missing(self, item: dict) -> tuple[str, ...]:
        """趋势的 raw 字段名与 canonical 不同，missing_fields 统一输出 canonical。"""
        missing: list[str] = []
        for canonical, raw in CONTRACT.t10_trend_field_map.items():
            if canonical in ("raw_status_code", "raw_status_name"):
                continue
            if item.get(raw) is None:
                missing.append(canonical)
        return tuple(dict.fromkeys(missing))

    def _t10_validate_status(self, parsed: dict, requested_date: str) -> dict:
        shape = CONTRACT.t10_shapes["get_training_status"]
        self._t10_check_keys(
            parsed, tool="get_training_status",
            allowed=shape.allowed_keys, required=shape.required_keys,
        )
        markers = any(parsed.get(key) is not None for key in T10_STATUS_MARKERS)
        if not markers:
            # Real Garmin returns exactly {"date": "..."} when the day has no
            # training-status snapshot. This is valid insufficient data, not a
            # malformed response; any other extra key still fails closed.
            if set(parsed) != {"date"}:
                raise AdapterError(
                    "get_training_status 缺少 training_status / training_status_feedback",
                    code=T10_STATUS_MISSING,
                )
        self._t10_validate_numeric(parsed, "get_training_status")
        if self._t10_date(parsed.get("date"), "status.date") != requested_date:
            raise AdapterError(
                "get_training_status 返回日期与请求不一致", code=T10_DATE_MISMATCH
            )
        reporting = self._t10_device(parsed.get("reporting_device_id"), "reporting_device_id")
        load_device = self._t10_device(parsed.get("load_device_id"), "load_device_id")
        if (reporting is not None and load_device is not None
                and str(reporting) != str(load_device)):
            raise AdapterError(
                "get_training_status 的 reporting_device_id 与 load_device_id 不一致",
                code=T10_DEVICE_MISMATCH,
            )
        return parsed

    def _t10_validate_trend(self, parsed: dict, start: str, end: str) -> dict:
        shape = CONTRACT.t10_shapes["get_training_load_trend"]
        self._t10_check_keys(
            parsed, tool="get_training_load_trend",
            allowed=shape.allowed_keys, required=shape.required_keys,
        )
        if self._t10_date(parsed.get("start_date"), "trend.start_date") != start:
            raise AdapterError("get_training_load_trend 起始日期不一致",
                               code=T10_DATE_MISMATCH)
        if self._t10_date(parsed.get("end_date"), "trend.end_date") != end:
            raise AdapterError("get_training_load_trend 结束日期不一致",
                               code=T10_DATE_MISMATCH)
        trend = parsed.get("trend")
        if not isinstance(trend, list):
            raise AdapterError("get_training_load_trend.trend 不是数组",
                               code=T10_REQUIRED_FIELD_MISSING)
        days = parsed.get("days_with_data")
        if isinstance(days, bool) or not isinstance(days, int):
            raise AdapterError("days_with_data 必须是整数", code=T10_FIELD_TYPE_INVALID)
        if days != len(trend):
            raise AdapterError(
                f"days_with_data={days} 与 trend 条数 {len(trend)} 不一致",
                code=T10_DAYS_WITH_DATA_MISMATCH,
            )
        start_day = date.fromisoformat(start)
        end_day = date.fromisoformat(end)
        devices: set[str] = set()
        for item in trend:
            if not isinstance(item, dict):
                raise AdapterError("trend[] 项不是对象", code=T10_FIELD_TYPE_INVALID)
            self._t10_check_keys(
                item, tool="get_training_load_trend.trend[]",
                allowed=T10_TREND_ENTRY_ALLOWED_KEYS,
                required=T10_TREND_ENTRY_REQUIRED_KEYS,
            )
            entry_date = self._t10_date(item.get("date"), "trend[].date")
            day = date.fromisoformat(entry_date)
            if day < start_day or day > end_day:
                raise AdapterError(
                    f"trend[] 日期 {entry_date} 超出请求范围",
                    code=T10_ENTRY_DATE_OUT_OF_RANGE,
                )
            self._t10_validate_numeric(item, "get_training_load_trend.trend[]")
            device = self._t10_device(item.get("reporting_device_id"), "trend[].reporting_device_id")
            if device is not None:
                devices.add(str(device))
        if len(devices) > 1:
            raise AdapterError(
                f"trend[] 混合了多个设备：{sorted(devices)}", code=T10_MIXED_DEVICES
            )
        return parsed

    def fetch_training_status(self, date: str | None = None) -> TrainingStatusSnapshot:
        """只读获取单日训练状态；默认未验证拒绝，不自动联动活动同步。"""
        requested_date = self._t10_date(date, "date")
        session = self._require_t10_capability()
        parsed = self._call_t10(session, "get_training_status", {"date": requested_date})
        parsed = self._t10_validate_status(parsed, requested_date)
        missing = list(self._t10_missing(parsed, T10_STATUS_LOAD_FIELDS))
        if parsed.get("training_status") is None:
            missing.append("raw_status_code")
        if parsed.get("training_status_feedback") is None:
            missing.append("raw_status_name")
        return TrainingStatusSnapshot(
            date=requested_date,
            raw_status_code=self._t10_code(parsed.get("training_status"), "training_status"),
            raw_status_name=self._t10_text(
                parsed.get("training_status_feedback"), "training_status_feedback"
            ),
            reporting_device_id=self._t10_device(
                parsed.get("reporting_device_id"), "reporting_device_id"
            ),
            load_device_id=self._t10_device(parsed.get("load_device_id"), "load_device_id"),
            acute_load=self._t10_number(parsed.get("acute_load"), "acute_load"),
            chronic_load=self._t10_number(parsed.get("chronic_load"), "chronic_load"),
            load_ratio=self._t10_number(parsed.get("load_ratio"), "load_ratio"),
            acwr_status=self._t10_text(parsed.get("acwr_status"), "acwr_status"),
            acwr_percent=self._t10_number(parsed.get("acwr_percent"), "acwr_percent"),
            optimal_chronic_load_min=self._t10_number(
                parsed.get("optimal_chronic_load_min"), "optimal_chronic_load_min"
            ),
            optimal_chronic_load_max=self._t10_number(
                parsed.get("optimal_chronic_load_max"), "optimal_chronic_load_max"
            ),
            data=dict(parsed),
            missing_fields=tuple(dict.fromkeys(missing)),
            verified=False,
        )

    def fetch_training_load_trend(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> TrainingLoadTrend:
        """只读获取每日负荷趋势；默认未验证拒绝，不自动联动活动同步。"""
        start = self._t10_date(start_date, "start_date")
        end = self._t10_date(end_date, "end_date")
        start_day = date.fromisoformat(start)
        end_day = date.fromisoformat(end)
        if start_day > end_day:
            raise AdapterError("start_date 不能晚于 end_date", code=T10_INVALID_DATE_RANGE)
        if (end_day - start_day).days + 1 > T10_MAX_TREND_DAYS:
            raise AdapterError(
                f"日期跨度超过 {T10_MAX_TREND_DAYS} 天", code=T10_DATE_RANGE_TOO_LARGE
            )
        session = self._require_t10_capability()
        parsed = self._call_t10(
            session, "get_training_load_trend",
            {"start_date": start, "end_date": end},
        )
        parsed = self._t10_validate_trend(parsed, start, end)
        points: list[TrainingLoadPoint] = []
        for item in parsed["trend"]:
            missing = list(self._t10_trend_missing(item))
            if item.get("training_status_code") is None:
                missing.append("raw_status_code")
            if item.get("training_status") is None:
                missing.append("raw_status_name")
            points.append(
                TrainingLoadPoint(
                    date=item["date"],
                    reporting_device_id=self._t10_device(
                        item.get("reporting_device_id"), "reporting_device_id"
                    ),
                    raw_status_code=self._t10_code(
                        item.get("training_status_code"), "training_status_code"
                    ),
                    raw_status_name=self._t10_text(
                        item.get("training_status"), "training_status"
                    ),
                    acute_load=self._t10_number(item.get("atl"), "atl"),
                    chronic_load=self._t10_number(item.get("ctl"), "ctl"),
                    acwr=self._t10_number(item.get("acwr"), "acwr"),
                    acwr_status=self._t10_text(item.get("acwr_status"), "acwr_status"),
                    acwr_percent=self._t10_number(item.get("acwr_percent"), "acwr_percent"),
                    optimal_chronic_load_min=self._t10_number(
                        item.get("optimal_chronic_load_min"), "optimal_chronic_load_min"
                    ),
                    optimal_chronic_load_max=self._t10_number(
                        item.get("optimal_chronic_load_max"), "optimal_chronic_load_max"
                    ),
                    data=dict(item),
                    missing_fields=tuple(dict.fromkeys(missing)),
                )
            )
        return TrainingLoadTrend(
            start_date=start,
            end_date=end,
            days_with_data=parsed["days_with_data"],
            points=points,
            verified=False,
        )

    def _parse(self, body: dict, tool: str) -> dict:
        parsed, failure, _, layers = gate.parse_payload(body)
        if failure is not None or not isinstance(parsed, dict):
            code = failure.reason if failure is not None else gate.NOT_OBJECT_BODY
            raise AdapterError(f"响应未通过信封校验：{code}", code=f"GATE_{code}")
        shape = CONTRACT.shapes[tool]
        # R4-C1（P2-05）：`verified` 标记必须在 Garmin 路径真正生效，
        # 否则它只是注释里的约定；未验证形状默认拒绝（测试可用 allow_unverified 显式放开）。
        if not getattr(shape, "verified", False) and not self._allow_unverified:
            raise AdapterError(
                f"{tool} 的响应形状尚未验证（SHAPE_UNVERIFIED）", code=gate.SHAPE_UNVERIFIED
            )
        node: Any = parsed
        for key in shape.container:
            if not isinstance(node, dict) or key not in node:
                raise AdapterError(f"{tool} 响应缺少容器 {'/'.join(shape.container)}",
                                   code="GATE_RESPONSE_SHAPE_UNKNOWN")
            node = node[key]
        if shape.is_list and not isinstance(node, list):
            raise AdapterError(f"{tool} 容器不是数组", code="GATE_RESPONSE_SHAPE_UNKNOWN")
        if layers > 1:
            # 服务端返回的是 JSON 字符串（1 层），出现多层说明协议已变化。
            raise AdapterError(f"{tool} 响应嵌套层数异常：{layers}", code="GATE_JSON_LAYERS")
        return parsed

    # ---------------------------------------------------------------- 规范化
    def normalize_records(self, records: Iterable[dict]) -> NormalizeOutcome:
        """标准化活动记录。

        R4-C1：时区来源优先级 = 记录自带显式偏移 > 用户时区（按该活动本地日期取偏移）
        > 数据源固定偏移。三者都没有时整批拒绝（``TZ_OFFSET_UNKNOWN``），不猜 +08:00；
        用户时区配置存在但无法解析时抛 ``TZ_INVALID``（配置级显式失败）。
        """
        items = list(records)
        zone = self._require_zone()
        if zone is None and self._tz_offset_min is None:
            return NormalizeOutcome(
                ok=False,
                reason=TZ_OFFSET_UNKNOWN,
                rejected=[{"index": i, "reason": TZ_OFFSET_UNKNOWN, "field": "tz_offset_min"}
                          for i, _ in enumerate(items)],
            )
        normalized: list[NormalizedRecord] = []
        rejected: list[dict] = []
        for index, record in enumerate(items):
            try:
                normalized.append(self._normalize_one(record, self._tz_offset_min))
            except AdapterError:
                raise
            except _Rejected as exc:
                rejected.append({"index": index, "reason": exc.reason, "field": exc.field_name})
        return NormalizeOutcome(ok=not rejected, records=normalized, rejected=rejected)

    def _effective_offset_minutes(self, started_raw: str,
                                  fallback: int | None) -> int | None:
        """该条记录应使用的 UTC 偏移（分钟，东为正）。

        - 文本自带 ``Z``/``+08:00`` → 用它，**不再**二次套用时区（避免双重偏移）；
        - 否则按该活动自己的本地日期向 zoneinfo 取偏移（夏令时/历史变更自动正确）；
        - 没有用户时区时退回数据源固定偏移。
        """
        explicit = explicit_tz_offset_minutes(started_raw)
        if explicit is not None:
            return explicit
        local_naive = parse_datetime(started_raw, 0).replace(tzinfo=None)
        zone_offset = self._local_offset_minutes(local_naive)
        return zone_offset if zone_offset is not None else fallback

    def normalize(self, raw: dict) -> NormalizedRecord:
        """满足 ``SourceAdapter`` 协议的单项入口。"""
        outcome = self.normalize_records([raw])
        if not outcome.records:
            reason = outcome.reason or (outcome.rejected[0]["reason"] if outcome.rejected else "UNKNOWN")
            raise AdapterError(f"Garmin 记录无法规范化：{reason}", code=f"NORMALIZE_{reason}")
        return outcome.records[0]

    def _normalize_one(self, record: Mapping[str, object], tz_offset_min: int) -> NormalizedRecord:
        if not isinstance(record, Mapping):
            raise _Rejected(FIELD_TYPE_INVALID)

        def value(field_name: str) -> object:
            key = CONTRACT.field_map.get(field_name)
            if key is None or key not in record or record.get(key) is None:
                raise _Rejected(FIELD_MISSING, field=field_name)
            return record[key]

        activity_id = value("id")
        if isinstance(activity_id, bool):
            raise _Rejected(ACTIVITY_ID_INVALID, field="id")
        if isinstance(activity_id, (int, str)):
            try:
                activity_id = int(str(activity_id).strip())
            except ValueError as exc:
                raise _Rejected(ACTIVITY_ID_INVALID, field="id") from exc
        else:
            raise _Rejected(ACTIVITY_ID_INVALID, field="id")
        if activity_id <= 0:
            raise _Rejected(ACTIVITY_ID_INVALID, field="id")

        type_key = value("type")
        if not isinstance(type_key, str) or not type_key.strip():
            raise _Rejected(FIELD_TYPE_INVALID, field="type")
        activity_type, sport_unknown = normalize_sport_type(type_key)

        started_raw = value("start_time")
        if not isinstance(started_raw, str) or not started_raw.strip():
            raise _Rejected(TIMESTAMP_INVALID, field="start_time")
        try:
            effective_offset = self._effective_offset_minutes(started_raw, tz_offset_min)
        except AdapterError:
            raise
        except Exception as exc:  # noqa: BLE001 - 解析失败一律按时间非法收敛
            raise _Rejected(TIMESTAMP_INVALID, field="start_time") from exc
        if effective_offset is None:
            raise _Rejected(TZ_OFFSET_UNKNOWN, field="tz_offset_min")
        try:
            started_at = parse_datetime(started_raw, effective_offset)
        except Exception as exc:  # noqa: BLE001 - NormalizationError 与 ValueError 统一收敛
            raise _Rejected(TIMESTAMP_INVALID, field="start_time") from exc
        # 库列是 naive UTC：入库前去掉 tzinfo，避免不同驱动的时区截断差异。
        started_at = started_at.astimezone(UTC).replace(tzinfo=None)

        distance_raw = value("distance")
        if isinstance(distance_raw, bool) or not isinstance(distance_raw, (int, float)):
            raise _Rejected(FIELD_TYPE_INVALID, field="distance")
        distance_m = float(distance_raw)
        if not math.isfinite(distance_m) or not 0 <= distance_m <= MAX_DISTANCE_M:
            raise _Rejected(VALUE_OUT_OF_RANGE, field="distance")

        duration_raw = value("duration")
        if isinstance(duration_raw, bool) or not isinstance(duration_raw, (int, float)):
            raise _Rejected(FIELD_TYPE_INVALID, field="duration")
        duration_s = _seconds(duration_raw)
        if duration_s is None or duration_s <= 0:
            raise _Rejected(VALUE_OUT_OF_RANGE, field="duration")

        warnings: list[str] = []
        if sport_unknown:
            warnings.append(f"未收录的运动类型 {type_key!r}，按 other 入库（不猜测归类）")
        if distance_m == 0:
            warnings.append("distance_m = 0，需人工确认是否有效记录")

        avg_hr, max_hr, hr_warnings = self._hr(record)
        consumed = {key for key in CONTRACT.field_map.values() if key}
        unmapped = sorted(k for k in record if k not in consumed)
        extras = {k: record[k] for k in unmapped}
        extras["garmin_type"] = type_key

        calories = _number(record.get(CONTRACT.field_map["calories"]))
        return NormalizedRecord(
            source_type=self.source_type,
            source_record_id=str(activity_id),
            activity_type=activity_type,
            started_at=started_at,
            tz_offset_min=effective_offset,
            duration_s=duration_s,
            distance_m=distance_m,
            avg_hr=avg_hr,
            max_hr=max_hr,
            calories=round(calories) if calories is not None else None,
            elevation_gain_m=_number(record.get(CONTRACT.field_map["elevation_gain"])),
            elevation_loss_m=_number(record.get(CONTRACT.field_map["elevation_loss"])),
            title=(str(record.get(CONTRACT.field_map["name"])).strip()
                   if record.get(CONTRACT.field_map["name"]) else None),
            raw_extras=extras,
            source_payload={
                "summary": dict(record),
                "_runnerdata": {
                    "summary_started_at": started_at.isoformat(),
                    "summary_tz_offset_min": effective_offset,
                },
            },
            source_summary_metrics={"avg_hr": avg_hr, "max_hr": max_hr, "avg_pace_s_per_km": None},
            warnings=warnings,
            hr_warnings=hr_warnings,
            unmapped_fields=unmapped,
        )

    def _hr(self, record: Mapping[str, object]) -> tuple[int | None, int | None, list[tuple[str, str]]]:
        """心率：可解析就保留原值；越界只记警告（统计侧自行排除，见 core/hr.py）。"""
        issues: list[tuple[str, str]] = []
        parsed_avg, avg_issue = parse_hr_bpm(record.get(CONTRACT.field_map["avg_hr"]), "avg_hr")
        parsed_max, max_issue = parse_hr_bpm(record.get(CONTRACT.field_map["max_hr"]), "max_hr")
        if avg_issue:
            issues.append(("avg_hr", avg_issue))
        if max_issue:
            issues.append(("max_hr", max_issue))
        if parsed_avg is not None and parsed_max is not None and parsed_max < parsed_avg:
            issues.append(("max_hr", "max_hr < avg_hr，疑似字段错位；保留原值，不自动交换"))
        return parsed_avg, parsed_max, issues


def get_garmin_adapter(**kwargs: Any) -> GarminMCPAdapter:
    return GarminMCPAdapter(**kwargs)


__all__ = [
    "ACTIVITY_ID_INVALID",
    "ACTIVITY_LIMIT_EXCEEDED",
    "ACTIVITY_OUT_OF_WINDOW",
    "DEFAULT_MAX_PAGES",
    "DEFAULT_PAGE_SIZE",
    "FIELD_MISSING",
    "FIELD_TYPE_INVALID",
    "FetchOutcome",
    "GATE_PAGE_CURSOR_INVALID",
    "GATE_PAGE_CURSOR_MISSING",
    "GATE_PAGE_LOOP",
    "GATE_PAGE_OVERFLOW",
    "GATE_PAGINATION_INVALID",
    "GarminMCPAdapter",
    "TOOL_DESTRUCTIVE",
    "TOOL_NOT_ALLOWED",
    "TOOL_NOT_READ_ONLY",
    "TOOL_NOT_VERIFIED",
    "TZ_INVALID",
    "MAX_PAGE_SIZE",
    "NormalizeOutcome",
    "T10_DATE_RANGE_TOO_LARGE",
    "T10_DATE_REQUIRED",
    "T10_DEVICE_MISMATCH",
    "T10_INVALID_DATE_FORMAT",
    "T10_INVALID_DATE_RANGE",
    "T10_MIXED_DEVICES",
    "T10_STATUS_MISSING",
    "T10_TOOL_MISSING",
    "T10_NOT_READ_ONLY",
    "T10_UNVERIFIED",
    "TIMESTAMP_INVALID",
    "TZ_OFFSET_UNKNOWN",
    "TrainingLoadPoint",
    "TrainingLoadTrend",
    "TrainingStatusSnapshot",
    "VALUE_OUT_OF_RANGE",
    "WINDOW_PAD_DAYS",
    "get_garmin_adapter",
]
