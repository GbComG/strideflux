"""SQLite migration contract for Agent C and inherited Agent B schema checks."""

import sqlite3
from contextlib import closing

import pytest

from app.core.sqlite_guard import SqliteGuardError, full_validate, inspect_database, light_validate
from conftest import run_alembic

_AGENT_B_REVISION = "0004_agent_conversations"
_MEMORY_REVISION = "0005_agent_training_memory"
_MEMORY_TABLES = {"training_profile_facts", "training_goals", "training_reviews"}


def test_0005_adds_memory_tables_preserves_b_state_and_downgrades(tmp_path):
    path = tmp_path / "training-memory.db"
    home = tmp_path / "runnerdata-home"
    home.mkdir()

    before = run_alembic(path, "upgrade", _AGENT_B_REVISION, home=home)
    assert before.returncode == 0, before.stderr
    with closing(sqlite3.connect(path)) as db, db:
        old_tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        db.execute("INSERT INTO users (id, username) VALUES (1, 'memory_test')")
        db.execute("INSERT INTO agent_conversations (id, user_id, title) VALUES (7, 1, 'existing B conversation')")

    upgrade = run_alembic(path, "upgrade", _MEMORY_REVISION, home=home)
    assert upgrade.returncode == 0, upgrade.stderr
    assert inspect_database(path).version == _MEMORY_REVISION
    full_validate(path, _MEMORY_REVISION)
    with closing(sqlite3.connect(path)) as db:
        migrated_tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert migrated_tables - old_tables == _MEMORY_TABLES
        assert db.execute("SELECT title FROM agent_conversations WHERE id = 7").fetchone() == ("existing B conversation",)

    downgrade = run_alembic(path, "downgrade", _AGENT_B_REVISION, home=home)
    assert downgrade.returncode == 0, downgrade.stderr
    light_validate(path, _AGENT_B_REVISION)
    with closing(sqlite3.connect(path)) as db:
        restored_tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert restored_tables == old_tables
        assert db.execute("SELECT title FROM agent_conversations WHERE id = 7").fetchone() == ("existing B conversation",)


@pytest.mark.parametrize(
    ("sql", "code", "object_name"),
    [
        ("ALTER TABLE agent_tool_calls DROP COLUMN started_at", "COLUMN_MISSING", "agent_tool_calls.started_at"),
        ("ALTER TABLE training_goals DROP COLUMN decided_at", "COLUMN_MISSING", "training_goals.decided_at"),
        ("DROP INDEX ux_tpf_active", "INDEX_MISSING", "ux_tpf_active"),
    ],
)
def test_0005_guard_rejects_agent_b_or_memory_schema_drift(migrated_db, sql, code, object_name):
    with closing(sqlite3.connect(migrated_db)) as db, db:
        db.execute(sql)
    if code == "COLUMN_MISSING":
        state = inspect_database(migrated_db)
        assert (state.kind, state.code) == ("HEAD_BAD", code)
    with pytest.raises(SqliteGuardError) as error:
        light_validate(migrated_db)
    assert error.value.code == code
    assert object_name in str(error.value)


def test_0005_sqlite_partial_ddl_restores_from_verified_preupgrade_backup(tmp_path):
    from sqlalchemy.dialects import sqlite
    from sqlalchemy.schema import CreateTable

    from app.models.training_memory import TrainingProfileFact
    from app.services.backup_service import create_backup, restore_backup

    path = tmp_path / "interrupted.db"
    home = tmp_path / "home"
    home.mkdir()
    first = run_alembic(path, "upgrade", _AGENT_B_REVISION, home=home)
    assert first.returncode == 0, first.stderr
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO users (id, username) VALUES (1, 'memory_recovery')")
        db.execute("INSERT INTO agent_conversations (id, user_id, title) VALUES (7, 1, '恢复校验')")

    backup = create_backup(path, tmp_path / "backups")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(str(CreateTable(TrainingProfileFact.__table__).compile(dialect=sqlite.dialect())))

    assert (inspect_database(path).kind, inspect_database(path).version) == ("PARTIAL_MIGRATION", _AGENT_B_REVISION)
    blocked = run_alembic(path, "upgrade", _MEMORY_REVISION, home=home)
    assert blocked.returncode != 0 and "PARTIAL_MIGRATION" in blocked.stderr
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == (_AGENT_B_REVISION,)

    restored_path = tmp_path / "restored.db"
    restored = restore_backup(backup.file_path, restored_path, active_db_path=path)
    assert restored.sha256 == backup.sha256
    assert restored.schema_version == _AGENT_B_REVISION
    recovery = run_alembic(restored_path, "upgrade", "head", home=home)
    assert recovery.returncode == 0, recovery.stderr
    full_validate(restored_path)
    with closing(sqlite3.connect(restored_path)) as db:
        assert db.execute("SELECT title FROM agent_conversations WHERE id = 7").fetchone() == ("恢复校验",)
