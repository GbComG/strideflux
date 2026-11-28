import sqlite3
from contextlib import closing

import pytest

from app.core import sqlite_guard
from app.core.config import Settings
from app.core.sqlite_guard import (
    SqliteGuardError,
    ensure_sqlite_ready,
    full_validate,
    inspect_database,
    light_validate,
)


from conftest import run_alembic

_AGENT_B_REVISION = "0004_agent_conversations"


@pytest.fixture
def migrated_db(tmp_path, monkeypatch):
    # Exercise the historical 0004 gate and its original revision-specific assertions.
    home = tmp_path / "home"
    path = home / "data" / "runnerdata.db"
    result = run_alembic(path, "upgrade", _AGENT_B_REVISION, home=home)
    assert result.returncode == 0, result.stdout + result.stderr
    monkeypatch.setattr(sqlite_guard, "get_expected_head", lambda: _AGENT_B_REVISION)
    return path


def _settings(path):
    return Settings(_env_file=None, DATABASE_URL=f"sqlite:///{path.as_posix()}")


def _assert_rejected(path, field, code):
    state = inspect_database(path)
    assert (state.kind, state.version, state.code) == ("HEAD_BAD", "0004_agent_conversations", code)
    assert field in state.detail
    for validate in (lambda: light_validate(path), lambda: full_validate(path),
                     lambda: ensure_sqlite_ready(_settings(path))):
        with pytest.raises(SqliteGuardError, match=field.replace(".", r"\.")) as error:
            validate()
        assert error.value.code == code


def test_valid_agent_0004_head_passes_each_guard(migrated_db):
    assert inspect_database(migrated_db).kind == "HEAD"
    light_validate(migrated_db)
    full_validate(migrated_db)
    assert ensure_sqlite_ready(_settings(migrated_db)) == "HEAD_OK"


@pytest.mark.parametrize(("table", "column"), [
    ("agent_conversations", "active_request_key"),
    ("agent_conversations", "lease_until"),
    ("agent_messages", "request_key"),
    ("agent_messages", "state"),
    ("agent_tool_calls", "execution_state"),
    ("agent_tool_calls", "started_at"),
])
def test_agent_0004_missing_column_is_rejected(migrated_db, table, column):
    with closing(sqlite3.connect(migrated_db)) as db:
        if column == "request_key":
            db.execute("DROP INDEX ux_agent_msg_request")
        db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    _assert_rejected(migrated_db, f"{table}.{column}", "COLUMN_MISSING")


@pytest.mark.parametrize("declaration", ["INTEGER", "VARCHAR(36) DEFAULT 'drift'", "VARCHAR(36) NOT NULL"])
def test_agent_0004_wrong_column_shape_is_rejected(migrated_db, declaration):
    with closing(sqlite3.connect(migrated_db)) as db:
        db.execute("ALTER TABLE agent_conversations DROP COLUMN active_request_key")
        db.execute(f"ALTER TABLE agent_conversations ADD COLUMN active_request_key {declaration}")
    _assert_rejected(migrated_db, "agent_conversations.active_request_key", "COLUMN_SHAPE_MISMATCH")
