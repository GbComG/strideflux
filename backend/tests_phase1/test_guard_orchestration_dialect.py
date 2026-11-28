"""H3：探针失败阻断迁移编排；H5：方言识别与 MySQL 路径无副作用。"""

from __future__ import annotations

from pathlib import Path

import pytest

import app.core.sqlite_guard as guard
from app.core.config import Settings
from app.core.db import _detect_sqlite_url
from app.core.sqlite_guard import ProbeResult, SqliteGuardError, ensure_sqlite_ready
from tests_phase1.conftest import sqlite_url


def _settings_for(db: Path, home: Path) -> Settings:
    return Settings(
        _env_file=None,
        DATABASE_URL=sqlite_url(db),
        RUNNERDATA_HOME=str(home),
        APP_ENV="dev",
    )


def test_probe_failure_blocks_alembic_upgrade(monkeypatch, tmp_path):
    """探针接缝失败时，门禁必须在 Alembic upgrade 之前阻断，且迁移编排零调用。"""
    home = tmp_path / "home"
    db = home / "data" / "runnerdata.db"
    settings = _settings_for(db, home)

    probe = ProbeResult(
        ok=False,
        code="PROBE_SIMULATED_FAILED",
        stage="create",
        path=db,
        message="simulated probe failure",
    )
    monkeypatch.setattr(guard, "run_probe", lambda _path: probe)

    upgrade_calls: list[int] = []

    def spy_upgrade(database_url: str, expected_head: str) -> None:
        upgrade_calls.append(1)
        raise AssertionError("探针失败后不得调用 Alembic upgrade")

    monkeypatch.setattr(guard, "_run_alembic_upgrade", spy_upgrade)

    with pytest.raises(SqliteGuardError) as exc:
        ensure_sqlite_ready(settings)

    assert exc.value.code == "PROBE_SIMULATED_FAILED"
    assert upgrade_calls == []
    assert not list(home.rglob("runnerdata_probe_*"))


@pytest.mark.parametrize("url", ["sqlite:///x.db", "sqlite+pysqlite:///x.db"])
def test_detects_sqlite_url(url):
    assert _detect_sqlite_url(url) is True


def test_detects_mysql_as_not_sqlite():
    assert _detect_sqlite_url("mysql+pymysql://u:p@127.0.0.1:3306/db") is False


def test_unparseable_url_fails_closed_not_sqlite():
    assert _detect_sqlite_url("not a url :://") is False


def test_mysql_guard_path_has_no_sqlite_side_effects(tmp_path):
    home = tmp_path / "home"
    settings = Settings(
        _env_file=None,
        DATABASE_URL="mysql+pymysql://u:p@127.0.0.1:3306/db",
        RUNNERDATA_HOME=str(home),
        APP_ENV="dev",
    )
    assert ensure_sqlite_ready(settings) == "not_sqlite"
    # MySQL 旁路：不建 SQLite 数据目录、不留锁文件、不产生探针文件。
    assert not (home / "data").exists()
    assert not list(home.rglob(".runnerdata.migration.lock"))
    assert not list(home.rglob("runnerdata_probe_*"))
