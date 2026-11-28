"""SQLite 状态机、HEAD 验证、探针 T7/T8 与异常状态测试。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.sqlite_guard import (
    SqliteGuardError,
    ensure_sqlite_ready,
    full_validate,
    inspect_database,
    light_validate,
    run_probe,
)
from tests_phase1.conftest import run_alembic, sqlite_url


def _touch_sidecar(path: Path, suffix: str = "-journal") -> None:
    path.with_name(path.name + suffix).write_bytes(b"SQLite format 3\x00" + b"x" * 500)


def test_absent(tmp_path):
    state = inspect_database(tmp_path / "absent.db")
    assert state.kind == "ABSENT"
    assert state.migration_needed


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
def test_orphan_sidecar_rejected_inspect(tmp_path, suffix):
    db = tmp_path / "orphan.db"
    sidecar = db.with_name(db.name + suffix)
    sidecar.write_bytes(b"x" * 512)

    state = inspect_database(db)

    assert state.kind == "ORPHAN_SIDECAR"
    assert state.fail_closed
    assert not state.migration_needed
    # 现场保留：sidecar 仍在，主库仍未被创建。
    assert sidecar.exists()
    assert not db.exists()


def test_absent_without_sidecar_still_absent(tmp_path):
    db = tmp_path / "clean-absent.db"
    state = inspect_database(db)
    assert state.kind == "ABSENT"
    assert state.migration_needed


def test_orphan_sidecar_guard_rejects_and_preserves_scene(tmp_path):
    home = tmp_path / "home"
    db = home / "data" / "runnerdata.db"
    db.parent.mkdir(parents=True)
    sidecar = db.with_name(db.name + "-wal")
    sidecar.write_bytes(b"x" * 512)

    settings = Settings(_env_file=None, DATABASE_URL=sqlite_url(db), APP_ENV="dev")
    with pytest.raises(SqliteGuardError) as exc:
        ensure_sqlite_ready(settings)

    assert exc.value.state == "ORPHAN_SIDECAR"
    # 现场保留：sidecar 仍在、主库未创建、未产生 alembic_version。
    assert sidecar.exists()
    assert not db.exists()
    assert not (db.parent / "alembic_version").exists()


def test_empty_file(tmp_path):
    db = tmp_path / "empty.db"
    db.write_bytes(b"")
    state = inspect_database(db)
    assert state.kind == "EMPTY_FILE"


def test_interrupted_empty_with_sidecar(tmp_path):
    db = tmp_path / "interrupted.db"
    db.write_bytes(b"")
    _touch_sidecar(db)
    state = inspect_database(db)
    assert state.kind == "INTERRUPTED_EMPTY"
    assert state.fail_closed


def test_empty_db_with_no_version_and_no_tables(tmp_path):
    db = tmp_path / "empty.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE tmp_probe (id INTEGER)")
        conn.execute("DROP TABLE tmp_probe")
    assert db.stat().st_size > 0
    state = inspect_database(db)
    assert state.kind == "EMPTY_DB"


def test_missing_version_with_tables(tmp_path):
    db = tmp_path / "legacy.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE legacy_table (id INTEGER)")
    state = inspect_database(db)
    assert state.kind == "MISSING_VERSION_WITH_TABLES"
    assert state.fail_closed


def test_unknown_version(tmp_path):
    db = tmp_path / "unknown.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
        conn.execute("INSERT INTO alembic_version VALUES ('not-a-revision')")
    state = inspect_database(db)
    assert state.kind == "UNKNOWN_VERSION"
    assert state.version == "not-a-revision"


def test_partial_migration(tmp_path):
    db = tmp_path / "partial.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
        conn.execute("INSERT INTO alembic_version VALUES ('32787f496365')")
        conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")
    state = inspect_database(db)
    assert state.kind == "PARTIAL_MIGRATION"
    assert state.fail_closed


def test_head_and_head_bad(migrated_db):
    assert inspect_database(migrated_db).kind == "HEAD"
    light_validate(migrated_db)
    full_validate(migrated_db)

    with sqlite3.connect(migrated_db) as conn:
        conn.execute("DROP TABLE user_profiles")
    bad = inspect_database(migrated_db)
    assert bad.kind == "HEAD_BAD"
    with pytest.raises(SqliteGuardError):
        light_validate(migrated_db)


def test_needs_upgrade_0001_to_head(tmp_path):
    db = tmp_path / "upgrade.db"
    result = run_alembic(db, "upgrade", "32787f496365", home=tmp_path / "home")
    assert result.returncode == 0, result.stdout + result.stderr
    state = inspect_database(db)
    assert state.kind == "NEEDS_UPGRADE"
    assert state.version == "32787f496365"


def test_corrupt_file(tmp_path):
    db = tmp_path / "not-db.bin"
    db.write_text("this is not sqlite", encoding="utf-8")
    state = inspect_database(db)
    assert state.kind == "CORRUPT"
    with pytest.raises(SqliteGuardError):
        light_validate(db)


def test_path_error_directory(tmp_path):
    state = inspect_database(tmp_path)
    assert state.kind == "PATH_ERROR"


def test_probe_success_and_cleanup(tmp_path):
    db = tmp_path / "probe-target" / "runnerdata.db"
    db.parent.mkdir()
    result = run_probe(db)
    assert result.ok is True, result
    assert result.code == "PROBE_OK"
    assert result.journal_mode is not None
    assert result.bytes and result.bytes > 0
    assert result.cleanup_ok is True
    assert not list(db.parent.glob("runnerdata_probe_*"))


def test_probe_create_failure(tmp_path, monkeypatch):
    db = tmp_path / "target.db"

    def fail(*args, **kwargs):
        raise OSError("simulated create failure")

    monkeypatch.setattr("app.core.sqlite_guard._create_probe_file", fail)
    result = run_probe(db)
    assert result.ok is False
    assert result.code == "PROBE_CREATE_FAILED"


def test_probe_write_failure_cleans_up(tmp_path, monkeypatch):
    db = tmp_path / "target.db"

    def fail(connection):
        raise sqlite3.Error("simulated write failure")

    monkeypatch.setattr("app.core.sqlite_guard._probe_write", fail)
    result = run_probe(db)
    assert result.ok is False
    assert result.code == "PROBE_WRITE_FAILED"
    assert not list(tmp_path.glob("runnerdata_probe_*"))


def test_probe_readback_failure_cleans_up(tmp_path, monkeypatch):
    db = tmp_path / "target.db"

    def fail(connection):
        return ("wrong",)

    monkeypatch.setattr("app.core.sqlite_guard._probe_read", fail)
    result = run_probe(db)
    assert result.ok is False
    assert result.code == "PROBE_READBACK_FAILED"
    assert not list(tmp_path.glob("runnerdata_probe_*"))
