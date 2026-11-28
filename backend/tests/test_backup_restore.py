"""Phase 0：SQLite 备份 / 校验 / 恢复服务测试（隔离库）。

覆盖目标（与 Phase 0 验收标准对齐）：
- 一致性备份落盘 + 清单字段齐全（sha256/大小/Schema 版本/逐表行数）；
- 备份可校验（integrity_check / foreign_key_check / 版本 / 行数 / sha256）；
- 篡改备份必被发现；
- 恢复拒绝覆盖正式库与已存在文件；
- 恢复往返：sha256 不变、版本一致、逐表行数一致、外键无异常；
- 正式库备份需显式确认。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

import pytest

from app.services import backup_service as bs

_REQUEST_KEY = "00000000-0000-4000-8000-000000000001"

pytestmark = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL", "").startswith("sqlite:///"),
    reason="备份/恢复服务只支持 SQLite 桌面库，MySQL 全量回归跳过",
)


def _active_db_path() -> Path:
    url = os.environ.get("DATABASE_URL", "")
    assert url.startswith("sqlite:///"), f"本组测试只跑 SQLite 隔离库，当前 DATABASE_URL={url}"
    return Path(url.split("sqlite:///", 1)[1])


def _ddl_snapshot(path: Path) -> list[str]:
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=30)
    try:
        rows = connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type, name"
        ).fetchall()
        return [f"{row[0]}|{row[1]}|{row[2]}|{row[3]}" for row in rows]
    finally:
        connection.close()


@pytest.fixture()
def populated_db(db, seeded_user):
    """写入代表性业务数据：活动 + 来源 + 分段 + 流 + Agent 会话/消息，并提交入库。"""
    from app.models.activity import Activity, ActivityLap, ActivitySource, ActivityStream
    from app.models.agent import AgentConversation, AgentMessage, AgentToolCall

    started = datetime(2026, 11, 1, 0, 0, 0)
    activity = Activity(
        user_id=seeded_user.id,
        activity_type="run",
        started_at=started,
        tz_offset_min=480,
        duration_s=3600,
        moving_duration_s=3500,
        distance_m=10000.0,
        avg_pace_s_per_km=360.0,
        avg_hr=150,
        max_hr=175,
        title="phase0 drill run",
    )
    db.add(activity)
    db.flush()

    db.add(
        ActivitySource(
            activity_id=activity.id,
            user_id=seeded_user.id,
            source_type="manual",
            source_record_id="drill-1",
            started_at=started,
            payload_hash="a" * 64,
            raw_payload={"note": "phase0"},
        )
    )
    db.add(ActivityLap(activity_id=activity.id, lap_index=1, distance_m=5000.0, duration_s=1800, avg_hr=150))
    db.add(ActivityStream(activity_id=activity.id, stream_type="hr", sample_index=0, t_offset_s=0, value=140))
    conversation = AgentConversation(user_id=seeded_user.id, title="phase0 drill")
    db.add(conversation)
    db.flush()
    db.add(
        AgentMessage(
            conversation_id=conversation.id, role="user", content="phase0 backup drill",
            request_key=_REQUEST_KEY, state="completed",
        )
    )
    assistant = AgentMessage(
        conversation_id=conversation.id, role="assistant", content="drill reply",
        request_key=_REQUEST_KEY, state="completed",
    )
    db.add(assistant)
    db.flush()
    db.add(
        AgentToolCall(
            message_id=assistant.id, tool_name="stats_compute", status="ok",
            execution_state="ok", started_at=started,
        )
    )
    db.commit()
    return _active_db_path()


def test_create_backup_and_manifest(populated_db, tmp_path):
    result = bs.create_backup(populated_db, tmp_path / "backups", label="unit")

    assert result.file_path.exists()
    assert result.file_path.suffix == ".db"
    assert result.manifest_path.exists()
    assert result.size_bytes == result.file_path.stat().st_size
    assert len(result.sha256) == 64
    assert result.schema_version
    assert set(result.table_counts) == set(bs.BUSINESS_TABLES) | {
        "training_profile_facts", "training_goals", "training_reviews",
        "training_plans", "training_plan_weeks", "training_plan_sessions",
        "agent_action_confirmations", "agent_action_events", "agent_usage", "agent_budget_counters",
        "model_profiles", "model_routes",
    }
    assert result.table_counts["activities"] >= 1
    assert result.table_counts["activity_sources"] >= 1
    assert result.method in {"vacuum_into", "backup_api"}

    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert manifest["sha256"] == result.sha256
    assert manifest["table_counts"] == result.table_counts
    assert manifest["schema_version"] == result.schema_version
    assert manifest["created_at"]
    assert manifest["tool_version"] == bs.BACKUP_TOOL_VERSION
    assert not list((tmp_path / "backups").glob("*.partial")), "不得留下半成品"


def test_backup_verify_ok(populated_db, tmp_path):
    result = bs.create_backup(populated_db, tmp_path / "backups")
    report = bs.verify_backup(result.file_path)

    assert report.ok, [c for c in report.checks if not c["ok"]]
    assert report.integrity_check.lower() == "ok"
    assert report.foreign_key_violations == 0
    assert report.sha256 == result.sha256
    assert report.schema_version == result.schema_version
    assert report.table_counts == result.table_counts
    names = {item["name"] for item in report.checks}
    assert {"sha256", "integrity_check", "foreign_key_check", "schema_version", "schema_structure", "table_counts"} <= names


def test_backup_rejects_missing_source(tmp_path):
    with pytest.raises(bs.BackupError) as exc:
        bs.create_backup(tmp_path / "nope.db", tmp_path / "backups")
    assert exc.value.code == "SOURCE_MISSING"


def test_verify_detects_tampered_backup(populated_db, tmp_path):
    result = bs.create_backup(populated_db, tmp_path / "backups")
    tampered = tmp_path / "tampered.db"
    shutil.copyfile(result.file_path, tampered)

    raw = bytearray(tampered.read_bytes())
    # 改中间页的一个字节：integrity_check 不保证能定位到该字节，
    # 但 SHA256 必须与备份清单不一致，整体校验必须判为“未通过”。
    raw[len(raw) // 2] = (raw[len(raw) // 2] + 1) % 256
    tampered.write_bytes(bytes(raw))

    report = bs.verify_backup(tampered, expected_sha256=result.sha256)
    assert report.ok is False
    assert any(item["name"] == "manifest_sha256" and not item["ok"] for item in report.checks)


def test_restore_refuses_active_db_and_existing_target(populated_db, tmp_path):
    result = bs.create_backup(populated_db, tmp_path / "backups")

    with pytest.raises(bs.BackupError) as exc:
        bs.restore_backup(result.file_path, populated_db, active_db_path=populated_db)
    assert exc.value.code == "REFUSE_OVERWRITE_ACTIVE_DB"

    existing = tmp_path / "existing.db"
    existing.write_bytes(b"not a database")
    with pytest.raises(bs.BackupError) as exc2:
        bs.restore_backup(result.file_path, existing)
    assert exc2.value.code == "TARGET_EXISTS"
    assert existing.read_bytes() == b"not a database", "拒绝时不得改动目标文件"


def test_restore_roundtrip(populated_db, tmp_path):
    result = bs.create_backup(populated_db, tmp_path / "backups")
    target = tmp_path / "restored" / "restored.db"

    restored = bs.restore_backup(result.file_path, target, active_db_path=populated_db)

    assert target.exists()
    assert restored.sha256 == result.sha256, "恢复后文件必须与备份逐字节一致"
    assert restored.schema_version == result.schema_version
    assert restored.table_counts == result.table_counts
    assert restored.integrity_check.lower() == "ok"
    assert restored.foreign_key_violations == 0
    assert _ddl_snapshot(target) == _ddl_snapshot(result.file_path), "表/索引定义必须一致"
    with closing(sqlite3.connect(f"{target.as_uri()}?mode=ro", uri=True)) as connection:
        turn = connection.execute(
            "SELECT role, state, request_key, content FROM agent_messages WHERE request_key = ? ORDER BY id",
            (_REQUEST_KEY,),
        ).fetchall()
        audit = connection.execute(
            "SELECT tool_name, execution_state, started_at FROM agent_tool_calls "
            "JOIN agent_messages ON agent_messages.id = agent_tool_calls.message_id "
            "WHERE role = 'assistant' AND request_key = ?",
            (_REQUEST_KEY,),
        ).fetchone()
    assert turn == [
        ("user", "completed", _REQUEST_KEY, "phase0 backup drill"),
        ("assistant", "completed", _REQUEST_KEY, "drill reply"),
    ]
    assert audit is not None
    assert audit[:2] == ("stats_compute", "ok")
    assert datetime.fromisoformat(audit[2]) == datetime(2026, 11, 1)
    assert not list((tmp_path / "restored").glob("*.restoring")), "不得留下恢复中间文件"


@pytest.mark.parametrize(
    ("ddl", "expected_error"),
    [
        ("ALTER TABLE agent_conversations DROP COLUMN active_request_key", "COLUMN_MISSING"),
        ("DROP INDEX idx_agent_msg_page", "INDEX_MISSING"),
    ],
)
def test_restore_rejects_invalid_agent_structure_with_valid_hash(populated_db, tmp_path, ddl, expected_error):
    backup = bs.create_backup(populated_db, tmp_path / "backups")
    damaged = tmp_path / "damaged.db"
    shutil.copyfile(backup.file_path, damaged)
    with closing(sqlite3.connect(damaged)) as connection, connection:
        connection.execute(ddl)

    digest = bs.sha256_of(damaged)
    report = bs.verify_backup(damaged, expected_sha256=digest)
    checks = {check["name"]: check for check in report.checks}
    assert report.schema_version == "0012_agent_currencies"
    assert checks["manifest_sha256"]["ok"]
    assert checks["integrity_check"]["ok"]
    assert checks["foreign_key_check"]["ok"]
    assert checks["table_counts"]["ok"]
    assert not checks["schema_structure"]["ok"]
    assert expected_error in checks["schema_structure"]["value"]
    assert not report.ok

    target = tmp_path / "restore-target" / "restored.db"
    with pytest.raises(bs.BackupError) as exc:
        bs.restore_backup(damaged, target, expected_sha256=digest)
    assert exc.value.code == "BACKUP_INVALID"
    assert not target.parent.exists()


def test_restore_accepts_valid_previous_revision(tmp_path):
    source = tmp_path / "legacy.db"
    revision = "0003_phase1_core_schema"
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", revision],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "DATABASE_URL": f"sqlite:///{source.as_posix()}"},
        check=True,
    )

    backup = bs.create_backup(source, tmp_path / "backups")
    target = tmp_path / "restored.db"
    restored = bs.restore_backup(backup.file_path, target)
    assert restored.schema_version == revision
    assert restored.sha256 == backup.sha256


def test_verify_without_manifest_is_not_ok(populated_db, tmp_path):
    """没有清单、也没有显式 sha256 时，sha256 无从核对 → 必须按"未通过"处理。"""
    result = bs.create_backup(populated_db, tmp_path / "backups")
    orphan = tmp_path / "orphan.db"
    shutil.copyfile(result.file_path, orphan)

    report = bs.verify_backup(orphan)
    assert report.ok is False
    assert any(item["name"] == "sha256_reference" and not item["ok"] for item in report.checks)

    report_with_sha = bs.verify_backup(orphan, expected_sha256=result.sha256)
    assert report_with_sha.ok is True


def test_backup_never_overwrites_existing(populated_db, tmp_path, monkeypatch):
    """同一秒内连续备份两次：不得覆盖，第二份带 -1 后缀，两份内容独立可校验。"""
    from datetime import UTC, datetime as real_datetime
    from types import SimpleNamespace

    fixed = real_datetime(2026, 11, 20, 10, 30, 0, tzinfo=UTC)
    monkeypatch.setattr(bs, "datetime", SimpleNamespace(now=lambda tz=None: fixed))

    first = bs.create_backup(populated_db, tmp_path / "backups", label="twice")
    second = bs.create_backup(populated_db, tmp_path / "backups", label="twice")
    assert first.file_path.name == "runnerdata-20261120-103000-twice.db"
    assert second.file_path.name == "runnerdata-20261120-103000-twice-1.db"
    assert first.file_path.exists() and second.file_path.exists()
    assert bs.verify_backup(first.file_path).ok
    assert bs.verify_backup(second.file_path).ok
    assert first.sha256 == second.sha256  # 同一源库快照内容相同，但文件路径不同


class _VacuumFailingConnection:
    """包装真实连接：只让 VACUUM INTO 失败，其余照常，用于验证 fallback 分支。"""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def execute(self, sql, *args):  # noqa: ANN001, ANN002
        if isinstance(sql, str) and "vacuum into" in sql.lower():
            raise sqlite3.OperationalError("no VACUUM INTO here")
        return self._connection.execute(sql, *args)

    def backup(self, destination) -> None:  # noqa: ANN001
        self._connection.backup(destination)

    def close(self) -> None:
        self._connection.close()


def test_backup_falls_back_when_vacuum_into_unavailable(populated_db, tmp_path, monkeypatch):
    real_connect = bs._connect_source
    monkeypatch.setattr(bs, "_connect_source", lambda source: _VacuumFailingConnection(real_connect(source)))

    result = bs.create_backup(populated_db, tmp_path / "backups", label="fallback")
    assert result.method == "backup_api"
    assert result.file_path.exists()
    report = bs.verify_backup(result.file_path)
    assert report.ok, [c for c in report.checks if not c["ok"]]
    assert report.table_counts["activities"] >= 1


def test_manifest_write_failure_removes_renamed_backup(populated_db, tmp_path, monkeypatch):
    """清单写不出来时，已改名的备份必须被删除，目录里不能留下"无清单裸库"。"""
    import os as _os

    real_replace = _os.replace

    def failing_replace(src, dst):  # noqa: ANN001
        if str(dst).endswith(".json"):
            raise OSError("simulated disk full")
        return real_replace(src, dst)

    monkeypatch.setattr(bs.os, "replace", failing_replace)
    backup_dir = tmp_path / "backups"
    with pytest.raises(OSError):
        bs.create_backup(populated_db, backup_dir, label="manifest-fail")

    leftovers = [p for p in backup_dir.iterdir()] if backup_dir.exists() else []
    assert leftovers == [], [p.name for p in leftovers]


def test_business_table_list_matches_startup_guard():
    from app.core.sqlite_guard import BUSINESS_TABLES as GUARD_TABLES

    assert set(bs.BUSINESS_TABLES) == set(GUARD_TABLES), "备份统计的表集合必须与启动门禁一致"


def test_formal_backup_requires_confirmation(populated_db, tmp_path):
    backup_dir = tmp_path / "backups"
    with pytest.raises(bs.FormalDbConfirmationRequired) as exc:
        bs.create_backup(populated_db, backup_dir, formal_db_path=populated_db)
    assert exc.value.code == "FORMAL_DB_CONFIRMATION_REQUIRED"
    assert not backup_dir.exists() or not list(backup_dir.iterdir()), "未确认前不得产生任何备份文件"

    confirmed = bs.create_backup(populated_db, backup_dir, formal_db_path=populated_db, confirm_formal=True)
    assert confirmed.file_path.exists()
