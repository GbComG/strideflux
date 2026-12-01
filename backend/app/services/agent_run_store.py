"""Agent run 的落盘快照：刷新页面/重启进程后仍能看到历史执行记录。

存在 ``<data-root>/dsh/runs/<run_id>.json``（原子写），内容与 ``AgentRun.snapshot()`` 一致。
只保存**事实**（事件序列、最终文本、结束原因、错误），不保存模型 Key 或任何上下文外泄物。

明确不做的事：不把"上次还在跑"的 run 在重启后伪装成仍然运行——重启后它一定已经中断，
按 ``interrupted`` 如实呈现（前端据此提示，而不是显示一个永远转圈的进度）。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Iterable

from app.core.logging import get_logger

logger = get_logger("runnerdata.agent_runs")

TERMINAL = {"completed", "failed", "cancelled", "interrupted"}


class AgentRunStore:
    """最小文件快照库（单用户桌面，无需数据库事务）。"""

    def __init__(self, root: Path, *, keep: int = 100) -> None:
        self.root = Path(root)
        self.keep = keep
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, run_id: str) -> Path:
        safe = "".join(ch for ch in run_id if ch.isalnum() or ch in "-_")
        return self.root / f"{safe}.json"

    def save(self, snapshot: dict[str, Any]) -> None:
        run_id = snapshot.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            return
        path = self._path(run_id)
        tmp = path.with_suffix(".tmp")
        payload = {**snapshot, "saved_at": time.time()}
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            logger.warning("agent_run_snapshot_failed", extra={"run_id": run_id})

    def load(self, run_id: str) -> dict[str, Any] | None:
        path = self._path(run_id)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        files = sorted(self.root.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True)
        out: list[dict[str, Any]] = []
        for path in files[: max(0, limit)]:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(data, dict):
                out.append(data)
        return out

    def prune(self) -> None:
        files = sorted(self.root.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True)
        for path in files[self.keep:]:
            try:
                path.unlink()
            except OSError:
                pass


def mark_interrupted(snapshot: dict[str, Any]) -> dict[str, Any]:
    """进程重启后，上次未结束的 run 如实标记为 interrupted。"""
    if snapshot.get("status") in TERMINAL:
        return snapshot
    return {**snapshot, "status": "interrupted", "finish_reason": "interrupted",
            "error": "任务在应用重启时中断，未完成"}


__all__ = ["AgentRunStore", "TERMINAL", "mark_interrupted"]
