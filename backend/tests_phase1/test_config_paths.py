"""C1/配置路径契约测试（T16/T17 + URL 类型与错误路径）。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy.engine import URL, make_url

import app.core.sqlite_guard as guard
from app.core.config import Settings
from app.core.sqlite_guard import (
    SqliteGuardError,
    ensure_data_dirs,
    ensure_sqlite_ready,
    resolve_sqlite_path,
)
from tests_phase1.conftest import sqlite_url


def _settings(**kwargs) -> Settings:
    return Settings(_env_file=None, **kwargs)


def test_default_home_is_localappdata(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    settings = _settings(DATABASE_URL=None, RUNNERDATA_HOME=None)
    assert settings.DATABASE_URL is not None
    assert settings.sqlite_data_root == tmp_path / "localappdata" / "RunnerData"
    parsed = make_url(settings.DATABASE_URL)
    assert parsed.get_backend_name() == "sqlite"
    assert Path(parsed.database).is_absolute()


def test_runnerdata_home_takes_precedence(tmp_path):
    home = tmp_path / "home"
    settings = _settings(DATABASE_URL=None, RUNNERDATA_HOME=str(home))
    assert settings.sqlite_data_root == home
    assert make_url(settings.DATABASE_URL).database == str(home / "data" / "runnerdata.db")


def test_explicit_mysql_is_preserved(tmp_path):
    url = "mysql+pymysql://u:p@127.0.0.1:3306/db"
    settings = _settings(DATABASE_URL=url, RUNNERDATA_HOME=str(tmp_path))
    assert settings.DATABASE_URL == url
    assert settings.sqlite_data_root is None
    assert settings.database_url_explicit is True


def test_explicit_sqlite_is_preserved(tmp_path):
    db = tmp_path / "explicit.db"
    url = str(URL.create("sqlite+pysqlite", database=str(db)))
    settings = _settings(DATABASE_URL=url, RUNNERDATA_HOME=str(tmp_path / "ignored"))
    assert settings.DATABASE_URL == url
    assert settings.sqlite_data_root is None
    assert resolve_sqlite_path(settings.DATABASE_URL) == db


def test_url_object_to_string_round_trip(tmp_path):
    db = tmp_path / "url-object.db"
    url_obj = URL.create("sqlite+pysqlite", database=str(db))
    settings = _settings(DATABASE_URL=str(url_obj))
    assert isinstance(settings.DATABASE_URL, str)
    assert make_url(settings.DATABASE_URL).database == str(db)


@pytest.mark.parametrize("home", ["", "relative/home"])
def test_bad_runnerdata_home_rejected(home, tmp_path):
    with pytest.raises(ValidationError):
        _settings(DATABASE_URL=None, RUNNERDATA_HOME=home)


def test_missing_localappdata_rejected(monkeypatch):
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    with pytest.raises(ValidationError):
        _settings(DATABASE_URL=None, RUNNERDATA_HOME=None)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "sqlite+pysqlite:///relative.db",
        "sqlite+pysqlite:///:memory:",
        "sqlite+pysqlite://",
    ],
)
def test_bad_sqlite_url_rejected(url):
    with pytest.raises(ValidationError):
        _settings(DATABASE_URL=url)


def test_settings_do_not_create_directories(tmp_path):
    home = tmp_path / "not-created"
    _settings(DATABASE_URL=None, RUNNERDATA_HOME=str(home))
    assert not (home / "data").exists()
    assert not (home / "data" / "runnerdata.db").exists()


def test_ensure_data_dirs_creates_only_expected_levels(tmp_path):
    root = tmp_path / "home"
    root.mkdir()
    data_dir = ensure_data_dirs(root / "data" / "runnerdata.db", root)
    assert data_dir == root / "data"
    assert data_dir.is_dir()


def test_ensure_data_dirs_creates_single_missing_level(tmp_path):
    root = tmp_path / "home"
    data_dir = ensure_data_dirs(root / "data" / "runnerdata.db", None)
    assert data_dir == root / "data"
    assert data_dir.is_dir()


def test_ensure_data_dirs_refuses_missing_grandparent(tmp_path):
    root = tmp_path / "a" / "b"
    with pytest.raises(Exception) as exc:
        ensure_data_dirs(root / "data" / "runnerdata.db", None)
    assert "PARENT_MISSING" in str(exc.value) or "父目录" in str(exc.value)


def test_app_env_test_does_not_bypass_without_opt_in(tmp_path):
    """APP_ENV=test 不再单独关闭门禁：中断现场必须被 fail-closed 拒绝。"""
    db = tmp_path / "home" / "data" / "runnerdata.db"
    db.parent.mkdir(parents=True)
    db.write_bytes(b"")
    db.with_name(db.name + "-journal").write_bytes(b"x" * 512)
    settings = _settings(DATABASE_URL=sqlite_url(db), APP_ENV="test")
    with pytest.raises(SqliteGuardError) as exc:
        ensure_sqlite_ready(settings)
    assert exc.value.state == "INTERRUPTED_EMPTY"


def test_explicit_bypass_opt_in_skips_guard(tmp_path, monkeypatch):
    home = tmp_path / "home"
    settings = _settings(DATABASE_URL=None, RUNNERDATA_HOME=str(home), APP_ENV="test")

    warnings: list[str] = []
    original_warning = guard.logger.warning

    def spy_warning(msg, **kwargs):
        warnings.append(str(msg))
        original_warning(msg, **kwargs)

    monkeypatch.setattr(guard.logger, "warning", spy_warning)

    assert ensure_sqlite_ready(settings, bypass=True) == "bypass_opt_in"
    assert not (home / "data").exists()
    assert any("bypass" in w.lower() for w in warnings)
