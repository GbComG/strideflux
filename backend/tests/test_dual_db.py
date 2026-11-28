"""双数据库兼容改造的针对性验收测试（SQLite / MySQL 通用 + 迁移等价性）。

约定：
- 与具体后端无关的用例在两种 DATABASE_URL 下都必须通过；
- `sqlite_only` 标记的用例只在当前测试库是 SQLite 时执行；
- MySQL DDL / 迁移 SQL 的快照比对在任何后端下都执行（纯编译 + 离线 SQL，不连库）。
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import time
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex, CreateTable

BACKEND = pathlib.Path(__file__).resolve().parents[1]
FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures"
IS_SQLITE = str(os.environ.get("DATABASE_URL", "")).startswith("sqlite")

sqlite_only = pytest.mark.skipif(not IS_SQLITE, reason="仅在 SQLite 测试库下执行")


def _alembic_sql(url: str, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "DATABASE_URL": url, "PYTHONIOENCODING": "utf-8"}
    return subprocess.run([sys.executable, "-m", "alembic", *args],
                          cwd=str(BACKEND), env=env, capture_output=True)


# ---------------------------------------------------------------------------
# 1. MySQL DDL / 迁移 SQL 零差异（任何后端都跑）
# ---------------------------------------------------------------------------
def test_mysql_model_ddl_matches_snapshot() -> None:
    sys.path.insert(0, str(BACKEND))
    from app.models.base import Base
    import app.models.activity  # noqa: F401
    import app.models.agent  # noqa: F401
    import app.models.source  # noqa: F401
    import app.models.user  # noqa: F401

    snapshot = json.loads((FIXTURES / "mysql_schema_snapshot.json").read_text(encoding="utf-8"))
    snapshot.update(json.loads((FIXTURES / "mysql_agent_schema_snapshot.json").read_text(encoding="utf-8")))
    snapshot.update(json.loads((FIXTURES / "mysql_training_memory_schema_snapshot.json").read_text(encoding="utf-8")))
    snapshot.update(json.loads((FIXTURES / "mysql_training_plan_schema_snapshot.json").read_text(encoding="utf-8")))
    snapshot.update(json.loads((FIXTURES / "mysql_agent_budget_schema_snapshot.json").read_text(encoding="utf-8")))
    snapshot.update(json.loads((FIXTURES / "mysql_model_routing_schema_snapshot.json").read_text(encoding="utf-8")))
    snapshot.update(json.loads((FIXTURES / "mysql_agent_currencies_schema_snapshot.json").read_text(encoding="utf-8")))
    current: dict[str, str] = {}
    for name in sorted(Base.metadata.tables):
        table = Base.metadata.tables[name]
        chunks = [str(CreateTable(table).compile(dialect=mysql.dialect())).strip()]
        for index in sorted(table.indexes, key=lambda i: i.name or ""):
            chunks.append(str(CreateIndex(index).compile(dialect=mysql.dialect())).strip())
        current[name] = "\n".join(chunks)

    assert sorted(current) == sorted(snapshot)
    differing = [name for name in snapshot if snapshot[name] != current[name]]
    assert differing == [], f"MySQL DDL 与改造前快照不一致：{differing}"


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def test_mysql_migration_sql_matches_baseline() -> None:
    url = "mysql+pymysql://u:p@127.0.0.1:3307/runnerdata_test?charset=utf8mb4"
    result = _alembic_sql(url, "upgrade", "0003_phase1_core_schema", "--sql")
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")[-800:]

    fixture_raw = (FIXTURES / "mysql_migration_baseline.sql").read_bytes()
    # 基线文件必须是纯 LF：Windows 文本模式写入会把已有的 CRLF 再翻译一次，产生 \r\r\n，
    # 那种损坏不能被归一化掩盖（真实内容差异也不该被掩盖）。
    assert b"\r\r\n" not in fixture_raw, "基线文件出现 \\r\\r\\n（文本模式重复换行），请以二进制方式重写"
    baseline = _normalize_newlines(fixture_raw.decode("utf-8"))
    produced = _normalize_newlines(result.stdout.decode("utf-8"))
    assert produced == baseline, "MySQL 离线迁移 SQL 与改造前基线不一致"


def test_mysql_agent_revision_is_additive() -> None:
    url = "mysql+pymysql://u:p@127.0.0.1:3307/runnerdata_test?charset=utf8mb4"
    result = _alembic_sql(url, "upgrade", "0003_phase1_core_schema:0004_agent_conversations", "--sql")
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")[-800:]
    ddl = result.stdout.decode("utf-8")
    statements = [line.rstrip(";") for line in ddl.splitlines() if line.startswith(("ALTER ", "CREATE ", "DROP "))]
    assert statements == [
        "ALTER TABLE agent_conversations ADD COLUMN active_request_key VARCHAR(36)",
        "ALTER TABLE agent_conversations ADD COLUMN lease_until DATETIME",
        "ALTER TABLE agent_messages ADD COLUMN request_key VARCHAR(36)",
        "ALTER TABLE agent_messages ADD COLUMN state VARCHAR(16)",
        "ALTER TABLE agent_tool_calls ADD COLUMN execution_state VARCHAR(16)",
        "ALTER TABLE agent_tool_calls ADD COLUMN started_at DATETIME",
        "CREATE INDEX idx_agent_msg_page ON agent_messages (conversation_id, id)",
        "CREATE UNIQUE INDEX ux_agent_msg_request ON agent_messages (conversation_id, request_key, `role`)",
    ]


# ---------------------------------------------------------------------------
# 2. SQLite 迁移链（仅 SQLite 测试库）
# ---------------------------------------------------------------------------
def _sqlite_temp_url(name: str) -> str:
    if os.environ.get("RUNNERDATA_SQLITE_TEST_ISOLATED") == "1":
        # 与当前会话主测试库同目录，避免覆盖历史迁移测试文件。
        path = pathlib.Path(os.environ["DATABASE_URL"].split("sqlite:///", 1)[1]).parent / name
    else:
        path = BACKEND / "tmp_pytest" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    return f"sqlite:///{path.as_posix()}"


def test_sqlite_upgrade_head_creates_all_tables() -> None:
    from app.core.db import engine

    if not IS_SQLITE:
        pytest.skip("仅在 SQLite 测试库下执行")
    with engine.connect() as conn:
        tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        index_sql = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE type='index' AND name='uk_job_running'")
        ).scalar()
        fk_rows = conn.execute(text("PRAGMA foreign_key_list(imported_files)")).fetchall()

    expected = {
        "activities", "activity_laps", "activity_sources", "activity_streams",
        "agent_conversations", "agent_messages", "agent_tool_calls", "alembic_version",
        "computed_metrics", "daily_health", "data_sources", "imported_files",
        "metric_definitions", "sync_events", "sync_jobs", "user_profiles",
        "user_settings", "users", "vendor_metrics",
        "training_profile_facts", "training_goals", "training_reviews",
        "training_plans", "training_plan_weeks", "training_plan_sessions",
        "agent_action_confirmations", "agent_action_events", "agent_usage", "agent_budget_counters",
        "model_profiles", "model_routes", "sqlite_sequence",
    }
    assert tables == expected
    assert version == "0012_agent_currencies"
    assert index_sql is not None and "WHERE status = 'running'" in index_sql
    assert any(row[2] == "users" and row[6] == "CASCADE" for row in fk_rows)


@sqlite_only
def test_sqlite_downgrade_then_upgrade_roundtrip() -> None:
    url = _sqlite_temp_url("roundtrip.db")
    assert _alembic_sql(url, "upgrade", "head").returncode == 0
    assert _alembic_sql(url, "downgrade", "base").returncode == 0
    result = _alembic_sql(url, "upgrade", "head")
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")[-800:]

    engine = create_engine(url, future=True)
    with engine.connect() as conn:
        tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
    engine.dispose()
    assert {"activities", "sync_jobs", "users", "alembic_version"} <= tables


@sqlite_only
def test_sqlite_upgrade_keeps_existing_rows() -> None:
    url = _sqlite_temp_url("history.db")
    assert _alembic_sql(url, "upgrade", "32787f496365").returncode == 0

    engine = create_engine(url, future=True)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (username, is_active) VALUES ('legacy', 1)"))
    engine.dispose()

    result = _alembic_sql(url, "upgrade", "head")
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")[-800:]

    engine = create_engine(url, future=True)
    with engine.connect() as conn:
        kept = conn.execute(text("SELECT COUNT(*) FROM users WHERE username='legacy'")).scalar()
    engine.dispose()
    assert kept == 1


@sqlite_only
def test_sqlite_pragmas_active() -> None:
    from app.core.db import engine

    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert conn.execute(text("PRAGMA busy_timeout")).scalar() == 30000


# ---------------------------------------------------------------------------
# 3. 双库通用 CRUD / 隔离 / 幂等 / 回滚 / 级联 / updated_at
# ---------------------------------------------------------------------------
def test_activity_crud(db, seeded_user) -> None:
    from app.repository import activities as act_repo
    from app.schemas.activity import ActivityCreate, ActivityPatch

    created = act_repo.create_activity(
        seeded_user.id, db,
        ActivityCreate(activity_type="run",
                       started_at=datetime(2026, 11, 17, 8, 0, tzinfo=UTC),
                       tz_offset_min=480, duration_s=1800, distance_m=5000),
    )
    db.commit()
    assert created.id == 1

    fetched = act_repo.get_activity(seeded_user.id, db, created.id)
    assert fetched is not None and fetched.distance_m == 5000

    patched = act_repo.update_activity(
        seeded_user.id, db, created.id, ActivityPatch(title="晨跑"))
    db.commit()
    assert patched is not None and patched.title == "晨跑"

    assert act_repo.soft_delete_activity(seeded_user.id, db, created.id) is True
    db.commit()
    assert act_repo.get_activity(seeded_user.id, db, created.id) is None


def test_user_isolation(db, seeded_user, second_user) -> None:
    from app.models.activity import Activity

    db.add(Activity(user_id=seeded_user.id, activity_type="run",
                    started_at=datetime(2026, 11, 17, 8, 0), tz_offset_min=480,
                    duration_s=600, distance_m=1000))
    db.add(Activity(user_id=second_user.id, activity_type="run",
                    started_at=datetime(2026, 11, 17, 9, 0), tz_offset_min=480,
                    duration_s=600, distance_m=1000))
    db.commit()

    from app.repository import activities as act_repo
    from app.schemas.activity import ActivityQuery

    mine = act_repo.list_activities(seeded_user.id, db, ActivityQuery())
    theirs = act_repo.list_activities(second_user.id, db, ActivityQuery())
    assert mine[1] == 1 and theirs[1] == 1
    assert {a.user_id for a in mine[0]} == {seeded_user.id}


def test_activity_source_is_idempotent(db, seeded_user) -> None:
    from app.models.activity import Activity, ActivitySource

    activity = Activity(user_id=seeded_user.id, activity_type="run",
                        started_at=datetime(2026, 11, 17, 8, 0), tz_offset_min=480,
                        duration_s=600, distance_m=1000)
    db.add(activity)
    db.commit()

    db.add(ActivitySource(activity_id=activity.id, user_id=seeded_user.id,
                          source_type="coros_mcp", source_record_id="rec-1",
                          started_at=activity.started_at))
    db.commit()

    db.add(ActivitySource(activity_id=activity.id, user_id=seeded_user.id,
                          source_type="coros_mcp", source_record_id="rec-1",
                          started_at=activity.started_at))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

    assert db.execute(text("SELECT COUNT(*) FROM activity_sources")).scalar() == 1


def test_transaction_rollback_leaves_nothing(db, seeded_user) -> None:
    from app.models.activity import Activity

    db.add(Activity(user_id=seeded_user.id, activity_type="run",
                    started_at=datetime(2026, 11, 17, 8, 0), tz_offset_min=480,
                    duration_s=600, distance_m=1000))
    db.flush()
    db.rollback()
    assert db.execute(text("SELECT COUNT(*) FROM activities")).scalar() == 0


def test_foreign_key_cascade_on_user_delete(db, seeded_user) -> None:
    from app.models.activity import Activity, ActivitySource
    from app.models.user import User

    activity = Activity(user_id=seeded_user.id, activity_type="run",
                        started_at=datetime(2026, 11, 17, 8, 0), tz_offset_min=480,
                        duration_s=600, distance_m=1000)
    db.add(activity)
    db.commit()
    db.add(ActivitySource(activity_id=activity.id, user_id=seeded_user.id,
                          source_type="coros_mcp", source_record_id="rec-1",
                          started_at=activity.started_at))
    db.commit()

    db.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": seeded_user.id})
    db.commit()
    assert db.execute(text("SELECT COUNT(*) FROM activities")).scalar() == 0
    assert db.execute(text("SELECT COUNT(*) FROM activity_sources")).scalar() == 0
    assert isinstance(User, type)


def test_updated_at_refreshes_for_orm_and_core(db, seeded_user) -> None:
    """updated_at 必须在 ORM 写入与 Core 写入后都被刷新。

    两库的时间戳精度都是秒级，所以每次改动之间 sleep > 1s；断言用严格大于，
    这样一旦 onupdate 失效（时间戳保持原值）测试必然失败，而不是用 ">=" 假装通过。
    """
    from app.models.activity import Activity

    activity = Activity(user_id=seeded_user.id, activity_type="run",
                        started_at=datetime(2026, 11, 17, 8, 0), tz_offset_min=480,
                        duration_s=600, distance_m=1000)
    db.add(activity)
    db.commit()

    def read_updated_at() -> datetime:
        return db.execute(
            select(Activity.updated_at).where(Activity.id == activity.id)
        ).scalar_one()

    first = read_updated_at()

    time.sleep(1.2)
    activity.title = "ORM 更新"
    db.commit()
    second = read_updated_at()
    assert second > first, f"ORM 更新后 updated_at 未刷新（{first} -> {second}）"

    time.sleep(1.2)
    db.execute(update(Activity).where(Activity.id == activity.id).values(title="Core 更新"))
    db.commit()
    third = read_updated_at()
    assert third > second, f"Core 更新后 updated_at 未刷新（{second} -> {third}）"


# ---------------------------------------------------------------------------
# 4. 同步任务互斥（数据库级不变量）
# ---------------------------------------------------------------------------
@sqlite_only
def test_second_running_job_is_rejected_by_database(db, seeded_user) -> None:
    """SQLite 专属：uk_job_running 局部唯一索引兜底（MySQL 由 FOR UPDATE 保证，无此索引）。"""

    from app.models.source import DataSource, SyncJob

    source = DataSource(user_id=seeded_user.id, source_type="coros_mcp", name="probe")
    db.add(source)
    db.commit()

    db.add(SyncJob(user_id=seeded_user.id, data_source_id=source.id,
                   trigger_type="manual", status="running"))
    db.commit()

    db.add(SyncJob(user_id=seeded_user.id, data_source_id=source.id,
                   trigger_type="manual", status="running"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

    # 同数据源允许多条非 running 历史任务
    db.add(SyncJob(user_id=seeded_user.id, data_source_id=source.id,
                   trigger_type="manual", status="failed"))
    db.add(SyncJob(user_id=seeded_user.id, data_source_id=source.id,
                   trigger_type="manual", status="succeeded"))
    db.commit()
    assert db.execute(text("SELECT COUNT(*) FROM sync_jobs")).scalar() == 3


def test_sync_service_returns_conflict_when_job_running(db, seeded_user) -> None:
    from app.core.errors import ConflictError
    from app.models.source import DataSource, SyncJob
    from app.services.sync import SyncRequest, SyncService

    source = DataSource(user_id=seeded_user.id, source_type="coros_mcp", name="probe")
    db.add(source)
    db.commit()
    db.add(SyncJob(user_id=seeded_user.id, data_source_id=source.id,
                   trigger_type="manual", status="running"))
    db.commit()

    with pytest.raises(ConflictError) as excinfo:
        SyncService().run_sync(seeded_user.id, db,
                               SyncRequest(data_source_id=source.id, trigger_type="manual"))
    assert excinfo.value.status_code == 409
    assert db.execute(text("SELECT COUNT(*) FROM sync_jobs")).scalar() == 1


@sqlite_only
def test_pending_to_running_update_is_guarded(db, seeded_user) -> None:
    """真实代码路径是 create(pending) → mark_running(UPDATE)，这里断言 UPDATE 同样被拦。"""
    from app.models.source import DataSource, SyncJob

    source = DataSource(user_id=seeded_user.id, source_type="coros_mcp", name="probe")
    db.add(source)
    db.commit()
    db.add(SyncJob(user_id=seeded_user.id, data_source_id=source.id,
                   trigger_type="manual", status="running"))
    pending = SyncJob(user_id=seeded_user.id, data_source_id=source.id,
                      trigger_type="manual", status="pending")
    db.add(pending)
    db.commit()

    pending.status = "running"
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


@sqlite_only
def test_two_connections_race_yields_single_running_job(db, seeded_user) -> None:
    """真并发：两个独立连接/线程同时写入，最终恰好一条 running 任务。"""
    import threading

    from app.core.db import engine as app_engine

    from app.models.source import DataSource

    source = DataSource(user_id=seeded_user.id, source_type="coros_mcp", name="probe")
    db.add(source)
    db.commit()
    db_url = str(app_engine.url)

    barrier = threading.Barrier(2)
    results: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        engine = create_engine(db_url, connect_args={"timeout": 30, "check_same_thread": False},
                              future=True)
        try:
            with engine.begin() as conn:
                barrier.wait(timeout=10)
                try:
                    conn.execute(
                        text("INSERT INTO sync_jobs (user_id, data_source_id, trigger_type, status) "
                             "VALUES (:u, :d, 'manual', 'running')"),
                        {"u": seeded_user.id, "d": source.id},
                    )
                    outcome = "inserted"
                except IntegrityError:
                    outcome = "conflict"
            with lock:
                results.append(outcome)
        finally:
            engine.dispose()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert sorted(results) == ["conflict", "inserted"], results
    assert db.execute(
        text("SELECT COUNT(*) FROM sync_jobs WHERE status='running'")
    ).scalar() == 1
