"""Phase 0 隔离恢复演练（端到端，产生可核验证据）。

流程：
1. 在隔离目录用 Alembic `upgrade head` 建库（结构来源与正式库同源）；
2. 写入代表性业务数据（用户/活动/来源/分段/流/Agent 会话与消息）；
3. 备份 → 校验（sha256 / integrity / FK / 版本 / 行数）；
4. 恢复到新的隔离路径 → 校验并比对表结构、逐表行数、外键完整性；
5. 用恢复后的数据库启动后端（真实 uvicorn 子进程），验证健康检查与关键只读接口；
6. 输出证据 JSON 到 `evidence/phase0/`。

用法（在 backend 目录）：
    python scripts/phase0_drill.py [--port 8124]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent
WORK_ROOT = BACKEND_DIR / "tmp_pytest"
EVIDENCE_DIR = PROJECT_ROOT / "evidence" / "phase0"

sys.path.insert(0, str(BACKEND_DIR))

from app.services.backup_service import (  # noqa: E402
    create_backup,
    inspect_sqlite_file,
    restore_backup,
    sha256_of,
    verify_backup,
)


def _formal_db_path() -> Path | None:
    """正式库路径：优先配置里的 SQLite 路径，否则回落到默认 %LOCALAPPDATA%\\RunnerData\\data\\runnerdata.db。"""
    try:
        from sqlalchemy.engine import make_url

        from app.core.config import get_settings

        url = make_url(get_settings().DATABASE_URL or "")
        if url.get_backend_name() == "sqlite" and url.database:
            return Path(url.database)
    except Exception:  # noqa: BLE001 - 演练不依赖配置可用性
        pass
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "RunnerData" / "data" / "runnerdata.db"
    return None


def _formal_snapshot(path: Path) -> dict:
    """只读快照：大小/mtime/SHA256/库内关键计数，用于证明演练前后正式库未变。"""
    stat = path.stat()
    snapshot = {
        "size_bytes": stat.st_size,
        "mtime": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(timespec="seconds"),
        "mtime_local": datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds"),
    }
    try:
        snapshot["sha256"] = sha256_of(path)
    except OSError as exc:  # 文件被占用时退化为无哈希，但不阻断演练
        snapshot["sha256"] = None
        snapshot["sha256_note"] = f"read failed: {exc}"
    report = inspect_sqlite_file(path)
    snapshot.update(
        {
            "schema_version": report.schema_version,
            "activities": report.table_counts.get("activities"),
            "users": report.table_counts.get("users"),
            "integrity_check": report.integrity_check,
            "foreign_key_violations": report.foreign_key_violations,
        }
    )
    return snapshot


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%d-%H%M%S")


def _log(message: str) -> None:
    print(f"[phase0] {message}", flush=True)


def _sqlite_url(path: Path) -> str:
    return f"sqlite:///{path.as_posix()}"


def _alembic_upgrade(db_path: Path, log_path: Path) -> None:
    env = {**os.environ, "DATABASE_URL": _sqlite_url(db_path)}
    env["PYTHONPATH"] = str(BACKEND_DIR) + os.pathsep + env.get("PYTHONPATH", "")
    with open(log_path, "w", encoding="utf-8") as handle:
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=str(BACKEND_DIR),
            env=env,
            stdout=handle,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=300,
        )
    if result.returncode != 0:
        raise SystemExit(f"Alembic 升级失败，见 {log_path}")


_SEED_SQL = """
INSERT INTO users (id, username, is_active) VALUES (1, 'runner', 1);
INSERT INTO user_profiles (user_id, display_name, timezone, hr_zone_model, preferred_units, week_start, exclude_simulated)
VALUES (1, 'Runner', 'Asia/Shanghai', 'percent_max', 'metric', 1, 1);
INSERT INTO activities (user_id, activity_type, started_at, tz_offset_min, duration_s, moving_duration_s,
                        distance_m, avg_pace_s_per_km, avg_hr, max_hr, title, note)
VALUES (1, 'run', '2026-11-01 00:00:00', 480, 3600, 3500, 10000.00, 360.00, 150, 175,
        'phase0 drill run', 'isolated drill');
INSERT INTO activity_sources (activity_id, user_id, source_type, source_record_id, started_at, payload_hash, raw_payload)
VALUES (1, 1, 'manual', 'drill-1', '2026-11-01 00:00:00', '{hash}', '{"label": "phase0"}');
INSERT INTO activity_laps (activity_id, lap_index, distance_m, duration_s, avg_hr, max_hr)
VALUES (1, 1, 5000.00, 1800, 150, 170), (1, 2, 5000.00, 1700, 155, 175);
INSERT INTO activity_streams (activity_id, stream_type, sample_index, t_offset_s, value)
VALUES (1, 'hr', 0, 0, 140.0), (1, 'hr', 1, 5, 142.0), (1, 'pace', 0, 0, 360.0);
INSERT INTO agent_conversations (id, user_id, title) VALUES (1, 1, 'phase0 drill conversation');
INSERT INTO agent_messages (conversation_id, role, content) VALUES (1, 'user', 'phase0 drill question');
"""


def _seed(db_path: Path) -> None:
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        sql = _SEED_SQL.replace("{hash}", "a" * 64)
        connection.executescript(sql)
        connection.commit()
    finally:
        connection.close()


def _ddl_snapshot(path: Path) -> list[str]:
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=30)
    try:
        rows = connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type, name"
        ).fetchall()
        return [f"{row[0]}|{row[1]}|{row[2]}|{row[3]}" for row in rows]
    finally:
        connection.close()


def _fk_detail(path: Path) -> list[list]:
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=30)
    try:
        return [list(row) for row in connection.execute("PRAGMA foreign_key_check").fetchall()]
    finally:
        connection.close()


def _http_get(url: str, timeout: float = 5.0) -> dict:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - 仅本机
        body = response.read().decode("utf-8")
        return {"status": response.status, "body": json.loads(body) if body else None}


def _wait_health(base: str, timeout_s: int = 45) -> dict:
    deadline = time.time() + timeout_s
    last_error = ""
    while time.time() < deadline:
        try:
            return _http_get(f"{base}/api/v1/system/health", timeout=3)
        except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
            last_error = str(exc)
            time.sleep(1)
    raise SystemExit(f"后端健康检查超时: {last_error}")


def _start_backend(db_path: Path, port: int, work: Path) -> tuple[subprocess.Popen, Path]:
    log_path = work / "backend-stdout.log"
    err_path = work / "backend-stderr.log"
    env = {
        **os.environ,
        "DATABASE_URL": _sqlite_url(db_path),
        "APP_ENV": "dev",
        "PYTHONPATH": str(BACKEND_DIR) + os.pathsep + os.environ.get("PYTHONPATH", ""),
    }
    out = open(log_path, "w", encoding="utf-8")
    err = open(err_path, "w", encoding="utf-8")
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "info"],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=out,
        stderr=err,
    )
    return process, log_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 0 隔离恢复演练")
    parser.add_argument("--port", type=int, default=8124)
    args = parser.parse_args()

    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    work = WORK_ROOT / f"phase0_drill_{_stamp()}"
    work.mkdir(parents=True, exist_ok=False)
    _log(f"工作目录: {work}")

    source_db = work / "source.db"
    backup_dir = work / "backups"
    restored_db = work / "restored" / "runnerdata_restored.db"
    evidence: dict = {
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "work_dir": str(work),
        "steps": [],
    }

    _log("步骤 1/5：建隔离库（Alembic upgrade head）")
    _alembic_upgrade(source_db, work / "alembic.log")
    _log("步骤 2/5：写入代表性业务数据")
    _seed(source_db)
    source_report = inspect_sqlite_file(source_db)
    evidence["source"] = source_report.as_dict()

    formal = _formal_db_path()
    if formal is not None and formal.exists():
        try:
            formal_before = _formal_snapshot(formal)
        except Exception as exc:  # noqa: BLE001 - 正式库可能被运行中的服务占用，只记录不阻断
            evidence["formal_db"] = {"path": str(formal), "checked": False, "reason": str(exc)}
        else:
            evidence["formal_db"] = {
                "path": str(formal),
                "checked": True,
                "mode": "read_only",
                "before": formal_before,
                "note": "演练只做只读探测，未对正式库做备份/恢复/迁移",
            }
    else:
        evidence["formal_db"] = {"checked": False, "reason": "formal path unavailable"}

    _log("步骤 3/5：备份并校验")
    backup = create_backup(source_db, backup_dir, label="drill")
    verified = verify_backup(backup.file_path)
    if not verified.ok:
        raise SystemExit("备份校验失败")
    evidence["backup"] = backup.as_dict()
    evidence["backup_verify"] = verified.as_dict()
    evidence["steps"].append({"step": "backup", "ok": True, "method": backup.method})

    _log("步骤 4/5：恢复到新隔离路径并比对")
    restored = restore_backup(
        backup.file_path,
        restored_db,
        active_db_path=_formal_db_path(),
    )
    restored_checks = {
        "sha256_equal": restored.sha256 == backup.sha256,
        "schema_version_equal": restored.schema_version == backup.schema_version,
        "table_counts_equal": restored.table_counts == backup.table_counts,
        "integrity_ok": restored.integrity_check.lower() == "ok",
        "fk_violations": restored.foreign_key_violations,
        "ddl_equal": _ddl_snapshot(restored_db) == _ddl_snapshot(backup.file_path),
        "fk_detail": _fk_detail(restored_db),
    }
    if not all(
        [
            restored_checks["sha256_equal"],
            restored_checks["schema_version_equal"],
            restored_checks["table_counts_equal"],
            restored_checks["integrity_ok"],
            restored_checks["ddl_equal"],
        ]
    ) or restored_checks["fk_violations"] != 0 or restored_checks["fk_detail"]:
        raise SystemExit(f"恢复后比对失败: {restored_checks}")
    evidence["restore"] = restored.as_dict()
    evidence["restore_checks"] = restored_checks
    evidence["steps"].append({"step": "restore", "ok": True})

    _log("步骤 5/5：用恢复后的库启动后端并验证只读接口")
    process, backend_log = _start_backend(restored_db, args.port, work)
    base = f"http://127.0.0.1:{args.port}"
    http_results: dict = {}
    try:
        health = _wait_health(base)
        http_results["health"] = health
        if health["body"].get("db") != "ok":
            raise SystemExit(f"健康检查未通过: {health['body']}")

        version = _http_get(f"{base}/api/v1/system/version")
        activities = _http_get(f"{base}/api/v1/activities?limit=10")
        detail = _http_get(f"{base}/api/v1/activities/1")
        laps = _http_get(f"{base}/api/v1/activities/1/laps")
        streams = _http_get(f"{base}/api/v1/activities/1/streams?type=hr")
        http_results.update(
            {
                "version": version,
                "activities": activities,
                "activity_detail": detail,
                "laps": laps,
                "streams": streams,
            }
        )
        http_results["streams"]["request_url"] = "/api/v1/activities/1/streams?type=hr"
        http_results["streams"]["expected_stream_type"] = "hr"
        expected_ok = all(item["status"] == 200 for item in http_results.values())
        if not expected_ok:
            raise SystemExit(f"只读接口未全部 200: { {k: v['status'] for k, v in http_results.items()} }")
        items = activities["body"].get("items") or activities["body"].get("data") or []
        if not items:
            raise SystemExit("恢复后的数据库查不到活动记录")
        laps_items = laps["body"].get("items") or []
        if len(laps_items) != 2:
            raise SystemExit(f"分段数量不符，期望 2，实际 {len(laps_items)}")
        points = streams["body"].get("points") or []
        if streams["body"].get("stream_type") != "hr":
            raise SystemExit(f"未返回心率流，实际 stream_type={streams['body'].get('stream_type')}")
        if len(points) != 2 or any(p.get("v") is None for p in points):
            raise SystemExit(
                f"心率流点数不符，期望 2 个有效点（演练灌入 hr=140/142），实际 {len(points)}，"
                f"stream_type={streams['body'].get('stream_type')}"
            )
        if [p.get("v") for p in points] != [140.0, 142.0]:
            raise SystemExit(f"心率值与灌入数据不符: {[p.get('v') for p in points]}")
    finally:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
        time.sleep(0.5)

    tail = ""
    if backend_log.exists():
        tail = "\n".join(backend_log.read_text(encoding="utf-8", errors="replace").splitlines()[-40:])
    evidence["http"] = {}
    for key, value in http_results.items():
        item = {"status": value["status"], "body": value["body"]}
        for extra in ("request_url", "expected_stream_type"):
            if extra in value:
                item[extra] = value[extra]
        evidence["http"][key] = item
    evidence["backend_log_tail"] = tail
    evidence["backend_termination"] = {
        "returncode": process.returncode,
        "note": "演练结束时主动 terminate，非 0 退出码属预期",
    }
    evidence["steps"].append({"step": "backend_start_and_readonly_api", "ok": True})

    if evidence["formal_db"].get("checked"):
        formal_after = _formal_snapshot(formal)
        before = evidence["formal_db"]["before"]
        unchanged = (
            before["size_bytes"] == formal_after["size_bytes"]
            and before["sha256"] == formal_after["sha256"]
            and before["mtime"] == formal_after["mtime"]
        )
        evidence["formal_db"]["after"] = formal_after
        evidence["formal_db"]["unchanged"] = unchanged
        if not unchanged:
            raise SystemExit(f"正式库在演练期间发生变化: before={before} after={formal_after}")

    evidence["finished_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    evidence["verdict"] = "PASS"

    evidence_path = EVIDENCE_DIR / f"PHASE0_DRILL_{_stamp()}.json"
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    latest = EVIDENCE_DIR / "PHASE0_DRILL_EVIDENCE.json"
    shutil.copyfile(evidence_path, latest)
    _log(f"证据: {evidence_path}")
    _log("演练结论: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
