"""Agent and task definitions shared by dispatch and model settings."""

from dataclasses import dataclass
import re


@dataclass(frozen=True, slots=True)
class TaskDefinition:
    key: str
    name: str
    required_capabilities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AgentDefinition:
    key: str
    name: str
    tasks: tuple[TaskDefinition, ...]


class AgentRegistry:
    def __init__(self) -> None:
        self._agents: dict[str, AgentDefinition] = {}

    def register(self, definition: AgentDefinition) -> None:
        keys = [task.key for task in definition.tasks]
        if definition.key in self._agents or len(set(keys)) != len(keys):
            raise ValueError("Duplicate agent or task")
        if not all(re.fullmatch(r"[a-z][a-z0-9_]{0,31}", key) for key in (definition.key, *keys)):
            raise ValueError("Invalid registry key")
        self._agents[definition.key] = definition

    def catalog(self) -> tuple[AgentDefinition, ...]:
        return tuple(self._agents.values())

    def agent(self, key: str) -> AgentDefinition | None:
        return self._agents.get(key)

    def task(self, agent_key: str, task_key: str) -> TaskDefinition | None:
        agent = self.agent(agent_key)
        return next((task for task in agent.tasks if task.key == task_key), None) if agent else None


CHAT_TASK = TaskDefinition("chat", "对话问答", ("tool_calling",))
RUNNERDATA = AgentDefinition("runnerdata", "RunnerData", (CHAT_TASK,))
registry = AgentRegistry()
registry.register(RUNNERDATA)
