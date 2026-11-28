"""Phase 0 备份/校验/恢复命令行（只操作 SQLite，不迁移、不改 ORM）。

用法（在 backend 目录执行）：
    python scripts/backup_db.py create                # 备份当前配置的库（正式库需 --confirm-formal）
    python scripts/backup_db.py create --db <path> --out <dir> --label manual
    python scripts/backup_db.py verify --file <backup.db>
    python scripts/backup_db.py restore --file <backup.db> --to <new_path.db>
    python scripts/backup_db.py list [--dir <backup_dir>]

设计要点：
- 对正式库执行实际备份前必须显式 `--confirm-formal`（负责人确认后），否则只打印待确认信息并退出码 2；
- 恢复默认拒绝覆盖当前正式库与任何已存在文件（`--allow-existing` 仅隔离演练使用）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent
sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy.engine import make_url  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.services.backup_service import (  # noqa: E402
    BackupError,
    FormalDbConfirmationRequired,
    create_backup,
    list_backups,
    restore_backup,
    verify_backup,
)


def _sqlite_config_path() -> Path | None:
    """当前配置里如果是 SQLite，返回其路径；MySQL 配置返回 None（不猜测）。"""
    url = make_url(get_settings().DATABASE_URL or "")
    if url.get_backend_name() != "sqlite" or not url.database:
        return None
    return Path(url.database)


def _default_db_path() -> Path:
    path = _sqlite_config_path()
    if path is None:
        raise SystemExit(
            "当前 DATABASE_URL 不是 SQLite 文件库（已知 .env 指向 MySQL 3307，属待决策项）；"
            "请显式传 --db <绝对路径>"
        )
    return path


def _formal_candidates() -> set[Path]:
    """正式库候选路径：配置中的 SQLite 路径 + 默认 %LOCALAPPDATA%\\RunnerData\\data\\runnerdata.db。"""
    candidates: set[Path] = set()
    configured = _sqlite_config_path()
    if configured is not None:
        candidates.add(configured.resolve())
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.add((Path(local_app_data) / "RunnerData" / "data" / "runnerdata.db").resolve())
    return candidates


def _default_backup_dir(db_path: Path) -> Path:
    data_root = get_settings().sqlite_data_root
    if data_root is not None:
        return Path(data_root) / "backups"
    # 配置不是 SQLite 时（如 .env 指向 MySQL）按正式库约定：<数据根>/backups，而不是 data/backups。
    if db_path.parent.name.lower() == "data":
        return db_path.parent.parent / "backups"
    return db_path.parent / "backups"


def _print(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _cmd_create(args: argparse.Namespace) -> int:
    db_path = Path(args.db).resolve() if args.db else _default_db_path()
    out = Path(args.out).resolve() if args.out else _default_backup_dir(db_path)
    is_formal = db_path in _formal_candidates()
    if is_formal and not args.confirm_formal:
        payload = {
            "status": "confirmation_required",
            "source_db": str(db_path),
            "size_bytes": db_path.stat().st_size if db_path.exists() else None,
            "backup_dir": str(out),
            "hint": "请先向负责人报告上述路径/大小/目标目录，确认后加 --confirm-formal 再执行",
        }
        _print(payload)
        return 2
    try:
        result = create_backup(
            db_path,
            out,
            label=args.label,
            confirm_formal=args.confirm_formal,
            formal_db_path=db_path if is_formal else None,
        )
    except FormalDbConfirmationRequired as exc:
        _print({"status": "confirmation_required", **exc.detail})
        return 2
    except BackupError as exc:
        _print({"status": "failed", "code": exc.code, "message": str(exc), "detail": exc.detail})
        return 1
    _print({"status": "ok", **result.as_dict()})
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    try:
        report = verify_backup(Path(args.file), expected_sha256=args.sha256)
    except BackupError as exc:
        _print({"status": "failed", "code": exc.code, "message": str(exc)})
        return 1
    _print({"status": "ok" if report.ok else "failed", **report.as_dict()})
    return 0 if report.ok else 1


def _active_guard_path() -> Path | None:
    """恢复时的"禁止覆盖"路径：优先配置的 SQLite 路径，否则用默认正式库路径。"""
    configured = _sqlite_config_path()
    if configured is not None:
        return configured
    local_app_data = os.environ.get("LOCALAPPDATA")
    return Path(local_app_data) / "RunnerData" / "data" / "runnerdata.db" if local_app_data else None


def _cmd_restore(args: argparse.Namespace) -> int:
    try:
        result = restore_backup(
            Path(args.file),
            Path(args.to),
            active_db_path=_active_guard_path(),
            allow_existing_target=args.allow_existing,
            expected_sha256=args.sha256,
        )
    except BackupError as exc:
        _print({"status": "failed", "code": exc.code, "message": str(exc), "detail": exc.detail})
        return 1
    _print({"status": "ok", **result.as_dict()})
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    if args.dir:
        directory = Path(args.dir).resolve()
    else:
        db_path = _sqlite_config_path() or _active_guard_path()
        if db_path is None:
            raise SystemExit("无法确定备份目录；请传 --dir")
        directory = _default_backup_dir(db_path)
    _print({"status": "ok", "dir": str(directory), "items": list_backups(directory)})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="RunnerData SQLite 备份/校验/恢复（Phase 0）")
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create", help="生成一致性备份并落清单")
    create.add_argument("--db", help="源数据库路径（默认取当前 DATABASE_URL）")
    create.add_argument("--out", help="备份目录（默认 <数据根>/backups）")
    create.add_argument("--label", help="文件名附加标签，如 manual / pre-migration")
    create.add_argument("--confirm-formal", action="store_true", help="确认对正式库执行实际备份")
    create.set_defaults(func=_cmd_create)

    verify = sub.add_parser("verify", help="校验备份（sha256/完整性/外键/版本/行数）")
    verify.add_argument("--file", required=True, help="备份文件路径")
    verify.add_argument("--sha256", help="期望的 sha256（默认取同名 .json 清单）")
    verify.set_defaults(func=_cmd_verify)

    restore = sub.add_parser("restore", help="恢复到新路径（拒绝覆盖正式库）")
    restore.add_argument("--file", required=True, help="备份文件路径")
    restore.add_argument("--to", required=True, help="恢复目标路径（必须是新文件）")
    restore.add_argument("--sha256", help="期望的 sha256（默认取同名 .json 清单）")
    restore.add_argument("--allow-existing", action="store_true", help="允许覆盖已存在目标（仅隔离演练）")
    restore.set_defaults(func=_cmd_restore)

    listing = sub.add_parser("list", help="列出备份目录内容")
    listing.add_argument("--dir", help="备份目录（默认 <数据根>/backups）")
    listing.set_defaults(func=_cmd_list)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
