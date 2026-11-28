"""系统端点：健康检查、版本。"""

from __future__ import annotations

import platform

from fastapi import APIRouter
from sqlalchemy import text

from app.api.v1.deps import DbSession
from app.core.config import get_settings
from app.core.logging import get_logger
from app.schemas.system import HealthResponse, VersionResponse

router = APIRouter(tags=["system"])
logger = get_logger("runnerdata.system")


@router.get("/system/health", response_model=HealthResponse, summary="健康检查")
def health(db: DbSession) -> HealthResponse:
    settings = get_settings()
    db_state: str = "down"
    migration = "unknown"
    try:
        db.execute(text("SELECT 1"))
        revision = db.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar()
        migration = str(revision) if revision else "none"
        db_state = "ok"
    except Exception as exc:  # noqa: BLE001 - 健康检查必须降级而不是 500
        logger.warning("health_db_check_failed", extra={"extra_fields": {"error": str(exc)}})

    return HealthResponse(
        status="ok" if db_state == "ok" else "degraded",
        db=db_state,  # type: ignore[arg-type]
        version=settings.APP_VERSION,
        migration=migration,
    )


@router.get("/system/version", response_model=VersionResponse, summary="版本信息")
def version() -> VersionResponse:
    settings = get_settings()
    return VersionResponse(
        name=settings.APP_NAME,
        version=settings.APP_VERSION,
        api_version="v1",
        env=settings.APP_ENV,
        python=platform.python_version(),
        contract="docs/contracts/openapi.yaml@1.5.0 + schema.sql@v1.5",
    )
