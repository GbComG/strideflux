"""T9-T24 的真实 SQLite/Alembic/启动门禁集成测试。"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.core.sqlite_guard as guard
from app.core.config import Settings, get_settings
from app.core.sqlite_guard import (
    SqliteGuardError,
    ensure_sqlite_ready,
    full_validate,
    inspect_database,
)
from app.main import create_app
from tests_phase1.conftest import run_alembic, sqlite_url

# 0003_phase1_core_schema 之后正式 head 的完整业务表集合。
# 固定字面量用于锁定契约，不从数据库动态读取，也不依赖 guard 的运行时实现。
EXPECTED_HEAD_TABLES = frozenset(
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
        "vendor_metrics",
        "computed_metrics",
        "metric_definitions",
        "daily_health",
        "training_profile_facts",
        "training_goals",
        "training_reviews",
        "training_plans",
        "training_plan_weeks",
        "training_plan_sessions",
        "agent_action_confirmations",
        "agent_action_events",
        "agent_budget_counters",
        "agent_usage",
        "model_profiles",
        "model_routes",
    }
)


def _env_for_db(monkeypatch, db: Path, home: Path) -> None:
    monkeypatch.setenv("DATABASE_URL", sqlite_url(db))
    monkeypatch.setenv("RUNNERDATA_HOME", str(home))
    monkeypatch.setenv("APP_ENV", "dev")
    get_settings.cache_clear()


def _row_count(db: Path, table: str) -> int:
    with sqlite3.connect(db) as conn:
        return int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])


def test_head_fixture_has_exact_structure(migrated_db):
    state = inspect_database(migrated_db)
    assert state.kind == "HEAD"
    assert state.version == state.head
    assert set(state.tables) == EXPECTED_HEAD_TABLES
    assert len(state.tables) == len(EXPECTED_HEAD_TABLES)
    full_validate(migrated_db)

    with sqlite3.connect(migrated_db) as conn:
        fk_file = [row for row in conn.execute('PRAGMA foreign_key_list("imported_files")') if row[3] == "user_id"]
        fk_job = [row for row in conn.execute('PRAGMA foreign_key_list("sync_jobs")') if row[3] == "data_source_id"]
        assert fk_file and fk_file[0][2] == "users" and fk_file[0][6] == "CASCADE"
        assert fk_job and fk_job[0][2] == "data_sources" and fk_job[0][6] == "CASCADE"
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_cli_upgrade_from_absent_real_migration(tmp_path):
    home = tmp_path / "home"
    db = home / "data" / "runnerdata.db"
    result = run_alembic(db, "upgrade", "head", home=home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert db.stat().st_size > 0
    state = inspect_database(db)
    assert state.kind == "HEAD"
    full_validate(db)
    assert not list(db.parent.glob("runnerdata_probe_*"))


def test_cli_upgrade_on_head_is_idempotent(tmp_path):
    home = tmp_path / "home"
    db = home / "data" / "runnerdata.db"
    first = run_alembic(db, "upgrade", "head", home=home)
    assert first.returncode == 0, first.stdout + first.stderr
    before = db.stat().st_size
    second = run_alembic(db, "upgrade", "head", home=home)
    assert second.returncode == 0, second.stdout + second.stderr
    assert inspect_database(db).kind == "HEAD"
    assert db.stat().st_size == before


def test_cli_rejects_zero_byte_with_sidecar(tmp_path):
    home = tmp_path / "home"
    db = home / "data" / "runnerdata.db"
    db.parent.mkdir(parents=True)
    db.write_bytes(b"")
    db.with_name(db.name + "-journal").write_bytes(b"x" * 512)
    result = run_alembic(db, "upgrade", "head", home=home)
    assert result.returncode != 0
    assert db.stat().st_size == 0
    assert inspect_database(db).kind == "INTERRUPTED_EMPTY"


def test_cli_rejects_missing_version_table(tmp_path):
    home = tmp_path / "home"
    db = home / "data" / "runnerdata.db"
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE legacy_table (id INTEGER)")
    result = run_alembic(db, "upgrade", "head", home=home)
    assert result.returncode != 0
    assert inspect_database(db).kind == "MISSING_VERSION_WITH_TABLES"
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='alembic_version'"
        ).fetchone() is None


def test_cli_rejects_unknown_version(tmp_path):
    home = tmp_path / "home"
    db = home / "data" / "runnerdata.db"
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
        conn.execute("INSERT INTO alembic_version VALUES ('unknown-rev')")
    result = run_alembic(db, "upgrade", "head", home=home)
    assert result.returncode != 0
    assert inspect_database(db).kind == "UNKNOWN_VERSION"


def test_0001_to_head_preserves_rows_and_creates_fk(tmp_path):
    home = tmp_path / "home"
    db = home / "data" / "runnerdata.db"
    first = run_alembic(db, "upgrade", "32787f496365", home=home)
    assert first.returncode == 0, first.stdout + first.stderr
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO users (username) VALUES ('stage-b-user')")
        conn.execute(
            "INSERT INTO imported_files (user_id, file_name, file_size, file_hash, file_format) "
            "VALUES (1, 'keep.csv', 12, 'abc', 'csv')"
        )
        conn.commit()
    assert _row_count(db, "users") == 1
    assert _row_count(db, "imported_files") == 1

    second = run_alembic(db, "upgrade", "head", home=home)
    assert second.returncode == 0, second.stdout + second.stderr
    assert _row_count(db, "users") == 1
    assert _row_count(db, "imported_files") == 1
    assert inspect_database(db).kind == "HEAD"
    full_validate(db)


def test_full_validation_detects_dropped_index(migrated_db, tmp_path):
    copy_path = tmp_path / "copy.db"
    shutil.copy2(migrated_db, copy_path)
    with sqlite3.connect(copy_path) as conn:
        conn.execute("DROP INDEX uk_job_running")
    with pytest.raises(SqliteGuardError) as exc:
        full_validate(copy_path)
    assert exc.value.code == "INDEX_MISSING"


def test_startup_lifespan_migrates_and_sets_status(monkeypatch, tmp_path):
    home = tmp_path / "home"
    db = home / "data" / "runnerdata.db"
    _env_for_db(monkeypatch, db, home)
    app = create_app()
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert app.state.sqlite_guard_status in {"MIGRATED_HEAD", "HEAD_OK"}
        assert inspect_database(db).kind == "HEAD"
        full_validate(db)


def test_startup_lifespan_upgrades_0001_to_head(monkeypatch, tmp_path):
    home = tmp_path / "home"
    db = home / "data" / "runnerdata.db"
    first = run_alembic(db, "upgrade", "32787f496365", home=home)
    assert first.returncode == 0, first.stdout + first.stderr
    assert inspect_database(db).kind == "NEEDS_UPGRADE"
    _env_for_db(monkeypatch, db, home)
    app = create_app()
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert app.state.sqlite_guard_status == "MIGRATED_HEAD"
    assert inspect_database(db).kind == "HEAD"
    full_validate(db)


def test_startup_lifespan_fails_closed_on_interrupted_empty(monkeypatch, tmp_path):
    home = tmp_path / "home"
    db = home / "data" / "runnerdata.db"
    db.parent.mkdir(parents=True)
    db.write_bytes(b"")
    db.with_name(db.name + "-journal").write_bytes(b"x" * 512)
    _env_for_db(monkeypatch, db, home)
    app = create_app()
    with pytest.raises(Exception) as exc:
        with TestClient(app):
            pass
    assert "INTERRUPTED_EMPTY" in str(exc.value)
    assert inspect_database(db).kind == "INTERRUPTED_EMPTY"


def test_startup_lifespan_gate_active_even_app_env_test(monkeypatch, tmp_path):
    """APP_ENV=test 不再单独旁路：门禁照常把全新库迁移到 head，且不产生旁路 WARNING。"""
    home = tmp_path / "home"
    db = home / "data" / "runnerdata.db"
    _env_for_db(monkeypatch, db, home)
    monkeypatch.setenv("APP_ENV", "test")
    get_settings.cache_clear()

    warnings: list[str] = []
    original_warning = guard.logger.warning

    def spy_warning(msg, **kwargs):
        warnings.append(str(msg))
        original_warning(msg, **kwargs)

    monkeypatch.setattr(guard.logger, "warning", spy_warning)

    app = create_app()
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert app.state.sqlite_guard_status in {"MIGRATED_HEAD", "HEAD_OK"}
        assert db.exists()
    assert inspect_database(db).kind == "HEAD"
    assert not any("bypass" in w.lower() for w in warnings)


def test_startup_lifespan_bypass_only_explicit_opt_in(monkeypatch, tmp_path):
    home = tmp_path / "home"
    db = home / "data" / "runnerdata.db"
    _env_for_db(monkeypatch, db, home)
    monkeypatch.setenv("APP_ENV", "test")
    get_settings.cache_clear()

    warnings: list[str] = []
    original_warning = guard.logger.warning

    def spy_warning(msg, **kwargs):
        warnings.append(str(msg))
        original_warning(msg, **kwargs)

    monkeypatch.setattr(guard.logger, "warning", spy_warning)

    app = create_app(allow_db_gate_bypass=True)
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert app.state.sqlite_guard_status == "bypass_opt_in"
        assert not db.exists()

    assert any("bypass" in w.lower() for w in warnings)


def test_mysql_url_bypasses_guard(monkeypatch):
    monkeypatch.setenv("RUNNERDATA_HOME", "")
    settings = Settings(
        _env_file=None,
        DATABASE_URL="mysql+pymysql://u:p@127.0.0.1:3306/db",
        APP_ENV="dev",
    )
    assert ensure_sqlite_ready(settings) == "not_sqlite"


def test_startup_lifespan_fails_closed_on_unknown_version(monkeypatch, tmp_path):
    home = tmp_path / "home"
    db = home / "data" / "runnerdata.db"
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
        conn.execute("INSERT INTO alembic_version VALUES ('unknown-rev')")
    _env_for_db(monkeypatch, db, home)
    app = create_app()
    with pytest.raises(Exception) as exc:
        with TestClient(app):
            pass
    assert "UNKNOWN_VERSION" in str(exc.value)
