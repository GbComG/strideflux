"""把 DSH 运行时接到产品上：解析模型路由、生成 patch、启动并交给 AgentFacade。

安全与预算边界：
- 模型 base_url / model / api_key 一律来自 StrideFlux 自己的模型档案（`model_router.resolve`），
  不读环境里"碰巧存在"的 Key，也不让 DSH 自选模型；
- api_key 只通过子进程环境变量传递（``DEEPSEEK_API_KEY``），**不写进 patch 文件**；
- 运行时 home 与工作目录固定在 ``<data-root>/dsh/`` 下，与用户其他目录隔离；
- 运行时未就绪或模型未配置时抛出明确错误，不降级成"假 Agent"。
"""

from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy.orm import Session

from app.agent.llm import load_llm_config
from app.agent.registry import CHAT_TASK, RUNNERDATA
from app.core.logging import get_logger
from app.services.agent_facade import get_agent_facade
from app.services.agent_permission import approval_of, normalize_mode, read_settings, sandbox_of
from app.services.agent_run_store import AgentRunStore
from app.services.dsh_profile import (
    build_training_patch,
    default_patch_path,
    internal_server,
    write_patch,
)
from app.services.dsh_runtime import DshRuntime, DshRuntimeError, resolve_dsh_bin
from app.services.llm_proxy import ProxyTarget, get_llm_gateway
from app.services.model_router import resolve

logger = get_logger("runnerdata.agent_runtime")

#: 在 DSH 里注册的 provider 路由名（pi-ai 自定义路由，与 base_url 一起声明）。
PROVIDER_ROUTE = "deepseek"
BACKEND_DIR = Path(__file__).resolve().parents[2]

#: 最近一次登记给预算网关的上游目标（用于每个 run 重新绑定 run_id）。
_target: ProxyTarget | None = None


def current_target() -> ProxyTarget | None:
    return _target


def data_root() -> Path:
    """与桌面入口一致的 StrideFlux 数据根（统一解析，见 core.data_root）。"""
    from app.core.data_root import resolve_data_root

    return resolve_data_root()


def agent_workspace(root: Path | None = None) -> Path:
    """Agent 的授权工作区：默认 ``<data-root>/dsh/workspace``，可由用户改到别的目录。

    ``workspace-write`` 模式只允许写这个根（DSH 原生 ``fs-sandbox`` 的围栏语义），
    所以"换授权目录"= 换这个值，而不是另写一套路径判定。
    """
    root = root or data_root()
    settings = read_settings(root)
    chosen = settings.get("workspace")
    if isinstance(chosen, str) and chosen.strip():
        return Path(chosen)
    return root / "dsh" / "workspace"


def build_runtime(*, user_id: int, db: Session, python: str | None = None,
                  permission_mode: str | None = None) -> DshRuntime:
    """按当前模型档案与权限模式组装运行时（不启动），并让模型请求指向本地预算网关。"""
    route = resolve(user_id, db, RUNNERDATA.key, CHAT_TASK.key, legacy_loader=load_llm_config)
    config = route.config
    if not config.base_url or not config.model:
        raise DshRuntimeError("模型档案缺少 base_url 或 model", code="MODEL_NOT_CONFIGURED")
    root = data_root()
    mode = normalize_mode(permission_mode if permission_mode is not None
                          else read_settings(root).get("mode"))
    workspace = agent_workspace(root)
    gateway = get_llm_gateway()
    gateway_base, gateway_token = gateway.start()
    # 网关登记：真实上游与预算归属都在网关内存里，patch 只拿到本地地址与一次性 token。
    global _target
    _target = ProxyTarget(
        base_url=config.base_url, api_key=config.api_key, model=config.model,
        provider_key=config.provider_key, user_id=user_id, run_id="pending",
        agent_key=RUNNERDATA.key, task_key=CHAT_TASK.key, route_scope=route.scope,
        model_profile_id=config.profile_id,
    )
    gateway.set_default(_target)
    patch_path = default_patch_path(root)
    rows = build_training_patch(
        backend_dir=BACKEND_DIR, data_root=root, provider=PROVIDER_ROUTE, model=config.model,
        servers=[internal_server(backend_dir=BACKEND_DIR, data_root=root, user_id=user_id,
                                 python=python or sys.executable)],
        api_base_url=gateway_base,
        permission_mode=mode,
        workspace=workspace,
    )
    write_patch(patch_path, rows)
    runtime = DshRuntime(
        home=root / "dsh" / "home",
        workspace=workspace,
        patches=[patch_path],
        dsh_bin=resolve_dsh_bin(),
        provider=PROVIDER_ROUTE,
        model=config.model,
        extra_env={
            "DEEPSEEK_API_KEY": gateway_token,
            "DEEPSEEK_BASE_URL": gateway_base,
            # 与 patch 里的 sandbox/approval 保持一致：profile 的默认值也由它推导，
            # 两处写成同一个值，避免"前端显示 A、运行时按 B 执行"。
            "DSH_PERMISSION_MODE": sandbox_of(mode),
        },
    )
    # 记在运行时句柄上，供"模式变了要重启"的比对使用。
    runtime.permission_mode = mode  # type: ignore[attr-defined]
    runtime.approval_policy = approval_of(mode)  # type: ignore[attr-defined]
    return runtime


def ensure_runtime(*, user_id: int, db: Session, python: str | None = None,
                   permission_mode: str | None = None) -> DshRuntime:
    """取得或启动进程内唯一的运行时；权限模式变化时按原生语义重建。

    本运行时（0.2.1-rc.2）没有权限 RPC，Agent 创建时就把权限固化进会话，
    所以"改模式"必须换一个组合过的运行时进程 —— 这是原生机制，不是绕路。
    """
    facade = get_agent_facade()
    root = data_root()
    mode = normalize_mode(permission_mode if permission_mode is not None
                          else read_settings(root).get("mode"))
    try:
        existing = facade.runtime()
    except DshRuntimeError:
        existing = None
    if existing is not None:
        current = getattr(existing, "permission_mode", None)
        if current == mode and existing.workspace == agent_workspace(root):
            return existing
        logger.info("agent_runtime_permission_change",
                    extra={"from": current, "to": mode})
        # 快速回收：本运行时没有 shutdown RPC，走 stop() 会白等 20 秒超时。
        existing.terminate()
        get_agent_facade().attach_runtime(None)  # type: ignore[arg-type]
    runtime = build_runtime(user_id=user_id, db=db, python=python, permission_mode=mode)
    runtime.start()
    facade.attach_runtime(runtime)
    facade.attach_store(AgentRunStore(data_root() / "dsh" / "runs"))
    # 每个 run 开跑前把预算归属切到该 run：请求必须记到具体任务上，不能只记到"某个会话"。
    gateway = get_llm_gateway()

    def bind(run) -> None:  # noqa: ANN001 - AgentRun
        base = current_target()
        if base is None:
            raise DshRuntimeError("预算网关尚未登记上游", code="BUDGET_NOT_BOUND")
        gateway.set_default(ProxyTarget(
            base_url=base.base_url, api_key=base.api_key, model=base.model,
            provider_key=base.provider_key, user_id=base.user_id, run_id=run.run_id,
            agent_key=base.agent_key, task_key=base.task_key, route_scope=base.route_scope,
            model_profile_id=base.model_profile_id,
        ))

    facade.on_run_start = bind
    logger.info("agent_runtime_attached", extra={"user_id": user_id, "model": runtime.model})
    return runtime


def shutdown_runtime() -> int:
    return get_agent_facade().shutdown()


__all__ = ["PROVIDER_ROUTE", "agent_workspace", "build_runtime", "data_root",
           "ensure_runtime", "shutdown_runtime"]
