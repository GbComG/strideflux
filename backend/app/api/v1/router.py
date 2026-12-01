"""v1 路由聚合：七个模块 + 系统端点的入口全部在此登记。"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import (
    activities,
    agent,
    agent_currency,
    garmin_sidecar,
    analysis,
    data,
    model_profiles,
    model_routing,
    profile,
    settings,
    sources,
    system,
    training_memory,
    training_assets,
    training_metrics,
    training_plans,
)

api_router = APIRouter()
api_router.include_router(system.router)
api_router.include_router(activities.router)
api_router.include_router(analysis.router)
api_router.include_router(data.router)
api_router.include_router(sources.router)
api_router.include_router(training_metrics.router)
api_router.include_router(agent.router)
api_router.include_router(agent_currency.router)
api_router.include_router(garmin_sidecar.router)
api_router.include_router(training_memory.router)
api_router.include_router(training_plans.router)
api_router.include_router(training_assets.router)
api_router.include_router(profile.router)
api_router.include_router(settings.router)
api_router.include_router(model_profiles.router)
api_router.include_router(model_routing.router)

__all__ = ["api_router"]
