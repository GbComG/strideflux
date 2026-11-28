"""Stage B 专用测试夹具：仓库外临时根 + 真实 Alembic 子进程。

本目录不替换 backend/tests/conftest.py，不参与全量 pytest 的默认发现；
测试必须显式提供 RUNNERDATA_TEST_TMP，否则在收集阶段失败。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from sqlalchemy.engine import URL

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _require_test_root() -> Path:
    raw = os.environ.get("RUNNERDATA_TEST_TMP")
    if not raw:
        raise RuntimeError("RUNNERDATA_TEST_TMP 未设置；Stage B 测试禁止回退到仓库内目录")
    root = Path(raw)
    if not root.is_absolute():
        raise RuntimeError("RUNNERDATA_TEST_TMP 必须是绝对路径")
    if not root.parent.exists():
        raise RuntimeError(f"RUNNERDATA_TEST_TMP 的父目录不存在: {root.parent}")
    root.mkdir(parents=True, exist_ok=True)
    probe = root / ".runnerdata-write-probe"
    probe.write_text("ok", encoding="utf-8")
    if probe.read_text(encoding="utf-8") != "ok":
        raise RuntimeError("RUNNERDATA_TEST_TMP 读写校验失败")
    probe.unlink()
    return root


TEST_ROOT = _require_test_root()
tempfile.tempdir = str(TEST_ROOT)


def sqlite_url(path: Path) -> str:
    return str(URL.create("sqlite+pysqlite", database=str(path)))


def alembic_env(db_path: Path, home: Path | None = None, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = sqlite_url(db_path)
    env["RUNNERDATA_HOME"] = str(home or db_path.parent.parent)
    env["APP_ENV"] = "dev"
    env["PYTHONPATH"] = str(BACKEND_DIR)
    env["PYTHONUNBUFFERED"] = "1"
    if extra:
        env.update(extra)
    return env


def run_alembic(db_path: Path, *args: str, home: Path | None = None, extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
        cwd=BACKEND_DIR,
        env=alembic_env(db_path, home, extra),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


@pytest.fixture
def migrated_db(tmp_path: Path) -> Path:
    """真实 Alembic 迁移到 head 的临时数据库。"""
    home = tmp_path / "home"
    db_path = home / "data" / "runnerdata.db"
    result = run_alembic(db_path, "upgrade", "head", home=home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert db_path.is_file() and db_path.stat().st_size > 0
    return db_path
