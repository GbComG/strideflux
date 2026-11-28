from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class RouteKey(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Literal["system", "agent", "task"]
    agent_key: str = Field(default="", max_length=32)
    task_key: str = Field(default="", max_length=32)


class RouteAssignment(RouteKey):
    model_config = ConfigDict(extra="forbid", from_attributes=True)
    profile_id: int = Field(gt=0)


class RoutingTask(BaseModel):
    key: str
    name: str
    required_capabilities: tuple[str, ...]


class RoutingAgent(BaseModel):
    key: str
    name: str
    tasks: list[RoutingTask]


class RoutingCatalog(BaseModel):
    agents: list[RoutingAgent]


class EffectiveModel(BaseModel):
    profile_id: int | None = None
    name: str | None = None
    provider_key: str | None = None
    model: str | None = None
    scope: str | None = None
    error_code: str | None = None
    message: str | None = None
    price_status: str | None = None
    price_message: str | None = None
    capabilities: dict[str, bool | int | None] = Field(default_factory=dict)
