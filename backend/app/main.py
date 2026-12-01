"""FastAPI 应用装配：中间件、异常处理、路由。"""

from __future__ import annotations

import asyncio
import time
from contextlib import suppress
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.concurrency import run_in_threadpool

from app.api.v1.router import api_router
from app.api.v1.sources import resume_pending_coros_connections
from app.core.bootstrap import ensure_default_user, ensure_metric_definitions
from app.core.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.core.logging import configure_logging, get_logger
from app.core.sqlite_guard import SqliteGuardError, ensure_sqlite_ready
from app.services.agent_budget import maintain_agent_budgets
from app.services.coros_oauth import get_coros_oauth_service

logger = get_logger("runnerdata.app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """SQLite 启动门禁：失败则终止启动；MySQL 完全旁路。"""
    try:
        bypass = bool(getattr(app.state, "allow_db_gate_bypass", False))
        report = getattr(app.state, "desktop_startup", None)
        if report:
            report("desktop_database_started")
            guard_status = ensure_sqlite_ready(get_settings(), bypass=bypass, report=report)
            report("desktop_database_verified")
        else:
            guard_status = ensure_sqlite_ready(get_settings(), bypass=bypass)
    except SqliteGuardError as exc:
        app.state.sqlite_guard_status = "FAILED"
        app.state.sqlite_guard_error = exc.code
        logger.exception(
            "sqlite_startup_guard_failed",
            extra={"code": exc.code, "state": exc.state, "path": str(exc.path) if exc.path else None},
        )
        raise
    app.state.sqlite_guard_status = guard_status
    app.state.sqlite_guard_error = None
    logger.info("sqlite_startup_guard_ok", extra={"status": guard_status})

    # 首次启动补建默认用户（幂等）：否则空库第一次导入会因 users 外键直接 500。
    try:
        ensure_default_user()
    except Exception:  # noqa: BLE001 - 初始化失败不应阻断只读页面与诊断
        logger.exception("bootstrap_default_user_failed")
        app.state.bootstrap_user_status = "FAILED"
    else:
        app.state.bootstrap_user_status = "OK"

    # 注册正式指标定义（T09-R1，幂等）：只写 metric_definitions，不写 computed_metrics。
    try:
        ensure_metric_definitions()
    except Exception:  # noqa: BLE001 - 定义冲突只报告，不阻断启动
        logger.exception("bootstrap_metric_definitions_failed")
        app.state.bootstrap_metrics_status = "FAILED"
    else:
        app.state.bootstrap_metrics_status = "OK"

    async def maintain() -> None:
        while True:
            await asyncio.sleep(3600)
            try:
                await run_in_threadpool(maintain_agent_budgets)
            except Exception:
                logger.warning("agent_budget_maintenance_unavailable")

    try:
        await run_in_threadpool(maintain_agent_budgets)
    except Exception:
        # Budget admission still fails closed when its tables or counters cannot be updated.
        logger.warning("agent_budget_maintenance_unavailable")
    async def resume_coros() -> None:
        try:
            await run_in_threadpool(resume_pending_coros_connections, app.state.coros_oauth_service)
        except Exception:
            logger.warning("coros_startup_recovery_unavailable")

    maintenance = asyncio.create_task(maintain())
    coros_recovery = asyncio.create_task(resume_coros())
    try:
        yield
    finally:
        for task in (maintenance, coros_recovery):
            task.cancel()
        for task in (maintenance, coros_recovery):
            with suppress(asyncio.CancelledError):
                await task



def _error_response(status_code: int, code: str, message: str, request_id: str, detail=None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"code": code, "message": message, "detail": detail, "request_id": request_id},
    )


def create_app(*, allow_db_gate_bypass: bool = False, expose_api_root: bool = True,
               expose_docs: bool = True) -> FastAPI:
    configure_logging()
    settings = get_settings()

    # 桌面边界中间件只拦 `/api/*`，FastAPI 的默认文档路由挂在根路径上不受令牌保护：
    # `/openapi.json` 会被任意本地进程读到（2026-12-01 发布审计 H2）。
    # 桌面模式必须显式关闭，只保留服务端渲染的界面。
    docs_kwargs = {} if expose_docs else {
        "docs_url": None, "redoc_url": None, "openapi_url": None,
    }

    app = FastAPI(
        title=f"{settings.APP_NAME} API",
        version=settings.APP_VERSION,
        description="RunnerData 统一数据服务（契约：docs/contracts/openapi.yaml）",
        lifespan=lifespan,
        **docs_kwargs,
    )
    # 仅显式 opt-in 才允许在启动时跳过 SQLite 门禁；默认关闭。
    app.state.allow_db_gate_bypass = allow_db_gate_bypass
    # COROS OAuth 服务持有短期 state，必须与回调共享同一进程内实例。
    app.state.coros_oauth_service = get_coros_oauth_service()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next: Callable[[Request], Awaitable]):
        request_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:  # noqa: BLE001 - 兜底后再抛给异常处理器/上层
            logger.exception("unhandled_error", extra={"request_id": request_id, "path": request.url.path})
            raise
        duration_ms = int((time.perf_counter() - started) * 1000)
        response.headers["X-Request-Id"] = request_id
        logger.info(
            "http_request",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": duration_ms,
            },
        )
        return response

    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        return _error_response(
            exc.status_code, exc.code, exc.message, getattr(request.state, "request_id", "-"), exc.detail
        )

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _error_response(
            422,
            ErrorCode.VALIDATION_ERROR,
            "参数校验失败",
            getattr(request.state, "request_id", "-"),
            [
                {"loc": list(err.get("loc", [])), "msg": err.get("msg"), "type": err.get("type")}
                for err in exc.errors()
            ],
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail
        code = ErrorCode.NOT_FOUND if exc.status_code == 404 else ErrorCode.INTERNAL_ERROR
        message = "资源不存在"
        if isinstance(detail, dict):
            code = detail.get("code", code)
            message = detail.get("message", message)
        elif isinstance(detail, str):
            message = detail
        return _error_response(
            exc.status_code, code, message, getattr(request.state, "request_id", "-"), None
        )

    @app.exception_handler(Exception)
    async def unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled_exception", extra={"request_id": getattr(request.state, "request_id", "-")})
        return _error_response(
            500,
            ErrorCode.INTERNAL_ERROR,
            "服务内部错误",
            getattr(request.state, "request_id", "-"),
            None,
        )

    app.include_router(api_router, prefix=settings.API_V1_PREFIX)

    if expose_api_root:
        @app.get("/", include_in_schema=False)
        def root() -> dict:
            return {
                "name": settings.APP_NAME,
                "version": settings.APP_VERSION,
                "docs": "/docs",
                "health": f"{settings.API_V1_PREFIX}/system/health",
            }

    return app


app = create_app()
