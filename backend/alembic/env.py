from __future__ import annotations

import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402
from app.core.sqlite_guard import (  # noqa: E402
    SqliteGuardError,
    ensure_data_dirs,
    full_validate,
    get_expected_head,
    inspect_database,
    is_sqlite_url,
    light_validate,
    resolve_sqlite_path,
    run_probe,
)
from app.core.sqlite_migration_lock import MigrationLock  # noqa: E402
from app.models import Base  # noqa: E402

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

settings = get_settings()
# ConfigParser 使用 % 插值；SQLAlchemy URL 的百分号编码必须先转义。
config.set_main_option("sqlalchemy.url", str(settings.DATABASE_URL).replace("%", "%%"))
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


#: 仅在 SQLite 存在的局部唯一索引（同一数据源最多一条 running 任务）。
#: MySQL 侧没有该索引（由 FOR UPDATE 保证），autogenerate 时需忽略，避免误判为"多余索引"。
_SQLITE_ONLY_INDEXES = {"uk_job_running", "uk_activity_primary"}


def include_object(obj, name, type_, reflected, compare_to) -> bool:
    if type_ == "index" and name in _SQLITE_ONLY_INDEXES:
        return False
    return True


def _lock_attribute(name: str) -> bool:
    return bool(config.attributes.get(name, False))


def _cli_command() -> tuple[str, str | None]:
    options = config.cmd_opts
    cmd = getattr(options, "cmd", None)
    if not isinstance(cmd, tuple) or len(cmd) != 3:
        return "", None
    return getattr(cmd[0], "__name__", ""), getattr(options, "revision", None)


def _prepare_cli_sqlite() -> tuple[Path, str]:
    """独立 CLI 迁移前的 SQLite 前置把门；只有通过才允许 Alembic 连接并写入。"""
    database_url = settings.DATABASE_URL
    if not database_url or not is_sqlite_url(database_url):
        raise SqliteGuardError("NOT_SQLITE", "SQLite 前置检查收到非 SQLite URL")
    path = resolve_sqlite_path(database_url)
    head = get_expected_head()
    ensure_data_dirs(path, settings.sqlite_data_root)
    state = inspect_database(path, head)
    if state.kind == "HEAD":
        light_validate(path, head)
        return path, head
    if state.kind not in {"ABSENT", "EMPTY_FILE", "EMPTY_DB", "NEEDS_UPGRADE"}:
        raise SqliteGuardError(state.code, state.detail or state.kind, path=path, state=state.kind)

    probe = run_probe(path)
    if not probe.ok:
        raise SqliteGuardError(probe.code, probe.message, path=path, state=state.kind)
    config.attributes["runnerdata_preflight_done"] = True
    return path, head


def _run_online_migrations(*, capture_target: bool = False) -> set[str]:
    target_revisions: set[str] = set()

    def record_target(*, heads: set[str], **_kwargs) -> None:
        nonlocal target_revisions
        # Alembic 已解析相对目标（如 downgrade -1），记录最后一步写入的版本。
        target_revisions = heads

    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        is_sqlite = connection.dialect.name == "sqlite"
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            # SQLite 不支持大多数 ALTER；batch 模式用"建新表→搬数据→改名"实现。
            render_as_batch=is_sqlite,
            include_object=include_object,
            on_version_apply=record_target if capture_target else None,
        )
        with context.begin_transaction():
            if capture_target:
                # 没有迁移步骤时，以连接上的当前版本为目标。
                target_revisions = set(context.get_context().get_current_heads())
            context.run_migrations()
    return target_revisions


def run_migrations_online() -> None:
    database_url = settings.DATABASE_URL
    if not database_url or not is_sqlite_url(database_url):
        _run_online_migrations()
        return

    path = resolve_sqlite_path(database_url)
    if _lock_attribute("runnerdata_migration_lock_held"):
        if not _lock_attribute("runnerdata_preflight_done"):
            raise SqliteGuardError("MIGRATION_PREFLIGHT_MISSING", "lifespan 调用 Alembic 时缺少前置探针")
        # lifespan 持锁调用时由 lifespan 在 env.py 返回后做全量验证。
        _run_online_migrations()
        return

    # 独立 CLI：自己取锁、前置探针、迁移、后置完整验证；锁必须覆盖全部阶段。
    config.attributes.setdefault("runnerdata_validate_after", True)
    command, requested_revision = _cli_command()
    validate_after = command in {"upgrade", "downgrade"} and _lock_attribute("runnerdata_validate_after")
    ensure_data_dirs(path, settings.sqlite_data_root)
    with MigrationLock(path.parent):
        _, head = _prepare_cli_sqlite()
        target_revisions = _run_online_migrations(capture_target=validate_after)
        if validate_after:
            if len(target_revisions) > 1:
                raise SqliteGuardError(
                    "VERSION_INVALID", f"迁移产生多个版本: {sorted(target_revisions)}", path=path
                )
            if command == "upgrade" and requested_revision in {"head", "heads"}:
                target_revision = head
            else:
                target_revision = next(iter(target_revisions), "base")
            full_validate(path, target_revision)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
