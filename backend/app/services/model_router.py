"""Resolve a single owner-scoped model snapshot for an Agent turn."""

from dataclasses import dataclass
from typing import Callable

from sqlalchemy.orm import Session

from app.agent.llm import LlmConfig, LlmNotConfiguredError, load_llm_config
from app.agent.registry import registry
from app.core.errors import ConflictError, ValidationAppError
from app.repository import model_profiles as repo
from app.services.model_profiles import config_from_profile, profile_or_404


@dataclass(frozen=True, slots=True)
class RoutedModel:
    config: LlmConfig
    scope: str | None
    name: str | None
    required_capabilities: tuple[str, ...]


def validate_scope(scope: str, agent: str, task: str) -> None:
    if scope == "system" and not agent and not task:
        return
    if scope == "agent" and not task and registry.agent(agent):
        return
    if scope == "task" and registry.task(agent, task):
        return
    raise ValidationAppError("请分配到已注册的 Agent 或任务")


def resolve(
    user_id: int, db: Session, agent: str, task: str,
    *, legacy_loader: Callable[[int, Session], LlmConfig] = load_llm_config,
) -> RoutedModel:
    validate_scope("task", agent, task)
    definition = registry.task(agent, task)
    row = repo.resolve_route(user_id, db, agent, task)
    if row is None:
        try:
            config = legacy_loader(user_id, db)
        except LlmNotConfiguredError:
            # 「一个模型都没配」与「配好并启用了、但没分配给任何路由」是两种状态的
            # 不同故障：后者必须给出可操作的原因，而不是笼统的“尚未配置”。
            if repo.has_enabled_profile(user_id, db):
                raise ConflictError(
                    "模型配置已启用，但尚未分配为全局默认模型：请在「模型分配」中为全局默认选择该模型",
                    code="LLM_ROUTE_MISSING",
                ) from None
            raise
        return RoutedModel(config, None, None, definition.required_capabilities)
    route, profile = row
    if profile is None:
        raise ConflictError("路由所指向的模型配置已不存在", code="LLM_PROFILE_NOT_FOUND")
    return RoutedModel(config_from_profile(profile), route.scope, profile.name, definition.required_capabilities)


def set_route(user_id: int, db: Session, scope: str, agent: str, task: str, profile_id: int) -> None:
    validate_scope(scope, agent, task)
    repo.serialize_writes(user_id, db)
    profile = profile_or_404(user_id, db, profile_id)
    if not profile.enabled:
        raise ConflictError("请先启用模型配置", code="LLM_PROFILE_DISABLED")
    repo.assign(user_id, db, profile_id, scope, agent, task)


def clear_route(user_id: int, db: Session, scope: str, agent: str, task: str) -> None:
    validate_scope(scope, agent, task)
    repo.serialize_writes(user_id, db)
    route = repo.route(user_id, db, scope, agent, task)
    if route is not None:
        db.delete(route)
        db.flush()
