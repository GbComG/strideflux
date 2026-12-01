"""DSH profile patch 生成：把 StrideFlux 的业务 MCP 与权限策略声明成可加载的 patch。

DSH 的 patch 语法（Stage 1 实测）：``- insert:`` 追加新条目，``- id:`` 覆盖既有条目；
写错 id 会明确报 ``patch: entry "x" not found``，新增条目必须用 ``insert``。

生成内容（全部落在 ``<data-root>/dsh/``，不污染用户其他目录）：
1. ``mcp-strideflux``：StrideFlux 内部只读工具（stdio，白名单由服务端自己再收窄一次）；
2. ``mcp-garmin`` / ``mcp-coros``：可选，仅在对应数据源已连接时声明；
3. ``permission``：追加 ``strideflux-read`` 预设（read-only 沙箱 + ask 审批）；
4. ``agent-default-model``：把模型 route 固定到 StrideFlux 选定值（预算网关切点）。
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.services.agent_permission import (
    MODES,
    approval_of,
    normalize_mode,
    preset_of,
    sandbox_of,
)
from app.services.training_prompt import TrainingPrompt, training_prompt

INTERNAL_SERVER_NAME = "strideflux"
#: 向后兼容别名：默认（只读）档的预设名。
STRIDEFLUX_PRESET = MODES["read_only"]["preset"]

#: 需要关闭的插件行：shell / 作业 / skill / web / 遥测 / 命令面板 / 目标 / 子代理 / 工作流。
#:
#: 记录（2026-11-30，第二阶段）：**文件工具不再关闭**。``tool-fs`` / ``tool-fs-search``
#: 是 DSH 原生文件能力（read/write/edit/glob/grep），改写由 ``fs-sandbox`` 按会话
#: sandbox 模式围栏。以前把这两行关掉，等于既没有文件能力、又逼着自研一套平行工具。
#: ``tool-bash`` / ``tool-pwsh`` 仍然关闭：本产品要的是文件能力，不是任意命令执行；
#: 关掉 shell 也就没有"绕过 fs 闸门"的旁路。
DISABLED_ROWS: tuple[str, ...] = (
    "tool-bash", "tool-pwsh", "tool-jobs",
    "tool-skill", "skill", "skill-filesystem", "skill-badge", "skill-office",
    "tool-web", "web", "web-search-deepseek", "web-fetch-http",
    "agent-instructions", "commands", "command-feedback",
    "session-telemetry-otel",
    "goal", "goal-round-driver", "command-goal", "tool-goal",
    "subagent", "subagent-spawn-in-process", "subagent-fork-in-process",
    "tool-subagent", "tool-subagent-fork", "tool-subagent-control", "tool-subagent-list-agents",
    "tool-workflow", "command-compact", "web-deepseek-api", "workflow-ptc",
)


@dataclass(slots=True)
class McpServerSpec:
    """一个要挂到 DSH 的 MCP Server。"""

    name: str
    transport: str = "stdio"
    command: str | None = None
    args: list[str] = field(default_factory=list)
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    url: str | None = None

    def row(self) -> dict:
        config: dict = {"serverName": self.name, "transport": self.transport}
        if self.transport == "stdio":
            config.update({"command": self.command, "args": list(self.args)})
            if self.cwd:
                config["cwd"] = self.cwd
            if self.env:
                config["env"] = dict(self.env)
        else:
            config.update({"url": self.url})
        return {"id": f"mcp-{self.name}", "name": "@deepseek-ai/dsh-mcp-client", "config": config}


def _python_path(backend_dir: Path, *, frozen: bool) -> str:
    """MCP 子进程的 PYTHONPATH。

    真机事故（2026-12-01）：dev 下启动的 MCP 子进程用基础解释器，而 PYTHONPATH 只给了
    ``backend``，子进程 import 不到 sqlalchemy/pydantic 等依赖 → 直接退出，
    DSH 侧表现为 ``strideflux: server is disconnected``，**27 个业务工具全部不可用**。
    因此这里必须带上当前解释器自己的 site-packages。
    """
    paths: list[str] = [str(backend_dir)]
    if not frozen:
        # 关键：用**本进程真实的 sys.path**，而不是 sysconfig/site 猜出来的路径。
        # 桌面/测试进程可能用基础解释器 + 注入 venv site-packages 启动，
        # sysconfig 会指向基础解释器目录，子进程仍然 import 不到 fastapi/sqlalchemy。
        candidates = [entry for entry in sys.path
                      if entry and ("site-packages" in entry or "dist-packages" in entry)]
        for extra in candidates:
            if extra not in paths:
                paths.append(extra)
    return os.pathsep.join(paths)


def internal_server(*, backend_dir: Path, data_root: Path, python: str | None = None,
                    user_id: int = 1, allowed_tools: list[str] | None = None) -> McpServerSpec:
    """StrideFlux 内部 MCP Server 的启动声明。"""
    frozen = bool(getattr(sys, "frozen", False))
    env = {
        "PYTHONPATH": _python_path(backend_dir, frozen=frozen),
        "PYTHONUTF8": "1",
        "STRIDEFLUX_MCP_USER_ID": str(user_id),
        "RUNNERDATA_HOME": str(data_root),
    }
    if allowed_tools:
        env["STRIDEFLUX_MCP_ALLOWED_TOOLS"] = ",".join(allowed_tools)
    # 冻结包内没有独立 python.exe：用同一个可执行文件以 --mcp-server 启动，
    # 否则 DSH 只会看到 "strideflux 连续连接失败"，业务工具一个也用不上。
    return McpServerSpec(
        name=INTERNAL_SERVER_NAME,
        command=python or sys.executable,
        args=["--mcp-server"] if frozen else ["-m", "app.mcp.strideflux_server"],
        cwd=str(backend_dir),
        env=env,
    )


def build_patch(
    *,
    backend_dir: Path,
    data_root: Path,
    provider: str,
    model: str,
    servers: list[McpServerSpec],
    python: str | None = None,
    persona: "TrainingPrompt | None" = None,
    api_base_url: str | None = None,
    api_key_env: str = "DEEPSEEK_API_KEY",
    disable_developer_tools: bool = True,
    permission_mode: str = "read_only",
    workspace: Path | None = None,
) -> list[dict]:
    """返回可直接 yaml.safe_dump 的 patch 列表。"""
    rows: list[dict] = [{"insert": [spec.row() for spec in servers]}]
    # 固定模型 route：预算网关与计费口径都以这里为准，不允许 DSH 自己挑模型。
    rows.append({"id": "agent-default-model", "config": {"provider": provider, "model": model}})
    # OpenAI 兼容网关（StrideFlux 的模型档案就是这种）：用 pi-ai 自定义路由，key 走环境变量引用。
    if api_base_url:
        rows.append({
            "insert": [{
                "id": "llm-pi-ai",
                "name": "@deepseek-ai/dsh-llm-pi-ai",
                "config": {"providers": {provider: {
                    "apiKeyEnv": api_key_env, "baseURL": api_base_url.rstrip("/"),
                }}},
            }],
        })
    # 三档权限模式：直接复用 DSH 原生 permission-presets（sandbox + approval 打包）。
    # 真正的拦截在 fs-sandbox / sandbox-policy / user-approval，这里只做声明。
    preset_rows = {
        spec["preset"]: {
            "sandbox": spec["sandbox"],
            "approval": spec["approval"],
            "name": f"StrideFlux {spec['label']}",
            "description": spec["description"],
        }
        for spec in MODES.values()
    }
    mode = normalize_mode(permission_mode)
    rows.append({
        "id": "permission",
        "config": {"presets": preset_rows, "defaultPreset": preset_of(mode)},
    })
    # 显式写死 sandbox 模式与审批策略：不依赖 profile 里 `!!js process.env` 的求值结果，
    # 让"用户看到什么模式"和"运行时真正按什么模式执行"是同一个值。
    policy: dict = {"mode": sandbox_of(mode)}
    if workspace is not None:
        policy["workspaceRoot"] = str(workspace)
    rows.append({"id": "sandbox-policy", "config": policy})
    rows.append({"id": "approval", "config": {"policy": approval_of(mode)}})
    # 训练业务身份：覆盖 sdk profile 默认的 "You are a coding agent..." 人设。
    if persona is not None:
        rows.append({"id": "system-prompt", "config": persona.as_patch_config()})
    if disable_developer_tools:
        for row_id in DISABLED_ROWS:
            rows.append({"id": row_id, "disabled": True})
    return rows


def write_patch(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(rows, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def default_patch_path(data_root: Path) -> Path:
    return Path(data_root) / "dsh" / "patch-strideflux.yml"


def build_training_patch(*, backend_dir: Path, data_root: Path, provider: str, model: str,
                         servers: list[McpServerSpec], python: str | None = None,
                         api_base_url: str | None = None,
                         api_key_env: str = "DEEPSEEK_API_KEY",
                         permission_mode: str = "read_only",
                         workspace: Path | None = None) -> list[dict]:
    """生成产品默认 patch：业务 MCP + 三档权限预设 + 固定模型 + 训练业务人设。"""
    return build_patch(
        backend_dir=backend_dir, data_root=data_root, provider=provider, model=model,
        servers=servers, python=python, persona=training_prompt(),
        api_base_url=api_base_url, api_key_env=api_key_env,
        permission_mode=permission_mode, workspace=workspace,
    )


__all__ = [
    "INTERNAL_SERVER_NAME",
    "McpServerSpec",
    "STRIDEFLUX_PRESET",
    "build_patch",
    "build_training_patch",
    "default_patch_path",
    "internal_server",
    "write_patch",
]
