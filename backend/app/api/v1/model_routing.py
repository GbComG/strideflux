from fastapi import APIRouter, Query, Response

from app.agent.registry import registry
from app.api.v1.deps import CurrentUser, DbSession
from app.core.errors import AppError
from app.repository import model_profiles
from app.schemas.model_routing import EffectiveModel, RouteAssignment, RoutingAgent, RoutingCatalog, RoutingTask
from app.services import model_router
from app.services.agent_budget_policy import QuoteUnavailable, load_budget_policy
from app.services.agent_cost import PricingUnavailable
from app.services.model_catalog import capabilities_for, require_capabilities

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("/model-routing/catalog", response_model=RoutingCatalog)
def get_catalog(user: CurrentUser) -> RoutingCatalog:
    return RoutingCatalog(agents=[
        RoutingAgent(key=agent.key, name=agent.name, tasks=[
            RoutingTask(key=task.key, name=task.name, required_capabilities=task.required_capabilities)
            for task in agent.tasks
        ]) for agent in registry.catalog()
    ])


@router.get("/model-routes", response_model=list[RouteAssignment])
def list_routes(user: CurrentUser, db: DbSession) -> list[RouteAssignment]:
    return [RouteAssignment.model_validate(row) for row in model_profiles.routes(user.user_id, db)]


@router.put("/model-routes", status_code=204)
def put_route(user: CurrentUser, db: DbSession, payload: RouteAssignment) -> Response:
    model_router.set_route(user.user_id, db, payload.scope, payload.agent_key, payload.task_key, payload.profile_id)
    return Response(status_code=204)


@router.delete("/model-routes", status_code=204)
def clear_route(user: CurrentUser, db: DbSession, scope: str, agent_key: str = "", task_key: str = "") -> Response:
    model_router.clear_route(user.user_id, db, scope, agent_key, task_key)
    return Response(status_code=204)


@router.get("/model-routing/effective", response_model=EffectiveModel)
def get_effective_model(
    user: CurrentUser, db: DbSession, agent_key: str = Query(max_length=32), task_key: str = Query(max_length=32),
) -> EffectiveModel:
    model_router.validate_scope("task", agent_key, task_key)
    try:
        resolved = model_router.resolve(user.user_id, db, agent_key, task_key)
    except AppError as exc:
        return EffectiveModel(error_code=exc.code, message=exc.message)
    config = resolved.config
    capabilities = capabilities_for(config.base_url, config.model, config.provider_key)
    effective = EffectiveModel(
        profile_id=config.profile_id, name=resolved.name, provider_key=config.provider_key,
        model=config.model, scope=resolved.scope, capabilities=capabilities.as_dict(),
    )
    try:
        require_capabilities(capabilities, resolved.required_capabilities, config.max_tokens)
    except AppError as exc:
        effective.error_code = exc.code
        effective.message = exc.message
    try:
        load_budget_policy(config.base_url, config.model, config.provider_key, user.user_id)
    except QuoteUnavailable as exc:
        effective.price_status = exc.status
        effective.price_message = str(exc)
    except PricingUnavailable:
        effective.price_status = "unknown"
        effective.price_message = "无法确认模型价格"
    else:
        effective.price_status = "available"
    return effective
