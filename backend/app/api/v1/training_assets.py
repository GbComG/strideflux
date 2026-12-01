"""训练资产 API：只读浏览 + 计划草稿的「确认生效」。

写入草稿由 Agent 通过 MCP 工具完成（``plan_save_draft``）；
本路由只负责**用户侧**动作——确认生效是唯一能把 ``confirmed_by_user`` 置真的入口。
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Body, Query
from pydantic import BaseModel, Field

from app.api.v1.deps import CurrentUser
from app.core.data_root import resolve_data_root
from app.core.errors import NotFoundError, ValidationAppError
from app.services.training_assets import AssetError, TrainingAssets

router = APIRouter(tags=["training"])


def _assets() -> TrainingAssets:
    return TrainingAssets(Path(resolve_data_root()) / "training")


class ConfirmPlanIn(BaseModel):
    version: int = Field(ge=1)
    effective_from: str = Field(min_length=10, max_length=10, description="YYYY-MM-DD")
    reason: str | None = Field(default=None, max_length=200)


@router.get("/training/assets", summary="训练资产一览（计划/日志/复盘/身体指标）")
def training_asset_index(user: CurrentUser) -> dict:
    return _assets().snapshot()


@router.get("/training/plans/{plan_id}", summary="读取训练计划版本（默认最新）")
def read_training_plan(user: CurrentUser, plan_id: str, version: int | None = Query(default=None, ge=1)) -> dict:
    try:
        return _assets().read_plan(plan_id, version)
    except AssetError as exc:
        raise NotFoundError(str(exc)) from exc


@router.post("/training/plans/{plan_id}/confirm", status_code=201,
             summary="确认计划版本生效（生成新的已确认版本）")
def confirm_training_plan(user: CurrentUser, plan_id: str, payload: ConfirmPlanIn = Body(...)) -> dict:
    """确认会把目标版本复制为新版本并标记 ``confirmed_by_user=true``，旧版本保持原样。"""
    try:
        saved = _assets().confirm_plan(plan_id, payload.version,
                                       effective_from=payload.effective_from,
                                       reason=payload.reason or "用户确认生效")
    except AssetError as exc:
        raise ValidationAppError(str(exc)) from exc
    return {
        "plan_id": saved.plan_id,
        "version": saved.version,
        "confirmed_by_user": True,
        "effective_from": payload.effective_from,
        "message": "已确认生效",
    }


@router.get("/training/logs/{month}", summary="读取某月训练日志")
def read_training_log(user: CurrentUser, month: str) -> dict:
    try:
        return {"month": month, "markdown": _assets().read_log(month)}
    except AssetError as exc:
        raise NotFoundError(str(exc)) from exc


@router.get("/training/reviews/{kind}", summary="列出某类复盘")
def list_training_reviews(user: CurrentUser, kind: str) -> dict:
    try:
        return {"kind": kind, "items": _assets().list_reviews(kind)}
    except AssetError as exc:
        raise ValidationAppError(str(exc)) from exc


@router.get("/training/reviews/{kind}/{review_id}", summary="读取复盘正文")
def read_training_review(user: CurrentUser, kind: str, review_id: str) -> dict:
    try:
        return _assets().read_review(kind, review_id)
    except AssetError as exc:
        raise NotFoundError(str(exc)) from exc
