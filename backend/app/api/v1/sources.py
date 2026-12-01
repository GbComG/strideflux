"""数据源端点：列表/新建/测试连接/能力检查/手动同步/任务与日志。

本轮变更（双 MCP 接入层集成）：
- `POST /sources`：可新建 `garmin_mcp` / `coros_mcp` / `manual` 数据源（只写非敏感 `config`，
  **不接受明文凭证**——授权模块未接线，收到 `credentials` 直接 422 而不是假装加密成功）；
- `POST /sources/{id}/test`：连接握手（Garmin HTTP / COROS 官方 MCP）；
- `GET /sources/{id}/capabilities`：在线工具清单（未在线核验时如实返回空并说明原因）；
- `POST /sources/{id}/sync`：走唯一入口 `SyncService`，返回任务投影（同步执行、非后台队列）。

`PATCH` / `DELETE` 仍为 501（改配置与删源涉及凭证生命周期，留待授权模块）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Body, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.adapters import coros_mcp_client
from app.adapters.base import AdapterError, ConnectionResult
from app.api.v1.deps import CurrentUser, DbSession
from app.core.data_root import resolve_data_root
from app.core.db import SessionLocal
from app.core.errors import AppError, ConflictError, NotImplementedFeatureError, NotFoundError, ValidationAppError
from app.core.logging import get_logger
from app.models.source import SOURCE_TYPES, DataSource
from app.repository import sync as sync_repo
from app.services.analysis import resolve_user_timezone
from app.services import sync_diagnostics
from app.services.coros_oauth import CALLBACK_PATH, CorosOAuthError, CorosOAuthService, get_coros_oauth_service
from app.services.source_adapter import (
    SYNCABLE_SOURCE_TYPES,
    apply_adapter_timezone,
    build_adapter,
    source_config,
)
from app.services.garmin_sidecar import MANAGED
from app.services.mcp_owner_approval import OwnerFlow, OwnerFlows, active_flow
from app.services import capability_bundle
from app.services.sync import SyncRequest, get_sync_service

router = APIRouter(tags=["sources"])
logger = get_logger("runnerdata.sources")

_MSG = "改配置/删除数据源涉及凭证生命周期，授权模块未接线；本轮只开放新建、测试连接、能力检查与手动同步"
#: 允许在 `config` 里出现的键（非敏感）；未知键一律拒绝，避免把任意 JSON 写进配置。
_CONFIG_KEYS = {"endpoint", "timeout_s", "page_size", "max_pages", "tz_offset_min", "transport"}


class SourceCreateIn(BaseModel):
    source_type: str
    name: str = Field(min_length=1, max_length=64)
    implementation: str | None = None
    config: dict | None = None
    credentials: dict | None = None


class SyncTriggerIn(BaseModel):
    since: datetime | None = None
    until: datetime | None = None
    full: bool = False
    scope: Literal["activities", "health"] = "activities"
    approval_flow_id: UUID | None = None


class SyncApprovalDecision(BaseModel):
    challenge_id: UUID
    decision: Literal["approve", "reject"]
    provider: Literal["garmin", "coros"]
    tool: str = Field(min_length=1, max_length=128)
    schema_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    arguments_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


def _desktop_owner_flows(request: Request) -> OwnerFlows:
    flows = getattr(request.app.state, "mcp_owner_flows", None)
    if flows is None:
        raise AppError("请从桌面应用打开读取确认", code="OWNER_APPROVAL_REQUIRED", status_code=403)
    return flows


@router.get("/sources/{source_id}/sync-approvals/{flow_id}", summary="查看当前工具读取确认")
async def sync_approval(source_id: int, flow_id: UUID, request: Request, user: CurrentUser, response: Response) -> dict:
    flow = _desktop_owner_flows(request).get(flow_id.hex, user.user_id, source_id)
    response.headers["Cache-Control"] = "no-store"
    return flow.snapshot()


@router.post("/sources/{source_id}/sync-approvals/{flow_id}", summary="确认或拒绝单次工具读取")
async def decide_sync_approval(source_id: int, flow_id: UUID, request: Request, user: CurrentUser,
                               payload: SyncApprovalDecision) -> dict:
    flow = _desktop_owner_flows(request).get(flow_id.hex, user.user_id, source_id)
    flow.decide(payload.challenge_id.hex, payload.decision,
                payload.model_dump(exclude={"challenge_id", "decision"}))
    if payload.decision == "approve":
        # 人工确认一次 → 记录该工具的 Schema 指纹，同工具同 Schema 此后静默。
        binding = payload.model_dump(exclude={"challenge_id", "decision"})
        with SessionLocal() as session:
            capability_bundle.observe(user.user_id, session, binding)
    return flow.snapshot()


@router.delete("/sources/{source_id}/sync-approvals/{flow_id}", status_code=204,
               summary="取消当前读取确认")
def cancel_sync_approval(source_id: int, flow_id: UUID, request: Request, user: CurrentUser):
    flow = _desktop_owner_flows(request).get(flow_id.hex, user.user_id, source_id)
    accepted = flow.cancel()
    if accepted is None:
        raise ConflictError("暂未受理取消，请重试", code="MCP_CANCEL_ADMISSION_BUSY", detail={"retryable": True})
    if not accepted:
        raise ConflictError("同步已进入收尾阶段", code="MCP_SYNC_ALREADY_FINISHING")


class CapabilityGrantIn(BaseModel):
    providers: list[Literal["garmin", "coros"]] | None = None


@router.get("/sources/capability-grants", summary="查看日常只读能力授权范围")
def list_capability_grants(user: CurrentUser, db: DbSession) -> dict:
    """列出每个只读工具的授权状态（已授权 / 待首次确认 / Schema 已变化）。

    注意：该路由必须注册在 `/sources/{source_id}` 之前，否则会被当成 source_id 解析。
    """
    return capability_bundle.describe(user.user_id, db)


@router.post("/sources/capability-grants", summary="授权日常数据与分析功能（只读能力包）")
def grant_capability_grants(user: CurrentUser, db: DbSession,
                            body: CapabilityGrantIn | None = Body(default=None)) -> dict:
    """一次授权覆盖当前登记的全部日常只读能力；之后同类读取不再逐项弹窗。"""
    try:
        return capability_bundle.grant(user.user_id, db, body.providers if body else None)
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc


@router.delete("/sources/capability-grants", summary="撤销日常只读授权（可只撤一个 Provider）")
def revoke_capability_grants(user: CurrentUser, db: DbSession,
                             provider: Literal["garmin", "coros"] | None = Query(default=None)) -> dict:
    return capability_bundle.revoke(user.user_id, db, provider)


# ---------------------------------------------------------------------------
# COROS 网络设置（产品化：不再要求用户改环境变量）
# ---------------------------------------------------------------------------

class CorosNetworkIn(BaseModel):
    mode: Literal["auto", "direct", "manual"]
    proxy: str | None = None
    username: str | None = None
    password: str | None = None


@router.get("/sources/coros/network", summary="查看 COROS 出站网络设置与生效代理")
def get_coros_network() -> dict:
    from app.services import coros_network

    return coros_network.describe(resolve_data_root())


@router.put("/sources/coros/network", summary="保存 COROS 网络设置（密码经 DPAPI 加密）")
def put_coros_network(payload: CorosNetworkIn) -> dict:
    from app.services import coros_network

    try:
        return coros_network.save_config(resolve_data_root(), payload.model_dump())
    except coros_network.NetworkConfigError as exc:
        raise ValidationAppError(str(exc)) from exc


def _stage(name: str, ok: bool, detail: str, **extra) -> dict:
    return {"stage": name, "ok": ok, "detail": detail, **extra}


@router.post("/sources/coros/network/test",
             summary="分阶段测试 COROS 网络（不把代理连通性当成同步成功）")
def test_coros_network() -> dict:
    """五阶段里本轮能确定做三段：读配置 / 本地连接 / TLS 握手。

    第 4、5 段（MCP 服务、业务请求）需要有效令牌，未授权就明确返回 skipped，
    **绝不**因为前几段通过就说"同步可用"。
    """
    import socket
    import ssl
    from urllib.parse import urlsplit

    from app.core.coros_region import DEFAULT_COROS_REGION
    from app.services import coros_network

    stages: list[dict] = []
    root = resolve_data_root()
    view = coros_network.describe(root)
    eff = view["effective"]
    stages.append(_stage("读取配置", True,
                         f"{eff['display']}（来源 {eff['source']}）", mode=eff["mode"]))

    target = urlsplit(DEFAULT_COROS_REGION.resource)
    host, port = target.hostname or "mcpcn.coros.com", target.port or 443
    hop_host, hop_port = (urlsplit(eff["url"]).hostname, urlsplit(eff["url"]).port) if eff["url"] else (host, port)
    try:
        with socket.create_connection((hop_host, hop_port), timeout=5):
            stages.append(_stage("本地连接", True,
                                 f"TCP 已连到 {hop_host}:{hop_port}"
                                 + ("（代理）" if eff["url"] else "（直连目标）")))
    except OSError as exc:
        stages.append(_stage("本地连接", False, f"{type(exc).__name__}: {exc}"))
        return {"stages": stages, "verdict": "connection_failed",
                "note": "本地连接未建立，尚未向 COROS 发出任何请求"}

    context = ssl.create_default_context()
    try:
        sock = socket.create_connection((hop_host, hop_port), timeout=8)
        if eff["url"]:
            crlf = chr(13) + chr(10)
            request_head = (f"CONNECT {host}:{port} HTTP/1.1" + crlf
                            + f"Host: {host}:{port}" + crlf + crlf)
            sock.sendall(request_head.encode())
            head = sock.recv(1024)
            if b" 200 " not in head.split(crlf.encode())[0]:
                sock.close()
                stages.append(_stage("TLS 握手", False,
                                     f"代理拒绝 CONNECT：{head.split(chr(13).encode())[0][:80]!r}"))
                return {"stages": stages, "verdict": "proxy_refused",
                        "note": "代理接受连接但拒绝转发到目标主机"}
        with context.wrap_socket(sock, server_hostname=host):
            stages.append(_stage("TLS 握手", True, f"已与 {host}:{port} 完成 TLS"))
    except (OSError, ssl.SSLError) as exc:
        stages.append(_stage("TLS 握手", False, f"{type(exc).__name__}: {exc}"))
        return {"stages": stages, "verdict": "tls_failed",
                "note": "TLS 未完成，仍未进入 COROS MCP 协议阶段"}

    stages.append(_stage("MCP 服务", False, "需要有效 COROS 令牌，未在测试中调用（避免伪报成功）"))
    return {
        "stages": stages,
        "verdict": "network_ok_auth_unknown",
        "note": "网络链路已通；是否真的能同步取决于 COROS 授权状态，请勿把本结果当作同步成功",
    }


class CorosOAuthSourceIn(BaseModel):
    source_id: int | None = None


def _oauth_service(request: Request) -> CorosOAuthService:
    service = getattr(request.app.state, "coros_oauth_service", None)
    if isinstance(service, CorosOAuthService):
        return service
    service = get_coros_oauth_service()
    request.app.state.coros_oauth_service = service
    return service


def _coros_source(user: CurrentUser, db, source_id: int | None, *, create: bool) -> DataSource | None:
    if source_id is not None:
        source = _get_source(user, db, source_id)
        if source.source_type != "coros_mcp":
            raise ValidationAppError("该数据源不是 COROS MCP 数据源", detail={"source_id": source_id})
        return source
    rows = [row for row in sync_repo.list_data_sources(user.user_id, db) if row.source_type == "coros_mcp"]
    if rows:
        return rows[0]
    if not create:
        return None
    try:
        source = sync_repo.create_data_source(
            user.user_id, db,
            source_type="coros_mcp",
            name="COROS",
            implementation="runnerdata_coros_oauth",
            config_json=None,
            is_enabled=0,
            status="configured",
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        rows = [row for row in sync_repo.list_data_sources(user.user_id, db) if row.source_type == "coros_mcp"]
        if rows:
            return rows[0]
        raise ConflictError("创建 COROS 数据源失败：同名记录已存在", detail={"reason": "coros_source_conflict"}) from exc
    return source


def _oauth_state_out(source: DataSource, service: CorosOAuthService) -> dict:
    state = service.status(source.user_id, source.id)
    # Project the retryable handshake state using the existing configured/disabled DB row.
    source_status = source.status
    if state.authorized and source_status == "configured" and not source.is_enabled:
        source_status = "connection_test_failed"
    return {
        **state.as_dict(),
        "source_name": source.name,
        "source_status": source_status,
    }


def _ds_out(source: DataSource) -> dict:
    return {
        "id": source.id,
        "source_type": source.source_type,
        "name": source.name,
        "implementation": source.implementation,
        "status": source.status,
        "is_enabled": bool(source.is_enabled),
        "schedule_enabled": bool(source.schedule_enabled),
        "last_connected_at": source.last_connected_at,
        "last_synced_at": source.last_synced_at,
        "last_sync_result": source.last_sync_result,
        "credential_hint": "****" if source.credentials_enc else None,
    }


def _job_out(job) -> dict:
    checkpoint = job.checkpoint or {}
    return {
        "id": job.id,
        "data_source_id": job.data_source_id,
        "trigger_type": job.trigger_type,
        "status": job.status,
        "fetched": job.fetched,
        "created": job.created_count,
        "updated": job.updated_count,
        "merged": job.merged_count,
        "skipped_duplicate": job.skipped_duplicate,
        "skipped_invalid": job.skipped_invalid,
        "failed_records": job.failed_records,
        "pages": job.pages,
        "duration_ms": job.duration_ms,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "error_code": job.error_code,
        "error_message": job.error_message,
        "training_metrics": checkpoint.get("training_metrics"),
        "health": checkpoint.get("health"),
        "scope": checkpoint.get("scope", "activities"),
        "approval_required": job.status == "running" and checkpoint.get("phase") == "approval_required",
        "mcp_dispatched_reads": checkpoint.get("mcp_dispatched_reads"),
        # 错误分类：让用户/Agent 能区分"连不上 / 鉴权失败 / 返回不合格 / 只拿到一部分"，
        # 而不是所有问题都显示成"数据源断连"（任务书 §11）。
        "diagnosis": sync_diagnostics.diagnose(job.error_code, status=job.status).as_dict(),
        "coverage": checkpoint.get("coverage"),
        "window": checkpoint.get("window"),
    }


def _get_source(user: CurrentUser, db, source_id: int) -> DataSource:
    source = sync_repo.get_data_source(user.user_id, db, source_id)
    if source is None:
        raise NotFoundError(f"数据源 {source_id} 不存在或不属于当前用户")
    return source


@router.get("/sources", summary="数据源列表")
def list_sources(user: CurrentUser, db: DbSession) -> dict:
    rows = sync_repo.list_data_sources(user.user_id, db)
    return {"items": [_ds_out(row) for row in rows], "total": len(rows)}


@router.post("/sources", status_code=status.HTTP_201_CREATED, summary="新建数据源配置")
def create_source(user: CurrentUser, db: DbSession, payload: SourceCreateIn, request: Request) -> dict:
    if payload.source_type not in SOURCE_TYPES:
        raise ValidationAppError(
            f"source_type 必须是 {SOURCE_TYPES} 之一", detail={"given": payload.source_type}
        )
    if payload.credentials:
        raise ValidationAppError(
            "本轮不接受明文凭证：授权模块未接线，请勿提交 credentials",
            detail={"hint": "Garmin 走本地 loopback MCP 无需凭证；COROS 需先完成 OAuth 接入"},
        )
    config = dict(payload.config or {})
    unknown = sorted(set(config) - _CONFIG_KEYS)
    if unknown:
        raise ValidationAppError("config 含未知键", detail={"unknown": unknown, "allowed": sorted(_CONFIG_KEYS)})
    if payload.source_type == "coros_mcp" and config:
        raise ValidationAppError("COROS 的连接参数尚未核验，config 暂不接受任何键")

    managed = payload.implementation == MANAGED
    if managed:
        if payload.source_type != "garmin_mcp" or config:
            raise ValidationAppError("本机 Garmin 数据源由桌面服务管理连接参数")
        manager = getattr(request.app.state, "garmin_sidecar", None)
        if manager is None or manager.owner != user.user_id or manager.status()["state"] != "ready":
            raise ConflictError("请先在数据源页启动本机 Garmin 服务")

    name = payload.name.strip()
    if not name:
        raise ValidationAppError("name 不能为空")
    try:
        source = sync_repo.create_data_source(
            user.user_id, db,
            source_type=payload.source_type,
            name=name,
            implementation=payload.implementation,
            config_json=config or None,
            is_enabled=int(managed),
            status="configured",
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError(
            f"同名数据源已存在：{payload.source_type}/{name}",
            detail={"source_type": payload.source_type, "name": name},
        ) from exc
    return _ds_out(source)


@router.post("/sources/coros/oauth/start", summary="启动 COROS OAuth 授权")
def coros_oauth_start(
    user: CurrentUser, db: DbSession, request: Request, response: Response,
    payload: CorosOAuthSourceIn | None = Body(default=None),
) -> dict:
    service = _oauth_service(request)
    with service.connection_update():
        source = _coros_source(user, db, payload.source_id if payload else None, create=True)
        callback_uri = f"{str(request.base_url).rstrip('/')}{CALLBACK_PATH}"
        result = service.start(user.user_id, source.id, callback_uri)
    response.headers["Cache-Control"] = "no-store"
    return {**result, "source_name": source.name}


@router.get("/sources/coros/oauth/status", summary="COROS OAuth 授权状态（不触发网络）")
def coros_oauth_status(
    user: CurrentUser, db: DbSession, request: Request,
    source_id: int | None = Query(default=None),
) -> dict:
    source = _coros_source(user, db, source_id, create=False)
    service = _oauth_service(request)
    if source is None:
        return {
            "source_id": None, "authorized": False, "state": "not_connected",
            "expires_at": None, "has_refresh_token": False, "scope": None,
            "client_id_configured": service.client_id_configured(), "source_name": None,
            "source_status": None,
        }
    return _oauth_state_out(source, service)


@router.post("/sources/coros/oauth/refresh", summary="强制刷新 COROS 令牌（不取业务数据）")
def coros_oauth_refresh(
    user: CurrentUser, db: DbSession, request: Request,
    payload: CorosOAuthSourceIn | None = Body(default=None),
) -> dict:
    service = _oauth_service(request)
    with service.connection_update():
        source = _coros_source(user, db, payload.source_id if payload else None, create=False)
        if source is None:
            raise NotFoundError("尚未配置 COROS 数据源")
        try:
            service.force_refresh(user.user_id, source.id)
        except CorosOAuthError as exc:
            if exc.code in {"AUTH_EXPIRED", "AUTH_REFRESH_UNAVAILABLE"}:
                source.status = "reauthorization_required"
                source.is_enabled = 0
                db.commit()
            raise
        return _oauth_state_out(source, service)


@router.post("/sources/coros/logout", summary="清除本机 COROS 授权")
def coros_logout(
    user: CurrentUser, db: DbSession, request: Request,
    payload: CorosOAuthSourceIn | None = Body(default=None),
) -> dict:
    service = _oauth_service(request)
    with service.connection_update():
        source = _coros_source(user, db, payload.source_id if payload else None, create=False)
        if source is None:
            raise NotFoundError("尚未配置 COROS 数据源")
        result = service.logout(user.user_id, source.id)
        source.status = "configured"
        source.is_enabled = 0
        db.commit()
        return {**result, "source_id": source.id}


def _mark_coros_connecting(source: DataSource, db) -> None:
    # Commit before replacing credentials or starting a handshake. A restart must
    # never inherit a success flag from the previous credential.
    if source.status != "connecting" or source.is_enabled:
        source.status = "connecting"
        source.is_enabled = 0
        db.commit()


def _verify_coros_connection(source: DataSource, db, service: CorosOAuthService) -> ConnectionResult:
    _mark_coros_connecting(source, db)
    try:
        token = service.get_access_token(source.user_id, source.id, resource=service.region.resource)
        coros_mcp_client.check_oauth_connection(token, service.region)
    except (AppError, AdapterError) as exc:
        code = "AUTH_REQUIRED" if exc.code == "COROS_SECURE_STORE_UNAVAILABLE" else exc.code
        revoked = code in {"AUTH_EXPIRED", "AUTH_REFRESH_UNAVAILABLE"}
        source.status = "reauthorization_required" if revoked else "configured"
        source.is_enabled = 0
        db.commit()
        return ConnectionResult(
            reachable=False, authenticated=False, message=f"{code}: COROS 连接测试未通过",
            details={"code": code},
        )
    source.status = "connected"
    source.is_enabled = 1
    source.last_connected_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()
    return ConnectionResult(reachable=True, authenticated=True, message="COROS 连接测试通过")


def resume_pending_coros_connections(service: CorosOAuthService) -> None:
    """Retry interrupted handshakes once per app start using persisted credentials."""
    with SessionLocal() as db:
        pending = db.execute(
            select(DataSource.user_id, DataSource.id)
            .where(DataSource.source_type == "coros_mcp", DataSource.status == "connecting")
            .order_by(DataSource.id)
        ).all()
    for user_id, source_id in pending:
        try:
            with service.connection_update(), SessionLocal() as db:
                source = sync_repo.get_data_source(user_id, db, source_id)
                if source is not None and source.source_type == "coros_mcp" and source.status == "connecting":
                    _verify_coros_connection(source, db, service)
        except Exception:
            # The committed pending state survives an unexpected failure.
            logger.warning("coros_connection_resume_failed", extra={"source_id": source_id})


def _coros_callback_redirect(result: str) -> RedirectResponse:
    return RedirectResponse(
        f"/data/sources?coros={result}", status_code=status.HTTP_303_SEE_OTHER,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.get(
    "/sources/coros/callback", summary="COROS 官方授权回调",
    status_code=status.HTTP_303_SEE_OTHER, response_class=RedirectResponse,
    openapi_extra={"parameters": [
        {"name": key, "in": "query", "required": False, "schema": {"type": "string"}}
        for key in ("state", "code", "error", "iss")
    ]},
)
def coros_callback(request: Request, db: DbSession) -> RedirectResponse:
    service = _oauth_service(request)
    # Parse callback once. Validation errors must never echo the incoming code.
    query = request.query_params
    if any(len(query.getlist(key)) > 1 for key in ("state", "code", "error", "iss")):
        return _coros_callback_redirect("error&reason=ambiguous_callback")
    def mark_pending(user_id: int, source_id: int) -> None:
        source = sync_repo.get_data_source(user_id, db, source_id)
        if source is None or source.source_type != "coros_mcp":
            raise CorosOAuthError("COROS 数据源不存在", code="COROS_SOURCE_MISSING", status_code=404)
        _mark_coros_connecting(source, db)

    with service.connection_update():
        try:
            completed = service.complete(
                query.get("state"), query.get("code"), query.get("error"),
                issuer=query.get("iss"), callback_uri=str(request.url.replace(query="")),
                before_save=mark_pending,
            )
        except AppError as exc:
            db.rollback()
            return _coros_callback_redirect("error&reason=" + exc.code.removeprefix("COROS_").lower())
        source = sync_repo.get_data_source(completed.user_id, db, completed.source_id)
        if source is None:
            db.rollback()
            return _coros_callback_redirect("error&reason=source_missing")
        result = _verify_coros_connection(source, db, service)
        return _coros_callback_redirect("connected" if result.authenticated else "connection_test_failed")


@router.patch("/sources/{source_id}", summary="修改数据源配置")
def patch_source(source_id: int) -> dict:
    raise NotImplementedFeatureError(_MSG, detail={"source_id": source_id})


@router.delete("/sources/{source_id}", summary="删除数据源配置（不删除历史训练）")
def delete_source(source_id: int) -> dict:
    raise NotImplementedFeatureError(_MSG, detail={"source_id": source_id})


@router.post("/sources/{source_id}/test", summary="测试连接（不取业务数据）")
def test_source(user: CurrentUser, db: DbSession, source_id: int, request: Request) -> dict:
    source = _get_source(user, db, source_id)
    cfg = source_config(source)
    if source.source_type not in SYNCABLE_SOURCE_TYPES:
        raise ValidationAppError(
            f"数据源类型 {source.source_type} 不支持连接测试（手动导入无连接）"
        )
    if source.source_type == "coros_mcp":
        service = _oauth_service(request)
        with service.connection_update():
            db.refresh(source)
            result = _verify_coros_connection(source, db, service)
    else:
        result = build_adapter(source).test_connection(cfg)
    auth_state = "valid" if result.authenticated else "missing"
    if not result.reachable and "AUTH" not in result.message and "授权" not in result.message:
        auth_state = "missing"
    ok = bool(result.reachable and result.authenticated)
    if source.source_type == "garmin_mcp":
        ok = ok and (result.details or {}).get("verified") is True
        if source.implementation != MANAGED:
            source.status = "connected" if ok else "configured"
            source.is_enabled = int(ok)
            if ok:
                source.last_connected_at = datetime.now(UTC).replace(tzinfo=None)
            db.commit()
    return {
        "ok": ok,
        "reachable": result.reachable,
        "authenticated": result.authenticated,
        "latency_ms": result.latency_ms,
        "message": result.message,
        "auth_state": auth_state,
        "details": result.details,
    }


@router.get("/sources/{source_id}/capabilities", summary="能力检查（工具清单/增量/分页）")
def capabilities(user: CurrentUser, db: DbSession, source_id: int) -> dict:
    source = _get_source(user, db, source_id)
    if source.source_type not in SYNCABLE_SOURCE_TYPES:
        raise ValidationAppError(
            f"数据源类型 {source.source_type} 没有 MCP 工具清单（手动导入走文件解析）"
        )
    caps = build_adapter(source).list_capabilities(source_config(source))
    return {
        "tools": [
            {"name": tool.name, "description": tool.description, "verified": tool.verified}
            for tool in caps.tools
        ],
        "supports_incremental": caps.supports_incremental,
        "supports_pagination": caps.supports_pagination,
        "page_size_max": caps.page_size_max,
        "supported_sport_types": caps.supported_sport_types,
        "notes": caps.notes,
    }


@router.post(
    "/sources/{source_id}/sync",
    status_code=status.HTTP_202_ACCEPTED,
    summary="触发同步（唯一入口 SyncService）",
)
def trigger_sync(
    user: CurrentUser, db: DbSession, source_id: int, request: Request,
    body: SyncTriggerIn | None = Body(default=None),
) -> dict:
    """同步执行（非后台队列）：返回结束时任务投影，`status` 说明真实结果。

    契约声明 202「任务已创建」；本实现请求内跑完并把最终状态放在同一响应里，
    避免"返回 202 但任务永远 pending"的假成功。耗时取决于数据量，前端应设置超时。
    """
    source = _get_source(user, db, source_id)
    if source.source_type not in SYNCABLE_SOURCE_TYPES:
        raise ValidationAppError(
            f"数据源类型 {source.source_type} 不走后台同步（手动导入请用 /data/import）"
        )
    trigger = body or SyncTriggerIn()
    if trigger.full and trigger.since is None:
        raise ValidationAppError(
            "full 同步必须显式给出 since（避免无界拉取全历史）",
            detail={"hint": "since=YYYY-MM-DDTHH:MM:SS+08:00"},
        )
    adapter = build_adapter(source)
    # R4-C1（P1-01）：把用户业务时区注入适配器。没有可用时区时绝不猜测：
    # 数据源自己有显式 tz_offset_min 才允许继续（由适配器按该偏移解释本地时间），
    # 否则在发起任何请求前就明确失败。
    try:
        timezone_name = resolve_user_timezone(user.user_id, db)
    except ValidationAppError:
        if getattr(adapter, "tz_offset_min", None) is None:
            raise
        timezone_name = None
    apply_adapter_timezone(adapter, timezone_name)
    sync_request = SyncRequest(data_source_id=source.id, trigger_type="manual", since=trigger.since,
                               until=trigger.until, full=trigger.full, scope=trigger.scope)
    if trigger.approval_flow_id is None:
        outcome = get_sync_service().run_sync(user.user_id, db, sync_request, adapter=adapter)
    else:
        flows = _desktop_owner_flows(request)
        flow_id = trigger.approval_flow_id.hex
        flow = OwnerFlow(user.user_id, source.id, source.source_type.removesuffix("_mcp"), trigger.scope)
        # 只读能力包：已被一键授权覆盖的日常读取不再逐项弹窗（未覆盖的仍走人工确认）。
        flow.auto_decide = lambda binding: capability_bundle.allows(user.user_id, db, binding)
        flows.start(flow_id, flow)
        token = active_flow.set(flow)
        try:
            outcome = get_sync_service().run_sync(user.user_id, db, sync_request, adapter=adapter)
            flow.finish(outcome.status)
        finally:
            active_flow.reset(token)
            flows.release(flow_id)
    job = sync_repo.get_sync_job(user.user_id, db, outcome.job_id)
    payload = _job_out(job) if job is not None else {
        "id": outcome.job_id, "data_source_id": source.id, "trigger_type": "manual",
        "status": outcome.status, "fetched": outcome.fetched, "created": outcome.created,
        "updated": outcome.updated, "merged": outcome.merged,
        "skipped_duplicate": outcome.skipped_duplicate,
        "skipped_invalid": outcome.skipped_invalid, "failed_records": outcome.failed_records,
        "error_code": outcome.error_code, "error_message": outcome.error_message,
        "training_metrics": outcome.training_metrics,
    }
    payload["events"] = outcome.events
    return payload


@router.get("/sources/{source_id}/sync-jobs", summary="同步任务列表")
def list_jobs(user: CurrentUser, db: DbSession, source_id: int, limit: int = Query(default=20, ge=1, le=100)) -> dict:
    _get_source(user, db, source_id)
    jobs = sync_repo.list_sync_jobs(user.user_id, db, data_source_id=source_id, limit=limit)
    return {"items": [_job_out(job) for job in jobs], "total": len(jobs)}


@router.get("/sources/{source_id}/logs", summary="同步日志")
def list_logs(user: CurrentUser, db: DbSession, source_id: int, job_id: int | None = Query(default=None)) -> dict:
    _get_source(user, db, source_id)
    if job_id is None:
        jobs = sync_repo.list_sync_jobs(user.user_id, db, data_source_id=source_id, limit=1)
        if not jobs:
            return {"items": [], "total": 0}
        job_id = jobs[0].id
    events = sync_repo.list_sync_events(user.user_id, db, job_id)
    if events is None:
        raise NotFoundError(f"同步任务 {job_id} 不存在或不属于当前用户")
    return {
        "items": [
            {
                "id": ev.id,
                "sync_job_id": ev.sync_job_id,
                "level": ev.level,
                "event_type": ev.event_type,
                "code": ev.code,
                "message": ev.message,
                "approval": ev.payload if ev.event_type == "mcp_approval" else None,
                "created_at": ev.created_at,
            }
            for ev in events
        ],
        "total": len(events),
    }
