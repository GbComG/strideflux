"""COROS MCP 数据源适配器（Phase 2）。

职责：取数（``querySportRecords``）+ 严格形状门禁 + 字段规范化。
**不落库**、不写 ``activities`` / ``activity_sources``、不做事务与幂等（Phase 3）。

缺少显式契约时未验证即拒绝。正式中国区数据源通过 source_adapter 选择生产契约：

- 响应形状来自 ``coros_contract.SHAPES``，当前全部 ``UNVERIFIED`` →
  ``fetch_sport_records`` 在默认配置下返回 ``SHAPE_UNVERIFIED``，不会解析；
- 字段名与单位来自 ``FieldMap`` / ``UnitPolicy``，默认 ``UNVERIFIED`` →
  ``normalize_records`` 直接拒绝，不做任何换算。

测试通过注入显式 ``ShapeSpec``/``FieldMap``/``UnitPolicy`` 来驱动解析与换算，
这些注入值属于 fake fixture，**不构成对真实单位的验证**。
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.adapters import coros_contract as contract, coros_gate as gate
from app.adapters import coros_mcp_client as client
from app.adapters.base import (
    AdapterError,
    CapabilitySet,
    ConnectionResult,
    PageCursor,
    PageResult,
    SourceConfig,
    ToolInfo,
)
from app.core.hr import parse_hr_bpm
from app.adapters.coros_activity_detail_text import parse_detail_response
from app.adapters.coros_activity_laps import parse_laps_response
from app.adapters.coros_records_text import parse_records_response
from app.adapters.coros_contract import (
    DEFAULT_FIELD_MAP,
    DistanceUnit,
    PINNED_SCHEMA_HASHES,
    SHAPES,
    UNVERIFIED_POLICY,
    FieldMap,
    LapFieldMap,
    ShapeSpec,
    UnitPolicy,
    sport_category,
)
from app.services.normalization import (
    NormalizedRecord,
    NormalizationError,
    get_normalization_service,
    is_placeholder_value,
    meters_from_distance,
    pace_to_seconds_per_km,
    parse_datetime,
    seconds_from_any,
)

#: 输入参数上界：schema 未声明最大值，只做本地防呆（避免一次拉全量）。
DEFAULT_LIMIT = 200

_CANONICAL_LAP_FIELDS = LapFieldMap(
    distance="distance_m", duration="duration_s", cumulative_time="cumulative_s",
    avg_pace="avg_pace_s_per_km", avg_power="avg_power_w", avg_hr="avg_hr", max_hr="max_hr",
    avg_cadence="avg_cadence_spm", ground_contact_time="ground_contact_time_ms",
    avg_stride="avg_stride_m", vertical_oscillation="vertical_oscillation_mm",
)
MAX_LIMIT = 500

# ---- 拒绝原因（Phase 3 会映射到 skipped_invalid + SyncEvent）----
CONTRACT_UNVERIFIED = "CONTRACT_UNVERIFIED"
FIELD_MAP_UNVERIFIED = "FIELD_MAP_UNVERIFIED"
UNITS_UNVERIFIED = "UNITS_UNVERIFIED"
TIMESTAMP_UNIT_UNVERIFIED = "TIMESTAMP_UNIT_UNVERIFIED"
FIELD_MISSING = "FIELD_MISSING"
FIELD_TYPE_INVALID = "FIELD_TYPE_INVALID"
SPORT_CODE_INVALID = "SPORT_CODE_INVALID"
SPORT_CODE_UNKNOWN = "SPORT_CODE_UNKNOWN"
VALUE_OUT_OF_RANGE = "VALUE_OUT_OF_RANGE"


@dataclass(slots=True)
class FetchOutcome:
    ok: bool
    records: list[dict] = field(default_factory=list)
    reason: str | None = None
    http_meta: dict = field(default_factory=dict)
    truncated: bool = False


@dataclass(slots=True)
class NormalizeOutcome:
    ok: bool
    records: list[NormalizedRecord] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    reason: str | None = None

    @property
    def partial(self) -> bool:
        return bool(self.records) and bool(self.rejected)


def _yyyymmdd(value: date) -> str:
    return value.strftime("%Y%m%d")


def _positive_metric(value: object) -> tuple[float | None, bool]:
    """来源的可选数值：空/占位/0 都视为未知；返回 (值, 是否零值)。"""
    if value is None or is_placeholder_value(value) or value == "":
        return None, False
    if isinstance(value, bool):
        return None, False
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None, False
    if number != number or number in (float("inf"), float("-inf")):
        return None, False
    if number <= 0:
        return None, number == 0
    return number, False


def _optional_hr(value: object) -> int | None:
    if value is None or is_placeholder_value(value) or value == "":
        return None
    number, _zero = _positive_metric(value)
    if number is None:
        return None
    parsed, issue = parse_hr_bpm(number, "lap_hr")
    return None if issue else parsed


class CorosMCPAdapter:
    """COROS（高驰）MCP 适配器：只读、fail-closed。"""

    source_type = "coros_mcp"

    def __init__(
        self,
        *,
        token_provider: Callable[[], str] | None = None,
        shapes: Mapping[str, ShapeSpec] | None = None,
        field_map: FieldMap = DEFAULT_FIELD_MAP,
        policy: UnitPolicy = UNVERIFIED_POLICY,
        lap_field_map: LapFieldMap | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> None:
        self._token_provider = token_provider
        self._shapes = dict(shapes if shapes is not None else SHAPES)
        self._field_map = field_map
        self._production = self._shapes.get("querySportRecords") == contract.PRODUCTION_RECORDS_SHAPE
        self._policy = policy
        self._lap_field_map = lap_field_map
        self._limit = max(1, min(int(limit), MAX_LIMIT))
        self._pinned = dict(PINNED_SCHEMA_HASHES)
        self._sync_zone: ZoneInfo | None = None

    def set_timezone(self, name: str | None) -> None:
        """Use the user's business time zone for provider date parameters."""
        self._sync_zone = ZoneInfo(name) if name is not None else None

    # ------------------------------------------------------------------ 基础
    def _token(self) -> str:
        if self._token_provider is None:
            raise AdapterError("COROS 尚未授权：缺少 token provider", code="AUTH_REQUIRED")
        return self._token_provider()

    def _shape(self, tool: str) -> ShapeSpec:
        spec = self._shapes.get(tool)
        if spec is None:
            raise AdapterError(f"未登记形状契约：{tool}", code="SHAPE_NOT_DECLARED")
        return spec

    def list_tools(self, session_id: str | None = None) -> tuple[list[dict], list[str]]:
        """``tools/list``（支持服务端 nextCursor 翻页，最多 6 页）。

        ``session_id`` 由 ``test_connection`` 的 initialize 返回；复用同一会话
        能避免把已建立的 MCP 会话丢弃后重新发一次无会话的 tools/list。
        """
        tools: list[dict] = []
        cursor: str | None = None
        for _ in range(6):
            params = {"cursor": cursor} if cursor else {}
            body, meta = client.rpc(self._token(), "tools/list", params, session_id)
            if meta.status != 200:
                raise AdapterError(f"tools/list 失败（HTTP {meta.status}）",
                                   code=f"TOOLS_LIST_HTTP_{meta.status}",
                                   retryable=meta.status >= 500)
            if body.get("error"):
                raise AdapterError("tools/list 返回 JSON-RPC 错误", code="TOOLS_LIST_JSONRPC_ERROR")
            result = body.get("result") or {}
            for tool in result.get("tools") or []:
                tools.append(gate.sanitize_tool(tool))
            cursor = result.get("nextCursor")
            if not cursor:
                return tools, []
        return tools, ["TOOLS_LIST_TOO_MANY_PAGES"]

    # ------------------------------------------------------------ 基础协议实现
    def test_connection(self, cfg: SourceConfig) -> ConnectionResult:
        started = time.time()
        try:
            session_id, _ = client.start_session(self._token())
            tools, warnings = self.list_tools(session_id=session_id)
            check = gate.verify_tools(tools, pinned=self._pinned)
            latency = int((time.time() - started) * 1000)
            if not check.ok:
                return ConnectionResult(
                    reachable=True, authenticated=True,
                    message=f"COROS 已连接，但工具校验未通过：{sorted(set(check.violations))}",
                    latency_ms=latency,
                    details={"session": bool(session_id), "violations": check.violations,
                             "hashes": check.hashes},
                )
            return ConnectionResult(
                reachable=True, authenticated=True,
                message=f"COROS 已连接；只读工具 {len(check.tools)} 个通过校验",
                latency_ms=latency,
                details={"session": bool(session_id), "hashes": check.hashes, "warnings": warnings},
            )
        except AdapterError as exc:
            # 未授权或连不上时，不声称"已连接"，也不假装工具清单已验证。
            reachable = exc.code not in ("TRANSPORT_ERROR", "AUTH_REQUIRED", "COROS_PROXY_UNAVAILABLE")
            return ConnectionResult(reachable=reachable, authenticated=False,
                                    message=f"{exc.code}: {exc}（COROS 接入未验证，待验证）",
                                    details={"code": exc.code})

    def list_capabilities(self, cfg: SourceConfig) -> CapabilitySet:
        try:
            tools, warnings = self.list_tools()
        except AdapterError as exc:
            return CapabilitySet(
                tools=[],
                supports_incremental=False,
                supports_pagination=False,
                page_size_max=self._limit,
                notes=[f"{exc.code}: COROS 工具清单未验证（待验证；需用户完成授权后才能确认）"],
            )
        check = gate.verify_tools(tools, pinned=self._pinned)
        blocked = {item.get("tool") for item in check.violations_detail
                   if item.get("reason") in (gate.NOT_READ_ONLY, gate.DESTRUCTIVE_TOOL,
                                             gate.SCHEMA_HASH_MISMATCH, gate.MALFORMED_TOOL)}
        return CapabilitySet(
            tools=[ToolInfo(name=name, description=(spec.get("description") or "")[:120],
                            verified=name not in blocked) for name, spec in check.tools.items()],
            # COROS 只支持绝对日期区间查询：没有水位字段、没有游标/页码，
            # 因此不支持增量续传，也不能声称 supports_incremental。
            supports_incremental=False,
            supports_pagination=False,
            page_size_max=self._limit,
            notes=[
                "仅支持绝对日期区间重取（startDate/endDate），不支持水位续传与游标分页",
                "querySportRecords 无分页参数（仅 limit），不可增量翻页",
                *warnings,
                *(["工具校验未通过：" + ",".join(sorted(set(check.violations)))] if not check.ok else []),
            ],
        )

    def fetch_page(self, cfg: SourceConfig, cursor: PageCursor | None,
                   since: datetime | None, until: datetime | None) -> PageResult:
        if cursor is not None:
            raise AdapterError("COROS querySportRecords 不支持分页游标", code="NO_PAGINATION")
        now = datetime.now(UTC)
        start = since or now
        end = until or now
        # SyncService passes naive UTC. Explicit offsets from direct callers
        # retain their instant before conversion to the query's calendar days.
        start = start.replace(tzinfo=UTC) if start.tzinfo is None else start
        end = end.replace(tzinfo=UTC) if end.tzinfo is None else end
        if start.astimezone(UTC) > end.astimezone(UTC):
            raise AdapterError("since 不能晚于 until", code="INVALID_DATE_RANGE")
        zone = self._sync_zone or timezone(
            timedelta(minutes=self._policy.tz_offset_min if self._policy.verified else 0)
        )
        start_day = start.astimezone(zone).date()
        end_day = end.astimezone(zone).date()
        outcome = self.fetch_sport_records(since=start_day, until=end_day)
        return PageResult(
            records=outcome.records,
            next_cursor=None,
            has_more=False,
            server_meta={
                "http": outcome.http_meta,
                "truncated": outcome.truncated,
                "limit": self._limit,
                "limit_reached": outcome.truncated,
                "window": {"since": start_day.isoformat(), "until": end_day.isoformat()},
            },
            enforce_requested_window=True,
        )

    # ------------------------------------------------------------------ 取数
    def fetch_sport_records(self, *, since: date, until: date, limit: int | None = None,
                            sport_type_codes: list[int] | None = None) -> FetchOutcome:
        """调用 ``querySportRecords``：只用已确认参数，不加不存在的分页参数。"""
        if since > until:
            raise AdapterError("since 不能晚于 until", code="INVALID_DATE_RANGE")
        effective_limit = max(1, min(int(limit or self._limit), MAX_LIMIT))
        arguments = {
            "startDate": _yyyymmdd(since),
            "endDate": _yyyymmdd(until),
            "limit": effective_limit,
        }
        if sport_type_codes is not None:
            arguments["sportTypeCodes"] = sport_type_codes
        token = self._token()
        if self._production:
            body, meta = client.call_readonly_records(token, arguments, production=True)
        else:
            body, meta = client.call_readonly_records(token, arguments)
        if meta.status == 401:
            raise AdapterError("COROS 需要重新授权（HTTP 401）", code="AUTH_EXPIRED")
        if meta.status != 200:
            raise AdapterError(f"querySportRecords 失败（HTTP {meta.status}）",
                               code=f"HTTP_{meta.status}", retryable=meta.status >= 500)

        spec = self._shape("querySportRecords")
        if spec.verified and spec.format == "records_text":
            parsed = parse_records_response(body)
            if not parsed.ok:
                raise AdapterError("Invalid COROS records text", code=f"GATE_{parsed.error}")
            expected_window = (since.isoformat(), until.isoformat())
            actual_window = (parsed.header["window_start"], parsed.header["window_end"])
            if expected_window != actual_window or len(parsed.records) > effective_limit:
                raise AdapterError("COROS records scope mismatch", code="COROS_RECORDS_SCOPE_MISMATCH")
            return FetchOutcome(
                ok=True,
                records=[{**row, "_records_response": body} for row in parsed.records],
                http_meta={**meta.as_dict(), "gate": "ok", "format": spec.format},
                truncated=len(parsed.records) >= effective_limit,
            )
        outcome = gate.parse_with_shape(body, spec)
        if not outcome.ok:
            raise AdapterError(f"响应未通过门禁：{outcome.reason}", code=f"GATE_{outcome.reason}")
        return FetchOutcome(
            ok=True,
            records=outcome.records,
            http_meta={**meta.as_dict(), "gate": "ok", "json_layers": outcome.json_layers},
            truncated=len(outcome.records) >= effective_limit,
        )

    # ---------------------------------------------------------------- 规范化
    def normalize_records(self, records: Iterable[dict]) -> NormalizeOutcome:
        """把原始记录转成 ``NormalizedRecord``；合同或单位未验证时整体拒绝。"""
        contract_problem = self._contract_problem()
        if contract_problem is not None:
            return NormalizeOutcome(ok=False, reason=contract_problem,
                                    rejected=[{"index": i, "reason": contract_problem}
                                              for i, _ in enumerate(records)])
        normalized: list[NormalizedRecord] = []
        rejected: list[dict] = []
        for index, record in enumerate(records):
            try:
                normalized.append(self._normalize_one(record))
            except _Rejected as exc:
                rejected.append({"index": index, "reason": exc.reason, "field": exc.field})
        return NormalizeOutcome(ok=not rejected, records=normalized, rejected=rejected)

    def normalize(self, raw: dict) -> NormalizedRecord:
        """满足 ``SourceAdapter`` 协议的单项入口。"""
        outcome = self.normalize_records([raw])
        if not outcome.records:
            reason = outcome.reason or (outcome.rejected[0]["reason"] if outcome.rejected else "UNKNOWN")
            raise AdapterError(f"COROS 记录无法规范化：{reason}", code=f"NORMALIZE_{reason}")
        return outcome.records[0]

    def normalize_activity(
        self,
        summary: Mapping[str, object],
        *,
        lap_groups: Mapping[str, Iterable[Mapping[str, object]]] | None = None,
        lap_rows: Iterable[Mapping[str, object]] | None = None,
        source_payload: dict | None = None,
        canonical_laps: bool = False,
    ) -> NormalizedRecord:
        """标准化一条活动，并把多套圈分组分别挂到 NormalizedRecord。

        这是离线样本与未来真实补全共用的入口：摘要失败才拒绝活动；圈分组缺失
        或单行损坏只记录 warning，不丢弃已通过校验的活动摘要。
        """
        record = self._normalize_one(summary)
        raw_groups: dict[str, list[dict]] = {}
        if lap_groups is not None:
            for key, rows in lap_groups.items():
                name = str(key).strip()
                if not name:
                    continue
                raw_groups[name] = [dict(row) for row in rows if isinstance(row, Mapping)]
        elif lap_rows is not None:
            raw_groups["_flat"] = [dict(row) for row in lap_rows if isinstance(row, Mapping)]

        payload = dict(source_payload or record.source_payload or {})
        payload.setdefault("summary", dict(summary))
        if raw_groups:
            payload["lapGroups"] = {key: list(rows) for key, rows in raw_groups.items()}
        record.source_payload = payload

        if not raw_groups:
            return record
        field_map = _CANONICAL_LAP_FIELDS if canonical_laps else self._lap_field_map
        if field_map is None or not field_map.verified:
            record.warnings.append("圈字段映射未验证；仅保留摘要与原始载荷")
            return record
        distance_unit = "m" if canonical_laps else self._policy.distance_unit
        if not canonical_laps and (distance_unit == "UNVERIFIED" or self._policy.duration_unit == "UNVERIFIED"):
            record.warnings.append("圈距离/时长单位未验证；仅保留摘要与原始载荷")
            return record

        groups: dict[str, list] = {}
        group_extras: dict[str, list[dict]] = {}
        for key, rows in raw_groups.items():
            laps, extras, invalid = self._normalize_lap_group(
                rows, field_map, distance_unit, canonical_laps=canonical_laps,
            )
            if invalid and canonical_laps:
                # An incomplete snapshot must not replace previously imported laps.
                raise NormalizationError("圈分组包含无法规范化的行", field_name="laps")
            if invalid:
                record.warnings.append(f"圈分组 {key} 有 {invalid} 行无法标准化，已跳过")
            if not laps:
                record.warnings.append(f"圈分组 {key} 没有可用圈数据")
                continue
            if key == "_flat":
                by_distance: dict[int, list] = {}
                extra_by_distance: dict[int, list] = {}
                for lap, extra in zip(laps, extras, strict=True):
                    bucket = int(round(lap.distance_m))
                    by_distance.setdefault(bucket, []).append(lap)
                    extra_by_distance.setdefault(bucket, []).append(extra)
                for distance, items in by_distance.items():
                    group_key = f"{distance}m"
                    groups[group_key] = items
                    group_extras[group_key] = extra_by_distance[distance]
            else:
                groups[key] = laps
                group_extras[key] = extras

        if not groups and not canonical_laps:
            return record
        # 以“单圈距离最大”的组作为通用 activity_laps；其余组完整保留在来源专属 JSON。
        primary = max(groups, default=None,
                      key=lambda key: sum(lap.distance_m for lap in groups[key]) / len(groups[key]))
        record.lap_groups = groups
        record.lap_group_extras = group_extras
        record.lap_group_primary = primary
        record.laps = groups[primary] if primary is not None else []
        if len(groups) > 1:
            record.warnings.append(
                "同一活动存在 " + " / ".join(f"{k}:{len(v)}" for k, v in groups.items())
                + f" 套圈分组；通用表保存 {primary}，其余保留为来源专属数据"
            )
        return record

    def _normalize_lap_group(
        self, rows: Iterable[Mapping[str, object]], lf: LapFieldMap, distance_unit: DistanceUnit,
        *, canonical_laps: bool,
    ) -> tuple[list, list[dict], int]:
        from app.services.normalization import LapRecord

        laps: list = []
        extras: list[dict] = []
        invalid = 0
        for row in rows:
            try:
                distance_raw = row.get(lf.distance) if lf.distance else None
                duration_raw = row.get(lf.duration) if lf.duration else None
                distance_m = meters_from_distance(distance_raw, distance_unit)
                duration_s = seconds_from_any(duration_raw)
                if distance_m <= 0 or duration_s <= 0:
                    raise NormalizationError("圈距离/时长必须为正")
                pace = None
                if lf.avg_pace and row.get(lf.avg_pace) not in (None, "", "--"):
                    pace = pace_to_seconds_per_km(row.get(lf.avg_pace))
                if pace is None:
                    pace = round(duration_s / (distance_m / 1000.0), 2)
                extra = {}
                if lf.cumulative_time:
                    extra["cumulative_s"] = _positive_metric(row.get(lf.cumulative_time))[0]
                if lf.avg_power:
                    extra["avg_power_w"] = _positive_metric(row.get(lf.avg_power))[0]
                if lf.avg_cadence:
                    value = _positive_metric(row.get(lf.avg_cadence))[0]
                    extra["avg_cadence_spm"] = int(round(value)) if value is not None else None
                if lf.ground_contact_time:
                    extra["ground_contact_time_ms"] = _positive_metric(row.get(lf.ground_contact_time))[0]
                if lf.avg_stride:
                    extra["avg_stride_m"] = _positive_metric(row.get(lf.avg_stride))[0]
                if lf.vertical_oscillation:
                    extra["vertical_oscillation_mm"] = _positive_metric(row.get(lf.vertical_oscillation))[0]
                laps.append(LapRecord(
                    lap_index=len(laps) + 1,
                    distance_m=distance_m,
                    duration_s=duration_s,
                    avg_pace_s_per_km=pace,
                    avg_hr=_optional_hr(row.get(lf.avg_hr)) if lf.avg_hr else None,
                    max_hr=_optional_hr(row.get(lf.max_hr)) if lf.max_hr else None,
                    elevation_gain_m=row.get("elevation_gain_m") if canonical_laps else None,
                ))
                extras.append({k: v for k, v in extra.items() if v is not None})
            except (NormalizationError, TypeError, ValueError, OverflowError):
                invalid += 1
        return laps, extras, invalid

    def fetch_health(self, since: date, until: date, *, latest: bool = False):
        from app.adapters.coros_fitness import parse_fitness_response
        from app.adapters.coros_hrv import parse_hrv_response
        from app.adapters.coros_sleep import parse_sleep_response
        from app.services.vendor_health import HealthFetch

        token = self._token()
        fetched = HealthFetch()
        for tool, call, parse in (
            ("querySleepOverview", lambda: client.call_sleep_overview(token, since, until),
             lambda body: parse_sleep_response(body, since, until)),
            ("querySleepHrv", lambda: client.call_sleep_hrv(token, since, until),
             lambda body: parse_hrv_response(body, since, until)),
        ):
            try:
                body, meta = call()
                if meta.status != 200:
                    raise AdapterError(f"COROS {tool} request failed", code=f"HTTP_{meta.status}")
                fetched.observations.extend(parse(body))
            except AdapterError as exc:
                fetched.issues[tool] = exc.code
        try:
            body, meta = client.call_fitness_assessment(token)
            if meta.status != 200:
                raise AdapterError("COROS fitness request failed", code=f"HTTP_{meta.status}")
            snapshot = parse_fitness_response(body)
            fetched.snapshots["queryFitnessAssessmentOverview"] = snapshot.as_dict()
            # 快照无日期：值可用，日期归属未验证，因此不写 vendor_metrics。
            fetched.issues["queryFitnessAssessmentOverview"] = "HEALTH_SNAPSHOT_DATE_UNVERIFIED"
        except AdapterError as exc:
            fetched.issues["queryFitnessAssessmentOverview"] = exc.code
        return fetched

    def enrich_activities(self, records: list[NormalizedRecord]) -> dict[str, int]:
        """Fill optional substructures after SyncService filters and deduplicates records."""
        tools = {tool: spec for tool in contract.ACTIVITY_TOOL_SCHEMA_HASHES
                 if (spec := contract.verified_activity_tool(tool, production=self._production)) is not None}
        if not records or not tools:
            return {}
        if len(records) > contract.MAX_ENRICHMENT_ACTIVITIES:
            return {"COROS_ENRICHMENT_WINDOW_TOO_LARGE": len(records)}

        refs = []
        for record in records:
            label, separator, sport = record.source_record_id.rpartition(":")
            if record.source_type != self.source_type or not separator or not sport.isascii() or not sport.isdigit():
                return {"COROS_TOOL_ARGUMENTS_INVALID": 1}
            refs.append((label, int(sport)))

        try:
            token = self._token()
        except AdapterError as exc:
            return {exc.code: 1}
        failures: Counter[str] = Counter()
        expected_lap_tools = {tool for tool, spec in tools.items() if spec.lap_mappings(tool)}
        lap_replies: list[dict[str, tuple[dict, dict, object]]] = [{} for _ in records]
        for tool, spec in tools.items():
            try:
                replies = (client.call_activity_tool(token, tool, refs, production=True)
                           if self._production else client.call_activity_tool(token, tool, refs))
                for record, ref, staged, (body, meta) in zip(records, refs, lap_replies, replies, strict=True):
                    if meta.status != 200:
                        if meta.status == 401:
                            raise AdapterError("COROS OAuth expired", code="AUTH_EXPIRED")
                        failures[f"COROS_ENRICHMENT_HTTP_{meta.status}"] += 1
                        continue
                    try:
                        if spec.format == "detail_text":
                            self._apply_production_detail(record, body)
                            continue
                        if spec.format == "lap_json":
                            self._apply_production_laps(record, body, *ref)
                            continue
                        raw, failure, _, _ = gate.parse_payload(body)
                        if failure is not None:
                            raise AdapterError("Invalid COROS activity payload", code=f"GATE_{failure.reason}")
                        if tool == contract.DETAIL_TOOL:
                            self._apply_detail(record, spec, body, raw)
                        if mappings := spec.lap_mappings(tool):
                            groups, raw_groups = self._read_enrichment_rows(body, mappings)
                            staged[tool] = (groups, raw_groups, raw)
                    except AdapterError as exc:
                        failures[exc.code] += 1
                    except (NormalizationError, _Rejected):
                        failures["COROS_ENRICHMENT_INVALID"] += 1
            except AdapterError as exc:
                failures[exc.code] += 1
                if exc.code in {"AUTH_EXPIRED", "OWNER_APPROVAL_REQUIRED"}:
                    break
        for record, staged in zip(records, lap_replies, strict=True):
            if staged and staged.keys() == expected_lap_tools:
                try:
                    self._apply_lap_groups(record, staged)
                except (NormalizationError, _Rejected):
                    failures["COROS_ENRICHMENT_INVALID"] += 1
        return dict(failures)

    @staticmethod
    def _read_enrichment_rows(
        body: dict, mappings: Mapping[str, contract.ActivityRows],
    ) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
        groups = {}
        raw_groups = {}
        for group, mapping in mappings.items():
            parsed = gate.parse_with_shape(body, mapping.shape)
            if not parsed.ok:
                raise AdapterError("COROS 活动补充数据格式未通过校验", code=f"GATE_{parsed.reason}")
            raw_groups[group] = parsed.records
            groups[group] = [
                {field: item.get(key) for field, key in mapping.fields.items()}
                for item in parsed.records
            ]
        return groups, raw_groups

    def _apply_lap_groups(self, record: NormalizedRecord, replies: dict) -> None:
        groups = {}
        raw_groups = {}
        for mapped, raw, _ in replies.values():
            if groups.keys() & mapped.keys():
                raise NormalizationError("圈分组名称重复", field_name="laps")
            groups.update(mapped)
            raw_groups.update(raw)

        payload = dict(record.source_payload or {})
        summary = payload.get("summary")
        if not isinstance(summary, Mapping):
            raise NormalizationError("圈分组缺少关联摘要", field_name="laps")
        enriched = self.normalize_activity(summary, lap_groups=groups, canonical_laps=True,
                                           source_payload=payload)
        record.laps = enriched.laps
        record.lap_groups = enriched.lap_groups
        record.lap_group_extras = enriched.lap_group_extras
        record.lap_group_primary = enriched.lap_group_primary
        record.warnings = enriched.warnings
        payload["lapGroups"] = raw_groups
        if contract.LAP_TOOL in replies:
            payload["lapResponse"] = replies[contract.LAP_TOOL][2]
        record.source_payload = payload

    def _apply_detail(
        self, record: NormalizedRecord, spec: contract.ActivityToolSpec, body: dict, raw: object,
    ) -> None:
        if spec.rows:
            groups, _ = self._read_enrichment_rows(body, spec.rows)
            for row in groups.get("hr", []):
                value, issue = parse_hr_bpm(row.get("value"), "heart_rate")
                if issue or value is None:
                    raise NormalizationError("Invalid COROS heart rate stream", field_name="hr")
                row["value"] = value
            record.streams, _ = get_normalization_service().build_streams(groups)
        record.source_payload = {**(record.source_payload or {}), "detail": raw}

    def _apply_production_detail(self, record: NormalizedRecord, body: dict) -> None:
        parsed = parse_detail_response(body)
        if not parsed.ok:
            raise AdapterError("Invalid COROS detail text", code=f"GATE_{parsed.error}")
        detail = parsed.detail
        matches = {
            "sport_name": record.title, "distance_m": record.distance_m,
            "workout_time_s": record.duration_s, "avg_pace_s_per_km": record.avg_pace_s_per_km,
            "avg_hr_bpm": record.avg_hr, "calories_kcal": record.calories,
        }
        if any(expected is not None and detail[key] != expected for key, expected in matches.items()):
            raise AdapterError("COROS detail does not match summary", code="COROS_DETAIL_MISMATCH")
        avg_hr, hr_issue = parse_hr_bpm(detail["avg_hr_bpm"], "avg_hr")
        if detail["avg_pace_s_per_km"] <= 0:
            raise AdapterError("Invalid COROS detail pace", code="COROS_DETAIL_PACE_INVALID")
        if detail["avg_hr_bpm"] and hr_issue:
            raise AdapterError("Invalid COROS detail heart rate", code="COROS_DETAIL_HR_INVALID")

        record.avg_hr = avg_hr if detail["avg_hr_bpm"] else record.avg_hr
        record.avg_pace_s_per_km = detail["avg_pace_s_per_km"]
        record.best_pace_s_per_km = detail["best_kilometer_s_per_km"] or None
        record.calories = detail["calories_kcal"]
        record.elevation_gain_m = detail["elevation_gain_m"]
        record.elevation_loss_m = detail["elevation_loss_m"]
        record.avg_cadence_spm = detail["avg_cadence_spm"] or None
        record.avg_stride_m = detail["avg_stride_m"] or None
        record.avg_power_w = detail["avg_power_w"] or None
        record.training_load = detail["training_load"]
        record.raw_extras["coros_detail_metrics"] = {
            key: detail[key] for key in (
                "moving_avg_pace_s_per_km", "aerobic_te", "anaerobic_te",
                "training_focus", "performance",
            ) if detail[key] is not None and (key != "moving_avg_pace_s_per_km" or detail[key] > 0)
        }
        record.source_payload["detail"] = body

    def _apply_production_laps(
        self, record: NormalizedRecord, body: dict, label_id: str, sport_type: int,
    ) -> None:
        raw, failure, _, _ = gate.parse_payload(body)
        if failure is not None or body["result"].get("isError", False) is not False:
            reason = failure.reason if failure is not None else gate.TOOL_ERROR
            raise AdapterError("Invalid COROS lap envelope", code=f"GATE_{reason}")
        parsed = parse_laps_response(body, expected_label_id=label_id, expected_sport_type=sport_type)
        if not parsed.ok:
            raise AdapterError("Invalid COROS lap groups", code=f"GATE_{parsed.error}")
        groups = {}
        expanded = {}
        for group in parsed.data["groups"]:
            name = group["group_key"]
            if name in groups or (name == "full" and len(group["laps"]) != 1):
                raise NormalizationError("Ambiguous COROS lap group", field_name="laps")
            rows = group["laps"]
            groups[name] = [{**row, "avg_hr": row["avg_hr_bpm"], "max_hr": row["max_hr_bpm"]}
                            for row in rows]
            expanded[name] = [
                {key: row[key] for key in ("duration_s", "elevation_loss_m", "max_cadence_spm", "fast_lap")
                 if row[key] is not None and (key != "max_cadence_spm" or row[key] > 0)}
                for row in rows
            ]

        payload = record.source_payload
        enriched = self.normalize_activity(payload["summary"], lap_groups=groups,
                                           canonical_laps=True, source_payload=payload)
        if "full" in enriched.lap_groups:
            enriched.lap_group_primary = "full"
            enriched.laps = enriched.lap_groups["full"]
            if enriched.laps[0].max_hr is not None:
                record.max_hr = enriched.laps[0].max_hr

        record.laps = enriched.laps
        record.lap_groups = enriched.lap_groups
        record.lap_group_primary = enriched.lap_group_primary
        record.lap_group_extras = {
            name: [{**extra, **extended} for extra, extended in zip(extras, expanded[name], strict=True)]
            for name, extras in enriched.lap_group_extras.items()
        }
        record.warnings.extend(warning for warning in enriched.warnings if warning not in record.warnings)
        payload["lapGroups"] = raw["lapGroups"]
        payload["lapResponse"] = body

    # ------------------------------------------------------------------ 内部
    def _contract_problem(self) -> str | None:
        if not self._field_map.verified or self._field_map.missing_fields():
            return FIELD_MAP_UNVERIFIED
        if not self._policy.verified or self._policy.unverified_units():
            return UNITS_UNVERIFIED
        return None

    def _normalize_one(self, record: Mapping[str, object]) -> NormalizedRecord:
        fm, policy = self._field_map, self._policy
        if not isinstance(record, Mapping):
            raise _Rejected(FIELD_TYPE_INVALID)

        def value(name: str) -> object:
            key = getattr(fm, name)
            if key is None or key not in record:
                raise _Rejected(FIELD_MISSING, field=name)
            return record[key]

        sport_raw = value("sport_type")
        if isinstance(sport_raw, bool) or not isinstance(sport_raw, int):
            raise _Rejected(SPORT_CODE_INVALID, field="sport_type")
        category, status = sport_category(sport_raw)
        if status == "UNKNOWN_CODE":
            raise _Rejected(SPORT_CODE_UNKNOWN, field="sport_type")
        if category is None:
            raise _Rejected(SPORT_CODE_INVALID, field="sport_type")

        label_raw = value("label_id")
        if type(label_raw) not in (str, int) or str(label_raw).strip() == "":
            raise _Rejected(FIELD_TYPE_INVALID, field="label_id")

        started_at = self._to_datetime(value("started_at"))
        duration_s = self._to_seconds(value("duration"))
        distance_m = self._to_meters(value("distance"))

        warnings: list[str] = []
        avg_hr = None
        hr_key = fm.avg_hr
        if policy.avg_hr_trusted and hr_key and record.get(hr_key) is not None:
            hr = record.get(hr_key)
            if isinstance(hr, bool) or not isinstance(hr, (int, float)):
                raise _Rejected(FIELD_TYPE_INVALID, field="avg_hr")
            if hr == 0:
                warnings.append("avg_hr=0 视为未知，不当作有效测量")
            else:
                hr_value, hr_issue = parse_hr_bpm(hr, "avg_hr")
                if hr_issue or hr_value is None:
                    raise _Rejected(VALUE_OUT_OF_RANGE, field="avg_hr")
                avg_hr = hr_value

        title = None
        if fm.sport_name and isinstance(record.get(fm.sport_name), str):
            title = record[fm.sport_name].strip() or None

        max_hr = None
        if fm.max_hr and record.get(fm.max_hr) is not None:
            max_hr = _optional_hr(record.get(fm.max_hr))
            if max_hr is None:
                warnings.append("max_hr 缺失、为零或超出范围，按未知保留")

        avg_pace = None
        if fm.avg_pace and record.get(fm.avg_pace) not in (None, ""):
            try:
                avg_pace = pace_to_seconds_per_km(record.get(fm.avg_pace))
            except NormalizationError:
                warnings.append("avg_pace 无法解析，改由距离与时长派生")
        if avg_pace is not None and avg_pace <= 0:
            avg_pace = None
            warnings.append("avg_pace 为零或负，按未知保留")

        cadence, cadence_zero = _positive_metric(record.get(fm.avg_cadence) if fm.avg_cadence else None)
        power, power_zero = _positive_metric(record.get(fm.avg_power) if fm.avg_power else None)
        stride, stride_zero = _positive_metric(record.get(fm.avg_stride) if fm.avg_stride else None)
        load, load_zero = _positive_metric(record.get(fm.training_load) if fm.training_load else None)
        for name, is_zero in (("avg_cadence", cadence_zero), ("avg_power", power_zero),
                              ("avg_stride", stride_zero), ("training_load", load_zero)):
            if is_zero:
                warnings.append(f"{name}=0 视为未知，不当作有效测量")

        extras = {"coros_sport_type": sport_raw}
        if title:
            extras["coros_sport_type_name"] = title
        metrics = {
            key: value for key, value in (
                ("avg_cadence_spm", int(round(cadence)) if cadence is not None else None),
                ("avg_power_w", round(power, 2) if power is not None else None),
                ("avg_stride_m", round(stride, 3) if stride is not None else None),
                ("training_load", round(load, 2) if load is not None else None),
            ) if value is not None
        }
        if metrics:
            extras["coros_metrics"] = metrics

        consumed = {key for key in (
            fm.sport_type, fm.label_id, fm.started_at, fm.duration,
            fm.distance, fm.avg_hr, fm.max_hr, fm.avg_pace, fm.sport_name, fm.calories,
            fm.avg_cadence, fm.avg_power, fm.avg_stride, fm.training_load,
        ) if key}
        summary = dict(record)
        records_response = summary.pop("_records_response", None) if self._production else None
        unmapped = sorted(k for k in summary if k not in consumed)
        payload = {"summary": summary}
        if records_response is not None:
            payload["recordsResponse"] = records_response
        if self._production:
            extras["coros_source_timezone_verified"] = False
        return NormalizedRecord(
            source_type=self.source_type,
            source_record_id=f"{label_raw}:{sport_raw}",
            activity_type=category,
            started_at=started_at,
            tz_offset_min=policy.tz_offset_min,
            duration_s=duration_s,
            distance_m=distance_m,
            title=title,
            avg_hr=avg_hr,
            max_hr=max_hr,
            avg_pace_s_per_km=avg_pace,
            avg_cadence_spm=int(round(cadence)) if cadence is not None else None,
            avg_power_w=round(power, 2) if power is not None else None,
            avg_stride_m=round(stride, 3) if stride is not None else None,
            training_load=round(load, 2) if load is not None else None,
            warnings=warnings + ([f"未映射字段：{len(unmapped)} 个（原始载荷保留在 activity_sources）"] if unmapped else []),
            unmapped_fields=unmapped,
            raw_extras=extras,
            calories=record.get(fm.calories) if fm.calories else None,
            source_summary_metrics=(
                {"avg_hr": avg_hr, "max_hr": max_hr, "avg_pace_s_per_km": avg_pace}
                if records_response is not None else None
            ),
            source_payload=payload,
        )

    def _to_datetime(self, raw: object) -> datetime:
        if self._policy.timestamp_unit == "UNVERIFIED":
            raise _Rejected(TIMESTAMP_UNIT_UNVERIFIED, field="started_at")
        if isinstance(raw, str):
            try:
                return parse_datetime(raw, self._policy.tz_offset_min)
            except NormalizationError as exc:
                raise _Rejected(FIELD_TYPE_INVALID, field="started_at") from exc
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise _Rejected(FIELD_TYPE_INVALID, field="started_at")
        seconds = float(raw) / 1000.0 if self._policy.timestamp_unit == "ms" else float(raw)
        try:
            return datetime.fromtimestamp(seconds, UTC).replace(tzinfo=None)
        except (OverflowError, OSError, ValueError) as exc:
            raise _Rejected(VALUE_OUT_OF_RANGE, field="started_at") from exc

    def _to_seconds(self, raw: object) -> int:
        unit = self._policy.duration_unit
        if unit == "UNVERIFIED":
            raise _Rejected(UNITS_UNVERIFIED, field="duration")
        try:
            if isinstance(raw, str):
                base = seconds_from_any(raw)
            elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
                base = int(round(float(raw)))
            else:
                raise _Rejected(FIELD_TYPE_INVALID, field="duration")
        except NormalizationError as exc:
            raise _Rejected(FIELD_TYPE_INVALID, field="duration") from exc
        if unit == "ms":
            base = int(round(base / 1000.0))
        elif unit == "min":
            base = base * 60
        if base <= 0 or base > 24 * 3600:
            raise _Rejected(VALUE_OUT_OF_RANGE, field="duration")
        return base

    def _to_meters(self, raw: object) -> float:
        unit = self._policy.distance_unit
        if unit == "UNVERIFIED":
            raise _Rejected(UNITS_UNVERIFIED, field="distance")
        try:
            meters = meters_from_distance(raw, unit)
        except NormalizationError as exc:
            raise _Rejected(FIELD_TYPE_INVALID, field="distance") from exc
        if not 300 <= meters <= 300_000:
            raise _Rejected(VALUE_OUT_OF_RANGE, field="distance")
        return meters


class _Rejected(Exception):
    """内部：单条记录被拒绝（不携带任何原始取值）。"""

    def __init__(self, reason: str, field: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.field = field


def get_coros_adapter(**kwargs) -> CorosMCPAdapter:
    return CorosMCPAdapter(**kwargs)


__all__ = [
    "CONTRACT_UNVERIFIED",
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "CorosMCPAdapter",
    "FetchOutcome",
    "NormalizeOutcome",
    "get_coros_adapter",
]
