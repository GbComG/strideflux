"""SQLite 启动门禁、状态识别、目录探针、迁移后结构验证。

所有 SQLite 检查均以用户当前身份运行；本模块不创建 ACL、不连接 MySQL、
不读取 .env、不执行 downgrade，也不修改业务数据库以外的仓库文件。
"""

from __future__ import annotations

import os
import re
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import sqlite
from sqlalchemy.engine import make_url

from app.core.logging import get_logger
from app.core.sqlite_migration_lock import MigrationLock

if TYPE_CHECKING:
    from app.core.config import Settings

logger = get_logger("runnerdata.sqlite_guard")

BACKEND_DIR = Path(__file__).resolve().parents[2]
ALEMBIC_INI = BACKEND_DIR / "alembic.ini"
ALEMBIC_DIR = BACKEND_DIR / "alembic"

BUSINESS_TABLES: frozenset[str] = frozenset(
    {
        "imported_files",
        "users",
        "activities",
        "agent_conversations",
        "data_sources",
        "user_profiles",
        "user_settings",
        "activity_laps",
        "activity_sources",
        "activity_streams",
        "agent_messages",
        "sync_jobs",
        "agent_tool_calls",
        "sync_events",
    }
)
_INITIAL_REVISION = "32787f496365"
_AGENT_REVISION = "0004_agent_conversations"
_MEMORY_REVISION = "0005_agent_training_memory"
_PLAN_REVISION = "0006_agent_training_plans"
_MATCH_REVISION = "0007_plan_activity_matches"
_BUDGET_REVISION = "0008_agent_usage_budget"
_MODEL_PROFILES_REVISION = "0009_model_profiles"
_MODEL_ROUTES_REVISION = "0010_model_routes"
_MODEL_PRICING_REVISION = "0011_model_pricing"
_CURRENCY_REVISION = "0012_agent_currencies"
_MODEL_REVISIONS = {_MODEL_PROFILES_REVISION, _MODEL_ROUTES_REVISION, _MODEL_PRICING_REVISION, _CURRENCY_REVISION}
_ROUTE_REVISIONS = {_MODEL_ROUTES_REVISION, _MODEL_PRICING_REVISION, _CURRENCY_REVISION}
_BUDGET_REVISIONS = {_BUDGET_REVISION, *_MODEL_REVISIONS}
_BUDGET_TABLES = {"agent_usage", "agent_budget_counters"}
_PLAN_TABLES = frozenset({
    "training_plans", "training_plan_weeks", "training_plan_sessions",
    "agent_action_confirmations", "agent_action_events",
})
_MEMORY_TABLES = {
    "training_profile_facts": "tpf",
    "training_goals": "tg",
    "training_reviews": "tr",
}
_CORE_TABLES = BUSINESS_TABLES | {"vendor_metrics", "computed_metrics", "metric_definitions", "daily_health"}
EXPECTED_TABLES_BY_REVISION: dict[str, frozenset[str]] = {
    _INITIAL_REVISION: BUSINESS_TABLES,
    "0002_file_user_fk": BUSINESS_TABLES,
    "0003_phase1_core_schema": _CORE_TABLES,
    _AGENT_REVISION: _CORE_TABLES,
    _MEMORY_REVISION: _CORE_TABLES | frozenset(_MEMORY_TABLES),
    _PLAN_REVISION: _CORE_TABLES | frozenset(_MEMORY_TABLES) | _PLAN_TABLES,
    _MATCH_REVISION: _CORE_TABLES | frozenset(_MEMORY_TABLES) | _PLAN_TABLES,
    _BUDGET_REVISION: _CORE_TABLES | frozenset(_MEMORY_TABLES) | _PLAN_TABLES | _BUDGET_TABLES,
}
for revision in _MODEL_REVISIONS:
    EXPECTED_TABLES_BY_REVISION[revision] = EXPECTED_TABLES_BY_REVISION[_BUDGET_REVISION] | {"model_profiles", "model_routes"}
_VERSION_TABLE = "alembic_version"


@dataclass(frozen=True)
class IndexExpectation:
    name: str
    table: str
    columns: tuple[str, ...]
    unique: bool
    partial: bool
    where: str | None


IDX_FILE_USER = IndexExpectation(
    name="idx_file_user",
    table="imported_files",
    columns=("user_id", "created_at"),
    unique=False,
    partial=False,
    where=None,
)
UK_JOB_RUNNING = IndexExpectation(
    name="uk_job_running",
    table="sync_jobs",
    columns=("data_source_id",),
    unique=True,
    partial=True,
    where="status = 'running'",
)
# 0003 新增：同一活动至多一条主来源（仅 SQLite 的部分唯一索引，MySQL 不建）。
UK_ACTIVITY_PRIMARY = IndexExpectation(
    name="uk_activity_primary",
    table="activity_sources",
    columns=("activity_id",),
    unique=True,
    partial=True,
    where="is_primary = 1",
)
# 0003 新增：vendor_metrics 的两条普通索引（列顺序与 0003 迁移、实体库一致）。
IDX_VM_USER_CODE_TIME = IndexExpectation(
    name="idx_vm_user_code_time",
    table="vendor_metrics",
    columns=("user_id", "metric_code", "measured_at"),
    unique=False,
    partial=False,
    where=None,
)
IDX_VM_USER_SOURCE_DATE = IndexExpectation(
    name="idx_vm_user_source_date",
    table="vendor_metrics",
    columns=("user_id", "source_type", "local_date"),
    unique=False,
    partial=False,
    where=None,
)

_CORE_INDEXES = (IDX_FILE_USER, UK_JOB_RUNNING, UK_ACTIVITY_PRIMARY, IDX_VM_USER_CODE_TIME, IDX_VM_USER_SOURCE_DATE)

_AGENT_INDEXES = (
    *_CORE_INDEXES,
    IndexExpectation("idx_agent_msg_page", "agent_messages", ("conversation_id", "id"), False, False, None),
    IndexExpectation(
        "ux_agent_msg_request", "agent_messages", ("conversation_id", "request_key", "role"), True, False, None,
    ),
)
_MEMORY_INDEXES = tuple(
    IndexExpectation(name, table, keys, unique, False, None)
    for table, prefix in _MEMORY_TABLES.items()
    for name, keys, unique in (
        (f"ux_{prefix}_version", ("user_id", "memory_key", "version"), True),
        (f"ux_{prefix}_active", ("user_id", "memory_key", "active_slot"), True),
        (f"idx_{prefix}_status", ("user_id", "status", "id"), False),
    )
)

#: 门禁管理的「版本化索引期望集合」，按 revision 分档；不是数据库全部物理索引。
#: 旧档不得因新 migration 新增索引而放松，也不得被新索引打穿（0002 库不要求 0003 索引）。
EXPECTED_INDEXES_BY_REVISION: dict[str, tuple[IndexExpectation, ...]] = {
    _INITIAL_REVISION: (IDX_FILE_USER,),
    "0002_file_user_fk": (IDX_FILE_USER, UK_JOB_RUNNING),
    "0003_phase1_core_schema": _CORE_INDEXES,
    _AGENT_REVISION: _AGENT_INDEXES,
    _MEMORY_REVISION: (*_AGENT_INDEXES, *_MEMORY_INDEXES),
    _PLAN_REVISION: (
        *_AGENT_INDEXES, *_MEMORY_INDEXES,
        IndexExpectation("ux_tp_owner_id", "training_plans", ("user_id", "id"), True, False, None),
        IndexExpectation("ux_tp_request", "training_plans", ("user_id", "request_key"), True, False, None),
        IndexExpectation("ux_tp_version", "training_plans", ("user_id", "plan_group_key", "version"), True, False, None),
        IndexExpectation("ux_tpw_index", "training_plan_weeks", ("user_id", "plan_id", "week_index"), True, False, None),
        IndexExpectation("ux_tpw_owner_id", "training_plan_weeks", ("user_id", "id"), True, False, None),
        IndexExpectation("ux_tps_index", "training_plan_sessions", ("user_id", "week_id", "session_index"), True, False, None),
        IndexExpectation("ux_aac_digest", "agent_action_confirmations", ("user_id", "token_sha256"), True, False, None),
        IndexExpectation("idx_aac_expiry", "agent_action_confirmations", ("expires_at",), False, False, None),
        IndexExpectation("ux_aae_confirmation", "agent_action_events", ("confirmation_id",), True, False, None),
    ),
}

EXPECTED_INDEXES_BY_REVISION[_MATCH_REVISION] = (
    *EXPECTED_INDEXES_BY_REVISION[_PLAN_REVISION],
    IndexExpectation("ux_tps_activity", "training_plan_sessions", ("matched_activity_id",), True, False, None),
)


@dataclass(frozen=True)
class DatabaseState:
    kind: str
    path: Path
    code: str
    version: str | None = None
    head: str | None = None
    tables: tuple[str, ...] = ()
    detail: str = ""

    @property
    def migration_needed(self) -> bool:
        return self.kind in {"ABSENT", "EMPTY_FILE", "EMPTY_DB", "NEEDS_UPGRADE"}

    @property
    def fail_closed(self) -> bool:
        return self.kind not in {"HEAD", "ABSENT", "EMPTY_FILE", "EMPTY_DB", "NEEDS_UPGRADE"}


@dataclass
class ProbeResult:
    ok: bool
    code: str
    stage: str
    path: Path
    temp_path: Path | None = None
    message: str = ""
    journal_mode: str | None = None
    bytes: int | None = None
    cleanup_ok: bool = True


class SqliteGuardError(RuntimeError):
    """启动门禁/迁移保护错误；code 为稳定错误码。"""

    def __init__(self, code: str, message: str, *, path: Path | None = None, state: str | None = None) -> None:
        self.code = code
        self.path = path
        self.state = state
        detail = f"{message} [code={code}, state={state}, path={path}]"
        super().__init__(detail)


def is_sqlite_url(database_url: str | None) -> bool:
    if not database_url:
        return False
    return make_url(database_url).get_backend_name() == "sqlite"


def resolve_sqlite_path(database_url: str) -> Path:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite":
        raise SqliteGuardError("NOT_SQLITE", "当前 DATABASE_URL 不是 SQLite")
    if not url.database or url.database == ":memory:":
        raise SqliteGuardError("INVALID_SQLITE_PATH", "SQLite 数据库必须指向绝对文件路径")
    path = Path(url.database)
    if not path.is_absolute():
        raise SqliteGuardError("INVALID_SQLITE_PATH", "SQLite 数据库路径必须是绝对路径")
    return path


def _connect_readonly(path: Path) -> sqlite3.Connection:
    # as_uri() 生成 file:///C:/...，百分号编码安全；mode=ro 禁止意外写入。
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=30)


def _table_names(connection: sqlite3.Connection) -> list[str]:
    return [
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name"
        )
    ]


def _script_directory() -> ScriptDirectory:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(ALEMBIC_DIR))
    return ScriptDirectory.from_config(cfg)


def get_expected_head() -> str:
    head = _script_directory().get_current_head()
    if not head:
        raise SqliteGuardError("MIGRATION_HEAD_UNAVAILABLE", "无法从 Alembic 读取当前 head")
    return head


def _known_revisions(script: ScriptDirectory) -> set[str]:
    return {revision.revision for revision in script.walk_revisions()}


def _tables_for_revision(revision: str) -> frozenset[str] | None:
    expected = EXPECTED_TABLES_BY_REVISION.get(revision)
    if expected is not None and revision in _known_revisions(_script_directory()):
        return expected
    return None


def _indexes_for_revision(revision: str) -> tuple[IndexExpectation, ...] | None:
    """按 revision 取索引期望档；缺失时返回 None，由调用方 fail-closed。"""
    expected = EXPECTED_INDEXES_BY_REVISION.get(revision)
    if revision in _BUDGET_REVISIONS:
        schema = _script_directory().get_revision(_BUDGET_REVISION).module
        expected = (*EXPECTED_INDEXES_BY_REVISION[_MATCH_REVISION], *(
            IndexExpectation(name, table, columns, unique, False, None)
            for name, table, columns, unique in schema.INDEXES
        ))
        if revision in _ROUTE_REVISIONS:
            routes = _script_directory().get_revision(_MODEL_ROUTES_REVISION).module
            expected += tuple(
                IndexExpectation(name, table, columns, unique, False, None)
                for name, table, columns, unique in routes.INDEXES
            )
    if expected is not None and revision in _known_revisions(_script_directory()):
        return expected
    return None


def _has_sidecar(path: Path) -> bool:
    for suffix in ("-journal", "-wal", "-shm"):
        if path.with_name(path.name + suffix).exists():
            return True
    return False


def _validate_revision_columns(connection: sqlite3.Connection, revision: str, path: Path) -> None:
    if revision not in {_AGENT_REVISION, _MEMORY_REVISION, _PLAN_REVISION, _MATCH_REVISION, *_BUDGET_REVISIONS}:
        return
    migration = _script_directory().get_revision(_AGENT_REVISION)
    if migration is None:
        raise SqliteGuardError("UNKNOWN_VERSION", "缺少 Agent B 迁移契约", path=path, state="HEAD_BAD")
    dialect = sqlite.dialect()
    columns_by_table = {}
    for table, expected in migration.module.agent_columns():
        if table not in columns_by_table:
            columns_by_table[table] = {
                row[1]: row for row in connection.execute("SELECT * FROM pragma_table_xinfo(?)", (table,))
            }
        qualified_name = f"{table}.{expected.name}"
        found = columns_by_table[table].get(expected.name)
        if found is None:
            raise SqliteGuardError("COLUMN_MISSING", f"缺少字段 {qualified_name}", path=path, state="HEAD_BAD")
        _, _, actual_type, not_null, default, primary_key, hidden = found
        expected_type = expected.type.compile(dialect=dialect).upper()
        actual_type = re.sub(r"\s+", "", actual_type).upper()
        if (
            actual_type != expected_type or bool(not_null) == expected.nullable
            or default is not None or primary_key or hidden
        ):
            raise SqliteGuardError(
                "COLUMN_SHAPE_MISMATCH",
                f"字段 {qualified_name} 结构不符，期望 {expected_type} NULL、无默认值、普通列，"
                f"实际 type={actual_type!r} not_null={not_null} default={default!r} pk={primary_key} hidden={hidden}",
                path=path,
                state="HEAD_BAD",
            )


    if revision in {_MEMORY_REVISION, _PLAN_REVISION, _MATCH_REVISION, *_BUDGET_REVISIONS}:
        _validate_memory_structure(connection, path)
    if revision in {_PLAN_REVISION, _MATCH_REVISION, *_BUDGET_REVISIONS}:
        _validate_plan_structure(connection, path, with_matches=revision != _PLAN_REVISION)
    if revision in _BUDGET_REVISIONS:
        schema = _script_directory().get_revision(_BUDGET_REVISION).module
        columns = schema.SQLITE_COLUMNS.copy()
        if revision in _ROUTE_REVISIONS:
            routes = _script_directory().get_revision(_MODEL_ROUTES_REVISION).module
            columns["agent_usage"] += routes.SQLITE_COLUMNS
        if revision in {_MODEL_PRICING_REVISION, _CURRENCY_REVISION}:
            pricing = _script_directory().get_revision(_MODEL_PRICING_REVISION).module
            columns["agent_usage"] += pricing.SQLITE_COLUMNS
        if revision == _CURRENCY_REVISION:
            columns["agent_budget_counters"] += (("budget_currency", "VARCHAR(3)", True, False),)
            columns["agent_usage"] += (
                ("budget_currency", "VARCHAR(3)", True, False),
                ("display_currency", "VARCHAR(3)", False, False),
                ("cost_display_units", "BIGINT", False, False),
            )
            column = connection.execute(
                "SELECT type, [notnull] FROM pragma_table_xinfo('user_settings') WHERE name='agent_currency_json'"
            ).fetchone()
            if column is None or tuple(column) != ("JSON", 0):
                raise SqliteGuardError("COLUMN_SHAPE_MISMATCH", "user_settings.agent_currency_json 缺失或类型异常",
                                       path=path, state="HEAD_BAD")
        _validate_table_shapes(connection, path, columns, schema.FOREIGN_KEYS)
    if revision in _MODEL_REVISIONS:
        schema = _script_directory().get_revision(_MODEL_PROFILES_REVISION).module
        _validate_table_shapes(connection, path, schema.SQLITE_COLUMNS, schema.FOREIGN_KEYS)
        for table, expectations in {
            "model_profiles": {("user_id", "name"), ("user_id", "id")},
            "model_routes": {("user_id", "scope", "agent_key", "task_key")},
        }.items():
            unique_keys = {
                tuple(column[2] for column in connection.execute("SELECT * FROM pragma_index_info(?)", (index[1],)))
                for index in connection.execute("SELECT * FROM pragma_index_list(?)", (table,))
                if index[2] and not index[4]
            }
            if not expectations <= unique_keys:
                raise SqliteGuardError("INDEX_MISSING", f"{table} 唯一约束缺失", path=path, state="HEAD_BAD")


def _validate_plan_structure(connection: sqlite3.Connection, path: Path, *, with_matches: bool) -> None:
    migration = _script_directory().get_revision(_PLAN_REVISION)
    if migration is None:
        raise SqliteGuardError("UNKNOWN_VERSION", "缺少 Agent D 迁移契约", path=path, state="HEAD_BAD")
    match_schema = _script_directory().get_revision(_MATCH_REVISION).module if with_matches else None
    columns_by_table = migration.module.SQLITE_COLUMNS.copy()
    keys_by_table = migration.module.FOREIGN_KEYS.copy()
    if match_schema is not None:
        for table, columns in match_schema.SQLITE_COLUMNS.items():
            columns_by_table[table] += columns
        for table, keys in match_schema.FOREIGN_KEYS.items():
            keys_by_table[table] = tuple(sorted(keys_by_table[table] + keys))
    _validate_table_shapes(connection, path, columns_by_table, keys_by_table)


def _validate_table_shapes(connection: sqlite3.Connection, path: Path, columns_by_table: dict, keys_by_table: dict) -> None:
    for table, expected in columns_by_table.items():
        columns = tuple(
            (name, re.sub(r"\s+", "", storage_type).upper(), bool(required), bool(pk))
            for _, name, storage_type, required, _, pk, hidden
            in connection.execute("SELECT * FROM pragma_table_xinfo(?)", (table,))
            if not hidden
        )
        if columns != expected:
            raise SqliteGuardError("COLUMN_SHAPE_MISMATCH", f"{table} 列结构异常", path=path, state="HEAD_BAD")
        grouped = {}
        for fk_id, _seq, target, source_col, target_col, _, on_delete, _ in connection.execute(
            "SELECT * FROM pragma_foreign_key_list(?) ORDER BY id,seq", (table,),
        ):
            grouped.setdefault(fk_id, []).append((target, source_col, target_col, on_delete))
        keys = tuple(sorted(
            (tuple(row[1] for row in rows), rows[0][0], tuple(row[2] for row in rows), rows[0][3])
            for rows in grouped.values()
        ))
        if keys != keys_by_table[table]:
            raise SqliteGuardError("FK_MISSING", f"{table} 外键结构异常", path=path, state="HEAD_BAD")


def _validate_memory_structure(connection: sqlite3.Connection, path: Path) -> None:
    migration = _script_directory().get_revision(_MEMORY_REVISION)
    if migration is None:
        raise SqliteGuardError("UNKNOWN_VERSION", "缺少 Agent C 迁移契约", path=path, state="HEAD_BAD")
    dialect = sqlite.dialect()
    expected_columns = migration.module.memory_columns()
    for table, prefix in _MEMORY_TABLES.items():
        columns = {row[1]: row for row in connection.execute("SELECT * FROM pragma_table_xinfo(?)", (table,))}
        for expected in expected_columns:
            name = expected.name
            found = columns.get(name)
            if found is None:
                raise SqliteGuardError("COLUMN_MISSING", f"缺少字段 {table}.{name}", path=path, state="HEAD_BAD")
            _, _, actual_type, not_null, default, primary_key, hidden = found
            expected_type = expected.type.compile(dialect=dialect).upper()
            expected_default = "CURRENT_TIMESTAMP" if expected.server_default else None
            if (
                re.sub(r"\s+", "", actual_type).upper() != expected_type
                or bool(not_null) == expected.nullable
                or default != expected_default
                or primary_key != int(expected.primary_key)
                or hidden
            ):
                raise SqliteGuardError(
                    "COLUMN_SHAPE_MISMATCH", f"字段 {table}.{name} 结构不符",
                    path=path, state="HEAD_BAD",
                )
        table_sql = _normalize_sql(_table_sql(connection, table))
        for suffix, expression in migration.module.memory_checks():
            clause = _normalize_sql(f"CONSTRAINT ck_{table}_{suffix} CHECK ({expression})")
            if clause not in table_sql:
                raise SqliteGuardError(
                    "CHECK_MISSING", f"表 {table} 缺少或改变校验约束 {suffix}",
                    path=path, state="HEAD_BAD",
                )
        for column, target, suffix, action in (
            ("user_id", "users", "user", "CASCADE"),
            ("source_conversation_id", "agent_conversations", "conversation", "SET NULL"),
            ("source_message_id", "agent_messages", "message", "SET NULL"),
        ):
            _validate_foreign_key(
                connection, table=table, constraint_name=f"fk_{prefix}_{suffix}",
                target_table=target, from_column=column, to_column="id", on_delete=action,
            )


def inspect_database(db_path: Path, expected_head: str | None = None) -> DatabaseState:
    """只读识别数据库状态；不创建数据库、不迁移、不 stamp。"""
    path = Path(db_path)
    head = expected_head or get_expected_head()

    if not path.exists():
        if _has_sidecar(path):
            return DatabaseState(
                "ORPHAN_SIDECAR",
                path,
                "ORPHAN_SIDECAR",
                head=head,
                detail="主库文件不存在但旁存在 -journal/-wal/-shm 残留，按孤立现场拒绝",
            )
        return DatabaseState("ABSENT", path, "ABSENT", head=head)
    if path.is_dir():
        return DatabaseState("PATH_ERROR", path, "PATH_ERROR", head=head, detail="路径是目录，不是 SQLite 文件")
    try:
        size = path.stat().st_size
    except OSError as exc:
        return DatabaseState("PATH_ERROR", path, "PATH_ERROR", head=head, detail=str(exc))
    if size == 0:
        if _has_sidecar(path):
            return DatabaseState(
                "INTERRUPTED_EMPTY",
                path,
                "INTERRUPTED_EMPTY",
                head=head,
                detail="0 字节数据库旁存在 sidecar，按中断现场处理",
            )
        return DatabaseState("EMPTY_FILE", path, "EMPTY_FILE", head=head)

    try:
        connection = _connect_readonly(path)
    except sqlite3.Error as exc:
        return DatabaseState("CORRUPT", path, "CORRUPT", head=head, detail=f"无法只读打开: {exc}")

    try:
        names = _table_names(connection)
        user_tables = tuple(name for name in names if name != _VERSION_TABLE)
        if _VERSION_TABLE not in names:
            if user_tables:
                return DatabaseState(
                    "MISSING_VERSION_WITH_TABLES",
                    path,
                    "MISSING_VERSION_WITH_TABLES",
                    head=head,
                    tables=user_tables,
                    detail="存在业务/未知表但没有 alembic_version；禁止自动 stamp",
                )
            return DatabaseState("EMPTY_DB", path, "EMPTY_DB", head=head, tables=user_tables)

        rows = connection.execute(f'SELECT version_num FROM "{_VERSION_TABLE}"').fetchall()
        if len(rows) == 0 and not user_tables:
            # `alembic downgrade base` 会保留空的 alembic_version 表：这是合法的
            # “回到基线”状态，等价于空库，允许重新 upgrade（升级路径必须可回滚重来）。
            return DatabaseState("EMPTY_DB", path, "EMPTY_DB", head=head, tables=user_tables)
        if len(rows) != 1 or not rows[0][0]:
            return DatabaseState(
                "UNKNOWN_VERSION",
                path,
                "UNKNOWN_VERSION",
                head=head,
                tables=user_tables,
                detail="alembic_version 不是恰好一行有效版本",
            )
        version = str(rows[0][0])
        expected_tables = _tables_for_revision(version)
        if expected_tables is None:
            return DatabaseState(
                "UNKNOWN_VERSION",
                path,
                "UNKNOWN_VERSION",
                head=head,
                version=version,
                tables=user_tables,
                detail=f"迁移版本不在当前迁移链或缺少表集合契约: {version}",
            )

        actual_tables = set(user_tables)
        if actual_tables != expected_tables:
            kind = "HEAD_BAD" if version == head else "PARTIAL_MIGRATION"
            missing = sorted(expected_tables - actual_tables)
            extra = sorted(actual_tables - expected_tables)
            return DatabaseState(
                kind,
                path,
                kind,
                head=head,
                version=version,
                tables=user_tables,
                detail=f"版本 {version} 表集合异常 missing={missing} extra={extra}",
            )
        try:
            _validate_revision_columns(connection, version, path)
        except SqliteGuardError as exc:
            return DatabaseState("HEAD_BAD", path, exc.code, version=version, head=head,
                                 tables=user_tables, detail=str(exc))
        if version == head:
            return DatabaseState("HEAD", path, "HEAD", head=head, version=version, tables=user_tables)

        return DatabaseState(
            "NEEDS_UPGRADE",
            path,
            "NEEDS_UPGRADE",
            head=head,
            version=version,
            tables=user_tables,
            detail=f"可升级: {version} -> {head}",
        )
    except sqlite3.Error as exc:
        return DatabaseState("CORRUPT", path, "CORRUPT", head=head, detail=f"读取结构失败: {exc}")
    finally:
        connection.close()


def _ensure_dir(path: Path) -> None:
    if path.exists():
        if not path.is_dir():
            raise SqliteGuardError("PATH_ERROR", f"路径不是目录: {path}", path=path)
        return
    parent = path.parent
    if not parent.exists() or not parent.is_dir():
        raise SqliteGuardError("PARENT_MISSING", f"父目录不存在，拒绝递归创建: {parent}", path=path)
    try:
        path.mkdir(mode=0o700, exist_ok=False)
    except FileExistsError:
        if not path.is_dir():
            raise SqliteGuardError("PATH_ERROR", f"路径竞争后不是目录: {path}", path=path)
    except OSError as exc:
        raise SqliteGuardError("DIR_CREATE_FAILED", f"创建目录失败: {exc}", path=path) from exc


def ensure_data_dirs(db_path: Path, data_root: Path | None = None) -> Path:
    """以当前用户身份创建 RunnerData 自己的目录，不做 ACL/提权。"""
    path = Path(db_path)
    if not path.is_absolute():
        raise SqliteGuardError("INVALID_SQLITE_PATH", "SQLite 数据库路径必须是绝对路径", path=path)
    if data_root is None:
        parent = path.parent
        if not parent.exists():
            grandparent = parent.parent
            if grandparent.exists() and grandparent.is_dir():
                _ensure_dir(parent)
            elif grandparent.parent.exists() and grandparent.parent.is_dir():
                # 只补齐“数据根 + data”这一层（例如 explicit .../home/data/db）；
                # 不递归创建盘符根/用户主目录等不可控层级。
                _ensure_dir(grandparent)
                _ensure_dir(parent)
            else:
                raise SqliteGuardError("PARENT_MISSING", f"父目录不存在，拒绝递归创建: {grandparent.parent}", path=path)
        else:
            _ensure_dir(parent)
        return parent

    root = Path(data_root)
    if not root.is_absolute():
        raise SqliteGuardError("INVALID_DATA_ROOT", "RUNNERDATA_HOME 必须是绝对路径", path=root)
    data_dir = root / "data"
    if path.parent != data_dir:
        raise SqliteGuardError(
            "PATH_CONTRACT_MISMATCH",
            f"数据库父目录与数据根不一致: path.parent={path.parent}, expected={data_dir}",
            path=path,
        )
    _ensure_dir(root)
    _ensure_dir(data_dir)
    return data_dir


def _normalize_sql(sql: str) -> str:
    normalized = re.sub(r"\s+", " ", sql.strip().lower())
    normalized = normalized.replace('"', "'")
    return normalized


def _index_where_sql(sql: str) -> str | None:
    normalized = _normalize_sql(sql)
    padded = f" {normalized} "
    if " where " not in padded:
        return None
    return normalized.split(" where ", 1)[1].strip().rstrip(";")


def _validate_index(connection: sqlite3.Connection, expectation: IndexExpectation) -> None:
    rows = list(connection.execute(f'PRAGMA index_list("{expectation.table}")'))
    matching = [row for row in rows if str(row[1]) == expectation.name]
    if not matching:
        raise SqliteGuardError(
            "INDEX_MISSING",
            f"缺少索引 {expectation.name} on {expectation.table}",
            state="HEAD_BAD",
        )
    row = matching[0]
    unique = int(row[2]) == 1
    origin = str(row[3])
    partial = int(row[4]) == 1
    if unique != expectation.unique or origin != "c" or partial != expectation.partial:
        raise SqliteGuardError(
            "INDEX_FLAGS_MISMATCH",
            f"索引 {expectation.name} 属性不符 unique={unique} origin={origin} partial={partial}",
            state="HEAD_BAD",
        )

    columns = tuple(str(col_row[2]) for col_row in connection.execute(f'PRAGMA index_info("{expectation.name}")'))
    if columns != expectation.columns:
        raise SqliteGuardError(
            "INDEX_COLUMNS_MISMATCH",
            f"索引 {expectation.name} 列不符: {columns} != {expectation.columns}",
            state="HEAD_BAD",
        )

    sql_row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (expectation.name,)
    ).fetchone()
    if not sql_row or not sql_row[0]:
        raise SqliteGuardError("INDEX_DEFINITION_MISSING", f"索引 {expectation.name} 缺少定义 SQL", state="HEAD_BAD")
    actual_where = _index_where_sql(str(sql_row[0]))
    expected_where = _normalize_sql(expectation.where) if expectation.where else None
    if actual_where != expected_where:
        raise SqliteGuardError(
            "INDEX_WHERE_MISMATCH",
            f"索引 {expectation.name} WHERE 不符: {actual_where!r} != {expected_where!r}",
            state="HEAD_BAD",
        )


def _table_sql(connection: sqlite3.Connection, table: str) -> str:
    row = connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    if not row or not row[0]:
        raise SqliteGuardError("TABLE_DEFINITION_MISSING", f"表 {table} 缺少定义 SQL", state="HEAD_BAD")
    return str(row[0])


def _validate_foreign_key(
    connection: sqlite3.Connection,
    *,
    table: str,
    constraint_name: str,
    target_table: str,
    from_column: str,
    to_column: str,
    on_delete: str = "CASCADE",
) -> None:
    rows = list(connection.execute(f'PRAGMA foreign_key_list("{table}")'))
    matching = [
        row
        for row in rows
        if str(row[2]) == target_table and str(row[3]) == from_column and str(row[4]) == to_column
    ]
    if not matching:
        raise SqliteGuardError(
            "FOREIGN_KEY_MISSING",
            f"表 {table} 缺少外键 {constraint_name}({from_column}->{target_table}.{to_column})",
            state="HEAD_BAD",
        )
    if str(matching[0][6]).upper() != on_delete:
        raise SqliteGuardError(
            "FOREIGN_KEY_ACTION_MISMATCH",
            f"外键 {constraint_name} on_delete={matching[0][6]}，期望 {on_delete}",
            state="HEAD_BAD",
        )
    table_def = _normalize_sql(_table_sql(connection, table))
    if constraint_name.lower() not in table_def:
        raise SqliteGuardError(
            "FOREIGN_KEY_NAME_MISSING",
            f"表 {table} 定义中找不到外键名称 {constraint_name}",
            state="HEAD_BAD",
        )


def _validate_structure(db_path: Path, expected_head: str | None, *, full: bool) -> None:
    path = Path(db_path)
    target_revision = expected_head or get_expected_head()
    if not path.exists():
        raise SqliteGuardError("DB_ABSENT", "数据库不存在", path=path, state="ABSENT")
    if not path.is_file():
        raise SqliteGuardError("PATH_ERROR", "数据库路径不是普通文件", path=path, state="PATH_ERROR")
    if path.stat().st_size == 0:
        raise SqliteGuardError("EMPTY_FILE", "数据库为 0 字节", path=path, state="EMPTY_FILE")

    try:
        connection = _connect_readonly(path)
    except sqlite3.Error as exc:
        raise SqliteGuardError("CORRUPT", f"无法只读打开: {exc}", path=path, state="CORRUPT") from exc

    try:
        names = _table_names(connection)
        if _VERSION_TABLE not in names:
            raise SqliteGuardError("VERSION_TABLE_MISSING", "缺少 alembic_version", path=path, state="HEAD_BAD")
        rows = connection.execute(f'SELECT version_num FROM "{_VERSION_TABLE}"').fetchall()
        # Alembic downgrade base 留下一个零行版本表。仅显式校验 base 时接受该形态。
        if target_revision == "base" and not rows:
            version = "base"
            expected_tables = frozenset()
        else:
            if len(rows) != 1 or not rows[0][0]:
                raise SqliteGuardError("VERSION_INVALID", "alembic_version 不是恰好一行", path=path, state="HEAD_BAD")
            version = str(rows[0][0])
            expected_tables = _tables_for_revision(version)
            if expected_tables is None:
                raise SqliteGuardError(
                    "UNKNOWN_VERSION",
                    f"迁移版本不在当前迁移链或缺少表集合契约: {version}",
                    path=path,
                    state="HEAD_BAD",
                )
        if version != target_revision:
            raise SqliteGuardError(
                "VERSION_MISMATCH",
                f"alembic_version={version}，期望版本={target_revision}",
                path=path,
                state="HEAD_BAD",
            )

        user_tables = set(names) - {_VERSION_TABLE}
        if user_tables != expected_tables:
            missing = sorted(expected_tables - user_tables)
            extra = sorted(user_tables - expected_tables)
            raise SqliteGuardError(
                "SCHEMA_TABLE_SET_MISMATCH",
                f"表集合不符 missing={missing} extra={extra}",
                path=path,
                state="HEAD_BAD",
            )

        if version != "base":
            _validate_revision_columns(connection, version, db_path)
            indexes = _indexes_for_revision(version)
            if indexes is None:
                # fail-closed：缺少该 revision 的索引期望档时不得静默回退到旧集合。
                raise SqliteGuardError(
                    "UNKNOWN_VERSION",
                    f"迁移版本缺少索引期望档: {version}",
                    path=path,
                    state="HEAD_BAD",
                )
            for expectation in indexes:
                _validate_index(connection, expectation)
            if version != _INITIAL_REVISION:
                _validate_foreign_key(
                    connection,
                    table="imported_files",
                    constraint_name="fk_file_user",
                    target_table="users",
                    from_column="user_id",
                    to_column="id",
                )
            _validate_foreign_key(
                connection,
                table="sync_jobs",
                constraint_name="fk_job_ds",
                target_table="data_sources",
                from_column="data_source_id",
                to_column="id",
            )

        if full:
            integrity = connection.execute("PRAGMA integrity_check").fetchall()
            if [str(row[0]).lower() for row in integrity] != ["ok"]:
                raise SqliteGuardError(
                    "INTEGRITY_CHECK_FAILED",
                    f"PRAGMA integrity_check={integrity}",
                    path=path,
                    state="HEAD_BAD",
                )
            fk_rows = connection.execute("PRAGMA foreign_key_check").fetchall()
            if fk_rows:
                raise SqliteGuardError(
                    "FOREIGN_KEY_CHECK_FAILED",
                    f"PRAGMA foreign_key_check={fk_rows[:5]}",
                    path=path,
                    state="HEAD_BAD",
                )
    except sqlite3.Error as exc:
        raise SqliteGuardError("CORRUPT", f"读取结构失败: {exc}", path=path, state="CORRUPT") from exc
    finally:
        connection.close()


def light_validate(db_path: Path, expected_head: str | None = None) -> None:
    """HEAD 快速结构验证：表/版本/两索引/关键外键；不做完整 integrity_check。"""
    _validate_structure(db_path, expected_head, full=False)


def full_validate(db_path: Path, expected_head: str | None = None) -> None:
    """真实迁移后完整验证，含 integrity_check 与 foreign_key_check。"""
    _validate_structure(db_path, expected_head, full=True)


def _create_probe_file(parent: Path) -> Path:
    fd, name = tempfile.mkstemp(prefix="runnerdata_probe_", suffix=".db", dir=str(parent))
    os.close(fd)
    return Path(name)


def _probe_open(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(str(path), timeout=30)


def _probe_write(connection: sqlite3.Connection) -> None:
    connection.execute("CREATE TABLE probe_check (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
    connection.execute("INSERT INTO probe_check (value) VALUES ('runnerdata-probe')")


def _probe_commit(connection: sqlite3.Connection) -> None:
    connection.commit()


def _probe_reopen(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(str(path), timeout=30)


def _probe_read(connection: sqlite3.Connection) -> tuple | None:
    return connection.execute("SELECT value FROM probe_check WHERE id=1").fetchone()


def _probe_integrity(connection: sqlite3.Connection) -> list[tuple]:
    return connection.execute("PRAGMA integrity_check").fetchall()


def _cleanup_probe(path: Path) -> None:
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.exists():
            sidecar.unlink()
    if path.exists():
        path.unlink()


def run_probe(db_path: Path) -> ProbeResult:
    """在目标库同目录写读删一个独立探针库；不创建也不修改目标数据库。"""
    path = Path(db_path)
    result = ProbeResult(False, "PROBE_UNKNOWN", "init", path)
    probe_path: Path | None = None
    connection: sqlite3.Connection | None = None
    reopened: sqlite3.Connection | None = None
    try:
        try:
            probe_path = _create_probe_file(path.parent)
            result.temp_path = probe_path
        except OSError as exc:
            result.code = "PROBE_CREATE_FAILED"
            result.stage = "create"
            result.message = str(exc)
            return result

        try:
            result.stage = "open_write"
            connection = _probe_open(probe_path)
            journal = connection.execute("PRAGMA journal_mode").fetchone()
            result.journal_mode = str(journal[0]) if journal else None
            result.stage = "write"
            _probe_write(connection)
            result.stage = "commit"
            _probe_commit(connection)
            result.bytes = probe_path.stat().st_size
            result.stage = "close"
            connection.close()
            connection = None
        except sqlite3.Error as exc:
            result.code = {
                "open_write": "PROBE_OPEN_FAILED",
                "write": "PROBE_WRITE_FAILED",
                "commit": "PROBE_COMMIT_FAILED",
            }.get(result.stage, "PROBE_WRITE_FAILED")
            result.message = str(exc)
            return result

        try:
            result.stage = "reopen"
            reopened = _probe_reopen(probe_path)
        except sqlite3.Error as exc:
            result.code = "PROBE_REOPEN_FAILED"
            result.message = str(exc)
            return result

        result.stage = "readback"
        row = _probe_read(reopened)
        if row != ("runnerdata-probe",):
            result.code = "PROBE_READBACK_FAILED"
            result.message = f"回读值不符: {row!r}"
            return result

        result.stage = "integrity"
        integrity = _probe_integrity(reopened)
        if [str(entry[0]).lower() for entry in integrity] != ["ok"]:
            result.code = "PROBE_INTEGRITY_FAILED"
            result.message = f"PRAGMA integrity_check={integrity}"
            return result

        result.ok = True
        result.code = "PROBE_OK"
        result.stage = "ok"
        return result
    finally:
        if connection is not None:
            try:
                connection.close()
            except sqlite3.Error:
                pass
        if reopened is not None:
            try:
                reopened.close()
            except sqlite3.Error:
                pass
        if probe_path is not None:
            try:
                _cleanup_probe(probe_path)
            except OSError as exc:
                result.ok = False
                result.cleanup_ok = False
                if result.code == "PROBE_OK":
                    result.code = "PROBE_CLEANUP_FAILED"
                    result.message = str(exc)


def _run_alembic_upgrade(database_url: str, expected_head: str) -> None:
    from alembic import command

    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(ALEMBIC_DIR))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    cfg.attributes["runnerdata_migration_lock_held"] = True
    cfg.attributes["runnerdata_preflight_done"] = True
    cfg.attributes["runnerdata_validate_after"] = True
    if os.environ.get("RUNNERDATA_DESKTOP") == "1":
        # The already loaded ini options stay available. Embedded startup owns logging.
        cfg.config_file_name = None
    command.upgrade(cfg, "head")


def ensure_sqlite_ready(settings: "Settings", *, bypass: bool = False, report=None) -> str:
    """FastAPI 启动门禁：创建目录、取锁、状态判定、探针、迁移、完整验证。

    bypass 仅用于受控测试的显式 opt-in：默认 False，门禁必开；
    不得再通过 APP_ENV 等环境变量单独关闭门禁。
    """
    database_url = settings.DATABASE_URL
    if not database_url:
        raise SqliteGuardError("DATABASE_URL_MISSING", "DATABASE_URL 未解析")
    if not is_sqlite_url(database_url):
        return "not_sqlite"
    if bypass:
        logger.warning(
            "sqlite_startup_guard_bypassed",
            extra={"extra_fields": {"app_env": settings.APP_ENV}},
        )
        return "bypass_opt_in"

    path = resolve_sqlite_path(database_url)
    ensure_data_dirs(path, settings.sqlite_data_root)
    if report:
        report("desktop_migration_check")
    expected_head = get_expected_head()

    with MigrationLock(path.parent):
        state = inspect_database(path, expected_head)
        if report:
            report("desktop_migration_checked")
        if state.kind == "HEAD":
            light_validate(path, expected_head)
            return "HEAD_OK"

        if state.kind in {
            "HEAD_BAD",
            "MISSING_VERSION_WITH_TABLES",
            "UNKNOWN_VERSION",
            "PARTIAL_MIGRATION",
            "INTERRUPTED_EMPTY",
            "ORPHAN_SIDECAR",
            "CORRUPT",
            "PATH_ERROR",
        }:
            raise SqliteGuardError(state.code, state.detail or state.kind, path=path, state=state.kind)

        if state.kind not in {"ABSENT", "EMPTY_FILE", "EMPTY_DB", "NEEDS_UPGRADE"}:
            raise SqliteGuardError("UNKNOWN_STATE", f"未预期数据库状态: {state.kind}", path=path, state=state.kind)

        probe = run_probe(path)
        if not probe.ok:
            raise SqliteGuardError(probe.code, probe.message, path=path, state=state.kind)

        try:
            if report:
                report("desktop_migration_started")
            _run_alembic_upgrade(database_url, expected_head)
            if report:
                report("desktop_migration_finished")
        except Exception as exc:  # Alembic/驱动异常统一转成启动门禁错误
            raise SqliteGuardError("MIGRATION_FAILED", f"Alembic upgrade head 失败: {exc}", path=path, state=state.kind) from exc

        full_validate(path, expected_head)
        return "MIGRATED_HEAD"
