"""T10 训练负荷/状态只读 API。

数据来源只能是 LoadService / StatusService；路由不直接查库、不调用 MCP、不计算指标。
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Query

from app.api.v1.deps import CurrentUser, DbSession
from app.core.errors import ConflictError, ValidationAppError
from app.schemas.training_metrics import (
    TrainingLoadDayOut,
    TrainingLoadOut,
    TrainingMetricUnitsOut,
    TrainingStatusOut,
    TrainingStatusValueOut,
)
from app.services import load_service, status_service

router = APIRouter(tags=["training-metrics"])


def _load_out(result: load_service.LoadQueryResult) -> TrainingLoadOut:
    days = [
        TrainingLoadDayOut(
            date=day.date,
            source_type=day.source_type,
            data_source_id=day.data_source_id,
            acute_load=day.acute_load,
            chronic_load=day.chronic_load,
            load_ratio=day.load_ratio,
            acwr_status=day.acwr_status,
            acwr_percent=day.acwr_percent,
            optimal_chronic_load_min=day.optimal_chronic_load_min,
            optimal_chronic_load_max=day.optimal_chronic_load_max,
            units=TrainingMetricUnitsOut(**day.units),
            missing_fields=list(day.missing_fields),
            fetched_at=day.fetched_at,
        )
        for day in result.days
    ]
    return TrainingLoadOut(
        status=result.status,
        start_date=result.start_date,
        end_date=result.end_date,
        source_type=result.source_type,
        data_source_id=result.data_source_id,
        days=days,
        missing_reason=result.missing_reason,
    )


def _status_out(result: status_service.StatusQueryResult) -> TrainingStatusOut:
    value = None
    if result.value is not None:
        value = TrainingStatusValueOut(
            date=result.value.date,
            source_type=result.value.source_type,
            data_source_id=result.value.data_source_id,
            raw_status_code=result.value.raw_status_code,
            raw_status_name=result.value.raw_status_name,
            feedback=result.value.feedback,
            missing_fields=list(result.value.missing_fields),
            fetched_at=result.value.fetched_at,
        )
    return TrainingStatusOut(
        status=result.status,
        date=result.date,
        source_type=result.source_type,
        data_source_id=result.data_source_id,
        value=value,
        missing_reason=result.missing_reason,
    )


@router.get("/training-metrics/load", response_model=TrainingLoadOut,
            summary="Garmin 原生训练负荷（只读）")
def get_training_load(
    user: CurrentUser, db: DbSession,
    start_date: date = Query(..., description="起始日期 YYYY-MM-DD"),
    end_date: date = Query(..., description="结束日期 YYYY-MM-DD；跨度最多 90 天"),
) -> TrainingLoadOut:
    try:
        result = load_service.get_load(
            user.user_id, db, start_date=start_date, end_date=end_date,
        )
    except load_service.LoadSourceAmbiguity as exc:
        raise ConflictError(str(exc), detail={"reason": "data_source_ambiguity"}) from exc
    except load_service.LoadQueryError as exc:
        raise ValidationAppError(str(exc), detail={"reason": "invalid_date_range"}) from exc
    return _load_out(result)


@router.get("/training-metrics/status", response_model=TrainingStatusOut,
            summary="Garmin 原生训练状态（只读）")
def get_training_status(
    user: CurrentUser, db: DbSession,
    day: date = Query(..., alias="date", description="日期 YYYY-MM-DD"),
) -> TrainingStatusOut:
    try:
        result = status_service.get_status(user.user_id, db, local_date=day)
    except status_service.StatusSourceAmbiguity as exc:
        raise ConflictError(str(exc), detail={"reason": "data_source_ambiguity"}) from exc
    except status_service.StatusQueryError as exc:
        raise ValidationAppError(str(exc), detail={"reason": "invalid_status_query"}) from exc
    return _status_out(result)


__all__ = ["router"]
