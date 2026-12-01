"""数据根解析：所有本地资产（SQLite、DSH home、训练资产）必须落在同一个根下。

优先级：
1. ``RUNNERDATA_HOME`` 环境变量（桌面 ``--data-root``、隔离测试显式指定）
2. ``settings.sqlite_data_root``（未显式配置 DATABASE_URL 时的默认根）
3. ``%LOCALAPPDATA%\\RunnerData``（Windows 正式默认）

集中在一处的理由：之前分别在 runtime 与工具层各写一遍，隔离测试时工具写到了正式根
（已修正）。任何新增的本地路径都必须经过这里。
"""

from __future__ import annotations

import os
from pathlib import Path


def resolve_data_root() -> Path:
    env = (os.environ.get("RUNNERDATA_HOME") or "").strip()
    if env:
        return Path(env)
    try:
        from app.core.config import get_settings

        configured = getattr(get_settings(), "sqlite_data_root", None)
        if configured:
            return Path(configured)
    except Exception:  # noqa: BLE001 - 配置未就绪时按默认根回退
        pass
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "RunnerData"
    return Path.home() / "AppData" / "Local" / "RunnerData"


__all__ = ["resolve_data_root"]
