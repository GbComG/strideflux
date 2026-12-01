"""文件操作工具（RunnerData 扩展，补 DSH 原生缺口）。

为什么需要这一组（证据见 `DSH_NATIVE_CAPABILITY_AUDIT.md` §3）：

- DSH 原生已有 ``read`` / ``write`` / ``edit`` / ``glob`` / ``grep``，
  这些**不重复实现**；
- 原生没有独立的删除 / 复制 / 移动 / 建目录（本运行时的 ``apply_patch`` 不存在），
  所以这里只补这四个缺口。

权限不另起一套：模式（read-only / workspace-write / danger-full-access）与授权目录
全部读自 ``agent_permission``，与注入 patch 的值同源。原生围栏负责 read/write/edit，
本模块负责自己这四个动作，判定规则与 ``dsh-fs-sandbox`` 一致：

- ``read-only`` 一律拒绝；
- ``workspace-write`` 只允许授权工作区内；
- ``danger-full-access`` 不围栏，但**重要文件永远拒绝**（原生没有这条，这里补上）。

删除不直接 unlink：移入工作区内的 ``.runnerdata-trash``，可恢复。
"""

from __future__ import annotations

import os
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.context import UserContext
from app.core.errors import ValidationAppError
from app.tools.registry import ToolRegistry, ToolSpec

DRAFT_SCOPE = "user:write:draft"
TRASH_DIRNAME = ".runnerdata-trash"

#: 任何模式下都不可改写/删除的东西：凭据、数据库、运行时 home、安装目录、系统目录。
PROTECTED_SUFFIXES = (".dpapi", ".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", ".pem", ".key")
PROTECTED_NAMES = frozenset({
    ".env", "rootkey.dpapi", "provisioned.json", "permission.json", "runnerdata.db",
})
PROTECTED_SYSTEM_ROOTS = (
    "c:\\windows", "c:\\program files", "c:\\program files (x86)", "c:\\programdata",
)


class FileToolDenied(ValidationAppError):
    """文件操作被策略拒绝（与原生 FS_SANDBOX_DENIED 同语义）。"""

    def __init__(self, message: str, *, mode: str) -> None:
        super().__init__(f"[sandbox: file access denied under {mode} mode] {message}")


def _settings() -> tuple[str, str, Path]:
    """返回 ``(模式键, 原生沙箱名, 授权目录)``。

    拒绝信息用**原生沙箱名**（``read-only`` / ``workspace-write`` /
    ``danger-full-access``），与 DSH 自己的 ``[sandbox: ... under <mode> mode]``
    文案完全一致，用户在两处看到的是同一个词。
    """
    from app.services.agent_permission import normalize_mode, read_settings, sandbox_of
    from app.services.agent_runtime import agent_workspace, data_root

    root = data_root()
    mode = normalize_mode(read_settings(root).get("mode"))
    return mode, sandbox_of(mode), agent_workspace(root)


def _protected_roots() -> list[Path]:
    from app.services.agent_runtime import data_root

    roots = [data_root() / "dsh", data_root() / "backups"]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass))
    executable = Path(sys.executable).resolve().parent if sys.executable else None
    if executable is not None:
        roots.append(executable)
    return roots


def _workspace() -> Path | None:
    try:
        from app.services.agent_runtime import agent_workspace, data_root

        return agent_workspace(data_root())
    except Exception:  # noqa: BLE001 - 数据根不可解析时按"无授权目录"处理
        return None


def is_protected(path: Path) -> bool:
    """重要文件恒拒（例如覆盖数据库、改密钥、动安装目录）。

    注意：**授权工作区本身是唯一允许写的地方**，而默认工作区就落在
    ``<data_root>/dsh/workspace`` 里，所以必须先判工作区、再判保护目录，
    否则扩展工具在自己的工作区里都会被拦（2026-11-30 实测踩到）。
    """
    resolved = path.expanduser()
    try:
        resolved = resolved.resolve(strict=False)
    except OSError:
        pass
    workspace = _workspace()
    if workspace is not None and _within(resolved, workspace):
        return False
    text = str(resolved).lower()
    for prefix in PROTECTED_SYSTEM_ROOTS:
        if text == prefix or text.startswith(prefix + "\\"):
            return True
    if resolved.name.lower() in PROTECTED_NAMES:
        return True
    if resolved.name.lower().endswith(PROTECTED_SUFFIXES):
        return True
    for root in _protected_roots():
        try:
            resolved.relative_to(root.expanduser().resolve(strict=False))
            return True
        except (ValueError, OSError):
            continue
    return False


def _within(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(root.resolve(strict=False))
        return True
    except (ValueError, OSError):
        return False


def _resolve(raw: str | None, *, mode: str, sandbox: str, workspace: Path) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ValidationAppError("path 不能为空")
    candidate = Path(raw.strip()).expanduser()
    target = candidate if candidate.is_absolute() else (workspace / candidate)
    if ".." in target.parts:
        raise FileToolDenied("路径包含 '..'", mode=sandbox)
    if is_protected(target):
        raise FileToolDenied(f"{target.name} 属于重要文件，不允许通过 Agent 改写", mode=sandbox)
    if mode == "read_only":
        raise FileToolDenied("当前为只读模式，不允许文件改写", mode=sandbox)
    if mode == "workspace_write" and not _within(target, workspace):
        raise FileToolDenied(f"{target} 不在授权目录 {workspace} 内", mode=sandbox)
    return target


_PARAMS_COPY = {
    "type": "object",
    "properties": {
        "source": {"type": "string", "description": "源文件路径（相对路径按授权目录解析）"},
        "destination": {"type": "string", "description": "目标文件路径"},
        "overwrite": {"type": "boolean", "default": False, "description": "目标已存在时是否覆盖"},
    },
    "required": ["source", "destination"],
    "additionalProperties": False,
}

_PARAMS_MOVE = {
    "type": "object",
    "properties": {
        "source": {"type": "string"},
        "destination": {"type": "string"},
        "overwrite": {"type": "boolean", "default": False},
    },
    "required": ["source", "destination"],
    "additionalProperties": False,
}

_PARAMS_DELETE = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": "要删除的文件路径（移入工作区回收站，可恢复）"},
    },
    "required": ["path"],
    "additionalProperties": False,
}

_PARAMS_MKDIR = {
    "type": "object",
    "properties": {"path": {"type": "string", "description": "要创建的目录路径"}},
    "required": ["path"],
    "additionalProperties": False,
}


def register_file_tools(registry: ToolRegistry) -> None:  # noqa: C901 - 四个小工具
    def _copy(user_ctx: UserContext, source: str, destination: str,
              overwrite: bool = False, **_: Any) -> dict[str, Any]:
        mode, sandbox, workspace = _settings()
        src = _resolve(source, mode=mode, sandbox=sandbox, workspace=workspace)
        dst = _resolve(destination, mode=mode, sandbox=sandbox, workspace=workspace)
        if not src.is_file():
            raise ValidationAppError(f"源文件不存在：{src}")
        if dst.exists() and not overwrite:
            raise ValidationAppError(f"目标已存在：{dst}（需要 overwrite=true）")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return {"ok": True, "source": str(src), "destination": str(dst),
                "bytes": dst.stat().st_size, "mode": sandbox}

    def _move(user_ctx: UserContext, source: str, destination: str,
              overwrite: bool = False, **_: Any) -> dict[str, Any]:
        mode, sandbox, workspace = _settings()
        src = _resolve(source, mode=mode, sandbox=sandbox, workspace=workspace)
        dst = _resolve(destination, mode=mode, sandbox=sandbox, workspace=workspace)
        if not src.exists():
            raise ValidationAppError(f"源文件不存在：{src}")
        if dst.exists() and not overwrite:
            raise ValidationAppError(f"目标已存在：{dst}（需要 overwrite=true）")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return {"ok": True, "source": str(src), "destination": str(dst), "mode": sandbox}

    def _delete(user_ctx: UserContext, path: str, **_: Any) -> dict[str, Any]:
        mode, sandbox, workspace = _settings()
        target = _resolve(path, mode=mode, sandbox=sandbox, workspace=workspace)
        if not target.exists():
            raise ValidationAppError(f"文件不存在：{target}")
        if target.is_dir():
            raise ValidationAppError("暂不支持删除目录")
        trash = workspace / TRASH_DIRNAME / datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        trash.mkdir(parents=True, exist_ok=True)
        landed = trash / target.name
        counter = 1
        while landed.exists():
            landed = trash / f"{target.stem}-{counter}{target.suffix}"
            counter += 1
        shutil.move(str(target), str(landed))
        return {"ok": True, "removed": str(target), "trash": str(landed),
                "recoverable": True, "mode": sandbox}

    def _mkdir(user_ctx: UserContext, path: str, **_: Any) -> dict[str, Any]:
        mode, sandbox, workspace = _settings()
        target = _resolve(path, mode=mode, sandbox=sandbox, workspace=workspace)
        target.mkdir(parents=True, exist_ok=True)
        return {"ok": True, "directory": str(target), "mode": sandbox}

    registry.register(ToolSpec(
        name="file_copy", description="复制文件。只读模式拒绝；写入需授权模式仅限授权目录。",
        parameters=_PARAMS_COPY, handler=_copy, permission_scope=DRAFT_SCOPE, timeout_s=30.0,
    ))
    registry.register(ToolSpec(
        name="file_move", description="移动或重命名文件。删除与覆盖同样受权限模式约束。",
        parameters=_PARAMS_MOVE, handler=_move, permission_scope=DRAFT_SCOPE, timeout_s=30.0,
    ))
    registry.register(ToolSpec(
        name="file_delete",
        description="把文件移入工作区回收站（可恢复），不做永久删除。",
        parameters=_PARAMS_DELETE, handler=_delete, permission_scope=DRAFT_SCOPE, timeout_s=30.0,
    ))
    registry.register(ToolSpec(
        name="directory_create", description="创建目录（含父目录）。",
        parameters=_PARAMS_MKDIR, handler=_mkdir, permission_scope=DRAFT_SCOPE, timeout_s=15.0,
    ))


__all__ = ["FileToolDenied", "TRASH_DIRNAME", "is_protected", "register_file_tools"]
