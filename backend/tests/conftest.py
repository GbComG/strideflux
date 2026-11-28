"""pytest 全局夹具：独立测试库 + 迁移 + 事务隔离。

原则：
- 测试库 `runnerdata_test` 与开发库分离，避免污染 dev 数据；
- 用 Alembic `upgrade head` 建表（顺带验证迁移可用），不手工 create_all；
- 每个测试前清空业务表（保留 alembic_version）。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent
TEST_DB = "runnerdata_test"

# 本机 TEMP 目录在受限执行环境下不可写时，`tempfile.gettempdir()` 会回落到当前工作目录，
# 于是 pytest 捕获与上传分片都会在 backend/ 根目录留下随机命名的 `tmp*` 文件。
# 这里在导入阶段就把标准库临时目录固定到仓库内已被 .gitignore 覆盖的 `backend/tmp_pytest/`。
_TMP_ROOT = BACKEND_DIR / "tmp_pytest"
_TMP_ROOT.mkdir(parents=True, exist_ok=True)
tempfile.tempdir = str(_TMP_ROOT)


def _base_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        env_file = PROJECT_ROOT / ".env"
        if env_file.exists():
            for line in env_file.read_text(encoding="utf-8").splitlines():
                if line.startswith("DATABASE_URL="):
                    url = line.split("=", 1)[1].strip()
                    break
    if not url:
        raise RuntimeError("未找到 DATABASE_URL，无法准备测试库")
    return url


_RAW_URL = _base_url()
_IS_SQLITE = _RAW_URL.startswith("sqlite")


def _test_url(url: str) -> str:
    """测试库地址：MySQL 用独立 `runnerdata_test`；SQLite 用 tmp_pytest 下的独立文件。"""
    if _IS_SQLITE:
        if (os.environ.get("RUNNERDATA_AGENT_A_TEST") == "1"
                or os.environ.get("RUNNERDATA_SQLITE_TEST_ISOLATED") == "1"):
            isolated = Path(tempfile.mkdtemp(prefix="agent_a_", dir=_TMP_ROOT))
            return f"sqlite:///{(isolated / 'test.db').as_posix()}"
        return f"sqlite:///{(BACKEND_DIR / 'tmp_pytest' / 'test_runnerdata.db').as_posix()}"
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path=f"/{TEST_DB}"))


TEST_DATABASE_URL = _test_url(_RAW_URL)
# 必须在导入 app.* 之前写入环境变量：config.get_settings 有缓存
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ.setdefault("APP_ENV", "test")
# 沙箱/开发机可能预设 COROS 代理或系统代理（指向未监听端口）。必须在任何 app.* 导入之前
# 清掉，否则 settings 缓存里会留下死代理，OAuth 回环、本地 HTTP 审计等用例全部误红。
# 需要验证代理行为的用例自行用 monkeypatch 设置。
for _proxy_env in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                   "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_proxy_env, None)
# RUNNERDATA_COROS_PROXY 的默认值会回读 Windows 用户级环境变量（Explorer 环境块），
# 只 pop 进程变量无效；这里显式置空，让字段校验把它归一为 None（测试一律直连回环）。
os.environ["RUNNERDATA_COROS_PROXY"] = ""
# 仍显式声明本地回环直连，避免 Windows 系统代理（WinINET/Clash 等）把 127.0.0.1 也代理走。
os.environ["NO_PROXY"] = "127.0.0.1,localhost,::1"
os.environ["no_proxy"] = os.environ["NO_PROXY"]

sys.path.insert(0, str(BACKEND_DIR))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402


def _ensure_database() -> None:
    if TEST_DATABASE_URL.startswith("sqlite"):
        # SQLite：删掉上一次的测试库文件，保证从空库 + 正式迁移开始。
        db_path = Path(TEST_DATABASE_URL.split("sqlite:///", 1)[1])
        db_path.parent.mkdir(parents=True, exist_ok=True)
        db_path.unlink(missing_ok=True)
        return

    import pymysql  # 仅 MySQL 测试路径需要

    parts = urlsplit(TEST_DATABASE_URL)
    conn = pymysql.connect(
        host=parts.hostname,
        port=parts.port or 3306,
        user=parts.username,
        password=parts.password or "",
        charset="utf8mb4",
        autocommit=True,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{TEST_DB}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
            )
    finally:
        conn.close()


def _run_migrations() -> None:
    env = {**os.environ, "DATABASE_URL": TEST_DATABASE_URL}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"测试库迁移失败:\n{result.stdout}\n{result.stderr}")


@pytest.fixture(scope="session", autouse=True)
def prepared_database() -> None:
    """所有后端测试都用真实 Alembic 迁移建库（与生产结构一致）。

    2026-11-20 变更：SQLite 测试曾用 metadata-copy 建表绕过迁移，导致
    `uk_job_running` 等「仅迁移创建」的索引缺失，启动门禁以 INDEX_MISSING
    拒绝启动，180 个用例 setup error。迁移链在本机已验证可用，故统一改回
    `alembic upgrade head`，测试库结构与正式库完全同源。
    """
    _ensure_database()
    _run_migrations()


@pytest.fixture(scope="session")
def client() -> TestClient:
    from app.main import create_app

    with TestClient(create_app()) as test_client:
        yield test_client


@pytest.fixture()
def db():
    from app.core.db import SessionLocal

    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


# 当前迁移链的业务表（`alembic_version` 属物理表、不参与清库）。
# 顺序仍为「子表先删」：computed_metrics 引用 activities(CASCADE) 与
# metric_definitions(RESTRICT)，故必须排在两者之前；metric_definitions 紧随其后。
_TABLES = [
    "model_routes",
    "model_profiles",
    "agent_usage",
    "agent_budget_counters",
    "agent_action_events",
    "agent_action_confirmations",
    "training_plan_sessions",
    "training_plan_weeks",
    "training_plans",
    "training_reviews",
    "training_goals",
    "training_profile_facts",
    "agent_tool_calls",
    "agent_messages",
    "agent_conversations",
    "sync_events",
    "sync_jobs",
    "activity_streams",
    "activity_laps",
    "activity_sources",
    "computed_metrics",
    "daily_health",
    "vendor_metrics",
    "metric_definitions",
    "activities",
    "imported_files",
    "data_sources",
    "user_settings",
    "user_profiles",
    "users",
]


@pytest.fixture(autouse=True)
def clean_tables(db):
    if TEST_DATABASE_URL.startswith("sqlite"):
        # SQLite 没有 TRUNCATE；_TABLES 已按"子表先删"排序，FK ON 下顺序删除即可。
        # 注意：不要在会话里切 PRAGMA foreign_keys——SQLite 在事务内会忽略该 PRAGMA。
        for table in _TABLES:
            db.execute(text(f'DELETE FROM "{table}"'))
    else:
        db.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        for table in _TABLES:
            db.execute(text(f"TRUNCATE TABLE `{table}`"))
        db.execute(text("SET FOREIGN_KEY_CHECKS=1"))
    db.commit()
    yield


@pytest.fixture()
def seeded_user(db):
    from app.repository import users as users_repo

    user = users_repo.ensure_default_user(1, db, username="runner")
    db.commit()
    return user


@pytest.fixture()
def second_user(db):
    from app.models.user import User

    user = User(id=2, username="intruder", is_active=1)
    db.add(user)
    db.commit()
    return user
