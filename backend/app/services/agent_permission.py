"""Agent 权限模式：把 DSH 原生 permission-presets 接到产品上。

设计边界（对应 `DSH_NATIVE_CAPABILITY_AUDIT.md` §2）：

- **不实现第二套判定**。三档模式直接映射到 DSH 原生
  ``permission.presets``（sandbox + approval 打包），真正的拦截发生在
  ``dsh-fs-sandbox`` / ``dsh-sandbox-policy`` / ``dsh-user-approval``。
- **切换只能进程级**：本运行时（0.2.1-rc.2）没有 ``session/query``，也没有权限 RPC，
  所以改模式 = 重建 patch + 重启运行时；新会话在 Agent 创建时固化权限。
- 本模块只负责：模式词表、持久化、审批应答（answerer）、以及运行时的模式比对。

审批结果词表沿用 DSH：``allowed-once`` / ``rejected``。原生没有"永远允许"，
所以 RunnerData 也不假装有——界面上的"本会话都允许"是切模式，不是审批累积。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.core.logging import get_logger

logger = get_logger("runnerdata.agent_permission")

#: 产品三档模式。顺序即界面顺序；键名是 RunnerData 的稳定标识（存盘用）。
MODES: dict[str, dict[str, str]] = {
    "read_only": {
        "preset": "strideflux-read",
        "sandbox": "read-only",
        "approval": "ask",
        "label": "只读",
        "description": "可浏览、搜索、读取与分析；任何文件改写都由原生 fs 沙箱拒绝。",
    },
    "workspace_write": {
        "preset": "strideflux-write",
        "sandbox": "workspace-write",
        "approval": "ask",
        "label": "授权目录内写入",
        "description": "可在授权目录内创建、修改、覆盖文件；目录之外的改写由原生沙箱拒绝。",
    },
    "full_access": {
        "preset": "strideflux-full",
        "sandbox": "danger-full-access",
        "approval": "never",
        "label": "完全授权",
        "description": "原生沙箱不再围栏；重要文件仍由 RunnerData 的授权范围与保护规则挡住。",
    },
}

DEFAULT_MODE = "read_only"

#: 审批等待上限。超时按 fail-closed 处理（DSH 原生语义：无 answerer 即拒绝）。
APPROVAL_TIMEOUT_SECONDS = 300.0

#: 本运行时有没有"把审批送到宿主"的通道。
#:
#: 2026-11-30 起运行时升级到 **0.2.2rc2**，实测（`_work/p3-approval/result-allow.json`）：
#: 越界写触发沙箱升级 → 宿主收到 ``approval/request`` → 应答 ``allowed-once`` →
#: 工具重试成功、文件真实落盘、``approval/asked`` / ``approval/decided`` 入日志。
#: 0.2.1rc2 上同样的场景只会得到 ``unavailable``（无桥），所以这条能力是升级带来的硬收益。
APPROVAL_CHANNEL_AVAILABLE = True

#: 完全授权（danger-full-access）是否作为**可发布的**档位。
#:
#: 原生 ``danger-full-access`` 的语义就是"不围栏"，而 ``fs-sandbox`` 没有"重要文件"概念，
#: 宿主也拿不到每次写的目的地（``approval/request`` 只带 toolName/reason/callId）。
#: 因此在本运行时无法对原生 ``write``/``edit`` 做到可靠的全路径保护 —— 数据库、DPAPI
#: 密钥、安装目录都可能在"完全授权"下被直接改写。
#:
#: 按任务书要求：**无法可靠保护就不发布**。默认关闭；只有内部验收时通过
#: ``RUNNERDATA_ENABLE_FULL_ACCESS=1`` 显式打开（界面会标注"未发布/无保护"）。
def full_access_enabled() -> bool:
    return (os.environ.get("RUNNERDATA_ENABLE_FULL_ACCESS") or "").strip() in {"1", "true", "yes"}


def release_modes() -> list[str]:
    return [mode for mode in MODES if mode != "full_access" or full_access_enabled()]


#: 命中即自动拒绝升级审批的保护标记（数据根、密钥、安装目录、系统目录）。
_VETO_MARKERS = (
    r"\dsh\home", r"\dsh\workspace", "runnerdata.db", "rootkey.dpapi", ".dpapi",
    r"\appdata\local\runnerdata", "program files", r"\windows\\", r"\backups\\",
)

_DRIVE_PATH = re.compile(r"[A-Za-z]:[\\/][^\s，。；、\"'<>|?*]+")


def protected_targets(reason: str | None) -> list[str]:
    """从审批理由里挑出**看起来是受保护位置**的路径（模型给的文本，不是可信来源）。

    这是"补充防线"：真正的边界仍是 ``workspace-write`` 的沙箱围栏。升级审批一旦放行，
    原生写入就完全不受围栏约束，所以这里宁可多拒。
    """
    if not reason:
        return []
    hits: list[str] = []
    for raw in _DRIVE_PATH.findall(reason):
        lowered = raw.lower()
        if any(marker in lowered for marker in _VETO_MARKERS):
            hits.append(raw)
    return hits


def normalize_mode(value: str | None) -> str:
    """未知值回落到默认只读，绝不因为配置脏了就放宽权限。"""
    if value in MODES:
        return str(value)
    return DEFAULT_MODE


def preset_of(mode: str) -> str:
    return MODES[normalize_mode(mode)]["preset"]


def sandbox_of(mode: str) -> str:
    return MODES[normalize_mode(mode)]["sandbox"]


def approval_of(mode: str) -> str:
    return MODES[normalize_mode(mode)]["approval"]


def describe_modes() -> list[dict[str, str]]:
    return [
        {"mode": key, **{k: value.get(k, "") for k in ("preset", "sandbox", "approval",
                                                      "label", "description")}}
        for key, value in MODES.items()
    ]


# --------------------------------------------------------------------- 持久化
def settings_path(data_root: Path) -> Path:
    return Path(data_root) / "dsh" / "permission.json"


def read_mode(data_root: Path) -> str:
    path = settings_path(data_root)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return DEFAULT_MODE
    if not isinstance(payload, dict):
        return DEFAULT_MODE
    return normalize_mode(payload.get("mode"))


def write_mode(data_root: Path, mode: str, *, workspace: str | None = None) -> dict[str, Any]:
    """保存模式。``workspace`` 是用户选定的授权目录（None 表示用产品默认工作区）。"""
    value = normalize_mode(mode)
    path = settings_path(data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {"mode": value}
    if workspace:
        payload["workspace"] = str(workspace)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("agent_permission_mode_saved", extra={"mode": value})
    return payload


def read_settings(data_root: Path) -> dict[str, Any]:
    path = settings_path(data_root)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"mode": DEFAULT_MODE}
    if not isinstance(payload, dict):
        return {"mode": DEFAULT_MODE}
    payload["mode"] = normalize_mode(payload.get("mode"))
    return payload


# ------------------------------------------------------------------ 审批应答
@dataclass
class PendingApproval:
    request_id: str
    run_id: str
    tool: str | None
    reason: str | None
    created_at: float = field(default_factory=time.time)
    decision: str | None = None
    event: threading.Event = field(default_factory=threading.Event, repr=False)
    granted_by: str | None = None

    def snapshot(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "run_id": self.run_id,
            "tool": self.tool,
            "reason": self.reason,
            "created_at": self.created_at,
            "decision": self.decision,
        }


class ApprovalBroker:
    """把 DSH 的 ``approval/request`` 变成一次可等待的用户决策。

    DSH 一次审批只覆盖一次操作（``allowed-once``），所以这里不缓存"以后都允许"：
    用户想少被打断，应该切到"完全授权"模式，而不是在这里攒授权。
    """

    def __init__(self, *, timeout: float = APPROVAL_TIMEOUT_SECONDS) -> None:
        self._pending: dict[str, PendingApproval] = {}
        self._lock = threading.Lock()
        self.timeout = timeout

    def request(self, *, run_id: str, params: dict[str, Any],
                notify: Callable[[dict[str, Any]], None] | None = None) -> str:
        """阻塞直到用户决策或超时；返回 DSH 词表里的 outcome。"""
        item = PendingApproval(
            request_id=str(params.get("requestId") or uuid.uuid4().hex),
            run_id=run_id,
            tool=params.get("toolName"),
            reason=params.get("reason"),
        )
        with self._lock:
            self._pending[item.request_id] = item
        if notify is not None:
            try:
                notify({"type": "approval_required", **item.snapshot()})
            except Exception:  # noqa: BLE001 - 通知失败不能变成放行
                logger.exception("approval_notify_failed")
        decided = item.event.wait(self.timeout)
        with self._lock:
            self._pending.pop(item.request_id, None)
        if not decided:
            logger.warning("approval_timeout", extra={"request_id": item.request_id})
            return "rejected"
        return "allowed-once" if item.decision == "allow" else "rejected"

    def decide(self, request_id: str, decision: str) -> bool:
        with self._lock:
            item = self._pending.get(request_id)
        if item is None:
            return False
        item.decision = "allow" if decision in {"allow", "allowed-once"} else "deny"
        item.granted_by = decision
        item.event.set()
        return True

    def pending(self, run_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._pending.values())
        return [item.snapshot() for item in items if run_id is None or item.run_id == run_id]


_broker: ApprovalBroker | None = None


def get_broker() -> ApprovalBroker:
    global _broker
    if _broker is None:
        _broker = ApprovalBroker()
    return _broker


__all__ = [
    "APPROVAL_CHANNEL_AVAILABLE",
    "full_access_enabled",
    "protected_targets",
    "release_modes",
    "APPROVAL_TIMEOUT_SECONDS",
    "ApprovalBroker",
    "DEFAULT_MODE",
    "MODES",
    "PendingApproval",
    "approval_of",
    "describe_modes",
    "get_broker",
    "normalize_mode",
    "preset_of",
    "read_mode",
    "read_settings",
    "sandbox_of",
    "settings_path",
    "write_mode",
]
