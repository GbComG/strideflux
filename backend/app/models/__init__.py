"""模型聚合入口：Alembic 与契约校验脚本通过本模块拿到全部表的 metadata。"""

from __future__ import annotations

from app.models.activity import Activity, ActivityLap, ActivitySource, ActivityStream
from app.models.agent import AgentConversation, AgentMessage, AgentToolCall
from app.models.agent_budget import AgentBudgetCounter, AgentUsage
from app.models.base import Base
from app.models.model_profile import ModelProfile, ModelRouteAssignment
from app.models.metric import ComputedMetric, DailyHealth, MetricDefinition, VendorMetric
from app.models.source import (
    SOURCE_STATUSES,
    SOURCE_TYPES,
    SYNC_STATUSES,
    TRIGGER_TYPES,
    DataSource,
    ImportedFile,
    SyncEvent,
    SyncJob,
)
from app.models.training_plan import AgentActionConfirmation, AgentActionEvent, TrainingPlan, TrainingPlanSession, TrainingPlanWeek
from app.models.training_memory import TrainingGoal, TrainingProfileFact, TrainingReview
from app.models.user import User, UserProfile, UserSettings

__all__ = [
    "Base",
    "User",
    "UserProfile",
    "UserSettings",
    "Activity",
    "ActivitySource",
    "ActivityLap",
    "ActivityStream",
    "DataSource",
    "SyncJob",
    "SyncEvent",
    "ImportedFile",
    "AgentConversation",
    "AgentMessage",
    "AgentToolCall",
    "AgentBudgetCounter",
    "AgentUsage",
    "ModelProfile",
    "ModelRouteAssignment",
    "TrainingGoal",
    "TrainingProfileFact",
    "TrainingReview",
    "VendorMetric",
    "ComputedMetric",
    "MetricDefinition",
    "DailyHealth",
    "SOURCE_TYPES",
    "TRIGGER_TYPES",
    "SYNC_STATUSES",
    "SOURCE_STATUSES",
]
