"""SQLite 备份、完整性校验与恢复服务（Phase 0）。

设计边界（与 Phase 0 任务书一致）：
- 备份用 SQLite 原生一致性快照（`VACUUM INTO`，失败回退在线备份 API），
  **不复制正在写入的库文件**，因此不需要停服务；
- 备份先写同目录 `.partial`，校验通过后才原子改名，失败删除半成品；
- 每份备份都有 sidecar 清单（sha256 / 大小 / Schema 版本 / 各表行数 / 校验结果）；
- 恢复只允许写到「非正式库、且当前不存在」的目标路径，写前校验、写后复验，
  避免任何形式的正式库覆盖；
- 本模块只读源库，不迁移、不 stamp、不改 ORM。

正式库的首次实际备份需负责人单独确认：CLI 对「正式库路径 + 未确认」直接拒绝。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from app.core.sqlite_guard import SqliteGuardError, light_validate
from app.models.training_memory import TrainingGoal, TrainingProfileFact, TrainingReview

BACKUP_TOOL_VERSION = "phase0-backup/1"
BACKUP_SUFFIX = ".db"
MANIFEST_SUFFIX = ".json"
PARTIAL_SUFFIX = ".partial"
_VERSION_TABLE = "alembic_version"
_TRAINING_MEMORY_TABLES = (TrainingProfileFact.__tablename__, TrainingGoal.__tablename__, TrainingReview.__tablename__)

# 与 `app/core/sqlite_guard.py::BUSINESS_TABLES` 同一口径（按稳定顺序排列，便于比对）。
BUSINESS_TABLES: tuple[str, ...] = (
    "users",
    "user_profiles",
    "user_settings",
    "data_sources",
    "sync_jobs",
    "sync_events",
    "imported_files",
    "activities",
    "activity_sources",
    "activity_laps",
    "activity_streams",
    "agent_conversations",
    "agent_messages",
    "agent_tool_calls",
)


class BackupError(RuntimeError):
    """备份/校验/恢复失败；code 为稳定错误码。"""

    def __init__(self, code: str, message: str, *, detail: dict | None = None) -> None:
        self.code = code
        self.detail = detail or {}
        super().__init__(f"{message} [code={code}]")


class FormalDbConfirmationRequired(BackupError):
    """对正式库执行实际备份前必须先获得负责人确认。"""

    def __init__(self, message: str, *, detail: dict) -> None:
        super().__init__("FORMAL_DB_CONFIRMATION_REQUIRED", message, detail=detail)


@dataclass(frozen=True)
class BackupResult:
    db_path: Path
    file_path: Path
    manifest_path: Path
    sha256: str
    size_bytes: int
    schema_version: str | None
    table_counts: dict[str, int]
    created_at: str
    method: str

    def as_dict(self) -> dict:
        return {
            "db_path": str(self.db_path),
            "file_path": str(self.file_path),
            "manifest_path": str(self.manifest_path),
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "schema_version": self.schema_version,
            "table_counts": self.table_counts,
            "created_at": self.created_at,
            "method": self.method,
            "tool_version": BACKUP_TOOL_VERSION,
        }


@dataclass(frozen=True)
class VerifyResult:
    file_path: Path
    ok: bool
    sha256: str
    size_bytes: int
    schema_version: str | None
    table_counts: dict[str, int]
    integrity_check: str
    foreign_key_violations: int
    checks: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "file_path": str(self.file_path),
            "ok": self.ok,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "schema_version": self.schema_version,
            "table_counts": self.table_counts,
            "integrity_check": self.integrity_check,
            "foreign_key_violations": self.foreign_key_violations,
            "checks": self.checks,
            "tool_version": BACKUP_TOOL_VERSION,
        }


@dataclass(frozen=True)
class RestoreResult:
    backup_path: Path
    target_path: Path
    schema_version: str | None
    table_counts: dict[str, int]
    integrity_check: str
    foreign_key_violations: int
    sha256: str

    def as_dict(self) -> dict:
        return {
            "backup_path": str(self.backup_path),
            "target_path": str(self.target_path),
            "schema_version": self.schema_version,
            "table_counts": self.table_counts,
            "integrity_check": self.integrity_check,
            "foreign_key_violations": self.foreign_key_violations,
            "sha256": self.sha256,
            "tool_version": BACKUP_TOOL_VERSION,
        }


def sha256_of(path: Path, *, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _connect_readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{Path(path).as_uri()}?mode=ro", uri=True, timeout=30)


def _connect_source(path: Path) -> sqlite3.Connection:
    # 备份源用普通连接（VACUUM INTO 需要一个可读连接；仍不写源库）。
    connection = sqlite3.connect(str(path), timeout=30)
    connection.execute("PRAGMA busy_timeout=30000")
    return connection


def read_schema_version(connection: sqlite3.Connection) -> str | None:
    try:
        row = connection.execute(f'SELECT version_num FROM "{_VERSION_TABLE}" LIMIT 1').fetchone()
    except sqlite3.Error:
        return None
    return str(row[0]) if row and row[0] else None


def read_table_counts(connection: sqlite3.Connection, tables: tuple[str, ...] = BUSINESS_TABLES) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table in tables:
        try:
            counts[table] = int(connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
        except sqlite3.Error as exc:
            raise BackupError("TABLE_UNREADABLE", f"无法统计表 {table}: {exc}") from exc
    return counts


def _integrity(connection: sqlite3.Connection) -> str:
    rows = connection.execute("PRAGMA integrity_check").fetchall()
    return ",".join(str(row[0]) for row in rows)


def _fk_violations(connection: sqlite3.Connection) -> int:
    return len(connection.execute("PRAGMA foreign_key_check").fetchall())


def inspect_sqlite_file(path: Path) -> VerifyResult:
    """只读检查 SQLite 文件的哈希、完整性、外键、版本结构和行数。"""
    path = Path(path)
    if not path.exists() or not path.is_file():
        raise BackupError("FILE_MISSING", f"文件不存在: {path}")
    if path.stat().st_size == 0:
        raise BackupError("FILE_EMPTY", f"文件为 0 字节: {path}")

    checks: list[dict] = []
    digest = sha256_of(path)
    size = path.stat().st_size
    checks.append({"name": "sha256", "ok": True, "value": digest})
    checks.append({"name": "size_bytes", "ok": size > 0, "value": size})

    try:
        connection = _connect_readonly(path)
    except sqlite3.Error as exc:
        raise BackupError("OPEN_FAILED", f"无法只读打开: {exc}", detail={"path": str(path)}) from exc

    try:
        try:
            integrity = _integrity(connection)
        except sqlite3.Error as exc:
            integrity = f"error: {exc}"
        checks.append({"name": "integrity_check", "ok": integrity.lower() == "ok", "value": integrity})
        try:
            fk_violations = _fk_violations(connection)
        except sqlite3.Error as exc:
            fk_violations = -1
            checks.append({"name": "foreign_key_check", "ok": False, "value": f"error: {exc}"})
        else:
            checks.append({"name": "foreign_key_check", "ok": fk_violations == 0, "value": fk_violations})
        try:
            version = read_schema_version(connection)
        except sqlite3.Error:
            version = None
        checks.append({"name": "schema_version", "ok": version is not None, "value": version})
        try:
            model_versions = {"0009_model_profiles", "0010_model_routes", "0011_model_pricing", "0012_agent_currencies"}
            budget_versions = {"0008_agent_usage_budget", *model_versions}
            tables = BUSINESS_TABLES
            if version in {"0005_agent_training_memory", "0006_agent_training_plans", "0007_plan_activity_matches", *budget_versions}:
                tables += _TRAINING_MEMORY_TABLES
            if version in {"0006_agent_training_plans", "0007_plan_activity_matches", *budget_versions}:
                tables += ("training_plans", "training_plan_weeks", "training_plan_sessions",
                           "agent_action_confirmations", "agent_action_events")
            if version in budget_versions:
                tables += ("agent_usage", "agent_budget_counters")
            if version in model_versions:
                tables += ("model_profiles", "model_routes")
            counts = read_table_counts(connection, tables)
            counts_ok = True
        except (sqlite3.Error, BackupError) as exc:
            counts = {}
            counts_ok = False
            checks.append({"name": "table_counts", "ok": False, "value": str(exc)})
        else:
            checks.append({"name": "table_counts", "ok": True, "value": counts})
    finally:
        connection.close()

    if version is not None:
        try:
            light_validate(path, expected_head=version)
        except SqliteGuardError as exc:
            checks.append({"name": "schema_structure", "ok": False, "value": str(exc)})
        else:
            checks.append({"name": "schema_structure", "ok": True, "value": version})

    ok = all(item["ok"] for item in checks) and counts_ok
    return VerifyResult(
        file_path=path,
        ok=ok,
        sha256=digest,
        size_bytes=size,
        schema_version=version,
        table_counts=counts,
        integrity_check=integrity,
        foreign_key_violations=fk_violations,
        checks=checks,
    )


def _unique_path(directory: Path, stem: str, suffix: str = BACKUP_SUFFIX) -> Path:
    candidate = directory / f"{stem}{suffix}"
    index = 1
    while candidate.exists():
        candidate = directory / f"{stem}-{index}{suffix}"
        index += 1
    return candidate


def _vacuum_into(source: Path, target: Path) -> str:
    """用 VACUUM INTO 生成一致性快照；不支持时回退在线备份 API。"""
    try:
        connection = _connect_source(source)
    except sqlite3.Error as exc:
        raise BackupError("SOURCE_OPEN_FAILED", f"无法打开源库: {exc}") from exc
    try:
        try:
            literal = str(target).replace("'", "''")
            connection.execute(f"VACUUM INTO '{literal}'")
            return "vacuum_into"
        except sqlite3.Error:
            # 某些文件系统/权限组合下 VACUUM INTO 不可用：回退 sqlite3 在线备份。
            target.unlink(missing_ok=True)
            try:
                destination = sqlite3.connect(str(target))
                try:
                    connection.backup(destination)
                finally:
                    destination.close()
            except sqlite3.Error as exc:
                target.unlink(missing_ok=True)
                raise BackupError("BACKUP_API_FAILED", f"在线备份 API 也失败: {exc}") from exc
            return "backup_api"
    finally:
        connection.close()


def create_backup(
    db_path: Path,
    backup_dir: Path,
    *,
    label: str | None = None,
    confirm_formal: bool = False,
    formal_db_path: Path | None = None,
) -> BackupResult:
    """对 SQLite 库做一致性备份并落盘校验清单。

    - `db_path` 必须是现存非空的 SQLite 文件；
    - 目标目录不存在时自动创建（不递归创建盘符根等不可控层级之外的内容）；
    - 备份文件 + 同名 `.json` 清单；任何失败都不留半成品。
    """
    source = Path(db_path).resolve()
    directory = Path(backup_dir).resolve()
    if not source.exists() or not source.is_file():
        raise BackupError("SOURCE_MISSING", f"源数据库不存在: {source}")
    if source.stat().st_size == 0:
        raise BackupError("SOURCE_EMPTY", f"源数据库为 0 字节: {source}")
    if formal_db_path is not None and source == Path(formal_db_path).resolve() and not confirm_formal:
        raise FormalDbConfirmationRequired(
            "对正式数据库执行实际备份前必须先由负责人单独确认",
            detail={
                "source_db": str(source),
                "size_bytes": source.stat().st_size,
                "backup_dir": str(directory),
                "hint": "确认后加 --confirm-formal 重新执行；确认前不要动正式库",
            },
        )

    try:
        with _connect_readonly(source) as probe:
            probe.execute("SELECT 1")
    except sqlite3.Error as exc:
        raise BackupError("SOURCE_NOT_SQLITE", f"不是可读的 SQLite 文件: {exc}") from exc

    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    base_label = f"runnerdata-{stamp}" if not label else f"runnerdata-{stamp}-{label}"
    target = _unique_path(directory, base_label)
    partial = target.with_name(target.name + PARTIAL_SUFFIX)
    partial.unlink(missing_ok=True)

    created_at = datetime.now(UTC).isoformat(timespec="seconds")
    try:
        method = _vacuum_into(source, partial)
        if not partial.exists() or partial.stat().st_size == 0:
            raise BackupError("BACKUP_EMPTY", "备份文件未生成或为 0 字节")

        report = inspect_sqlite_file(partial)
        if not report.ok:
            failed = [item["name"] for item in report.checks if not item["ok"]]
            raise BackupError("BACKUP_VERIFY_FAILED", f"备份校验未通过: {failed}", detail=report.as_dict())

        # 校验通过后才原子改名：避免半成品被误认为有效备份。
        os.replace(partial, target)
        digest = report.sha256
        manifest = {
            "created_at": created_at,
            "source_db": str(source),
            "source_size_bytes": source.stat().st_size,
            "file": target.name,
            "sha256": digest,
            "size_bytes": report.size_bytes,
            "schema_version": report.schema_version,
            "table_counts": report.table_counts,
            "method": method,
            "integrity_check": report.integrity_check,
            "foreign_key_violations": report.foreign_key_violations,
            "checks": report.checks,
            "tool_version": BACKUP_TOOL_VERSION,
        }
        manifest_path = target.with_suffix(MANIFEST_SUFFIX)
        tmp_manifest = manifest_path.with_name(manifest_path.name + PARTIAL_SUFFIX)
        try:
            tmp_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_manifest, manifest_path)
        except Exception:
            # 清单写不出来就等于"无法证明这份备份有效"：删掉已改名的备份，绝不留下无清单的裸库。
            target.unlink(missing_ok=True)
            tmp_manifest.unlink(missing_ok=True)
            raise

        return BackupResult(
            db_path=source,
            file_path=target,
            manifest_path=manifest_path,
            sha256=digest,
            size_bytes=report.size_bytes,
            schema_version=report.schema_version,
            table_counts=report.table_counts,
            created_at=created_at,
            method=method,
        )
    except Exception:
        partial.unlink(missing_ok=True)
        raise


def load_manifest(backup_path: Path) -> dict | None:
    manifest_path = Path(backup_path).with_suffix(MANIFEST_SUFFIX)
    if not manifest_path.exists():
        return None
    try:
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def verify_backup(backup_path: Path, *, expected_sha256: str | None = None) -> VerifyResult:
    """核对清单或显式哈希，并检查备份的完整性、外键、版本结构和行数。"""
    report = inspect_sqlite_file(Path(backup_path))
    checks = list(report.checks)
    manifest = load_manifest(Path(backup_path))
    manifest_sha = expected_sha256 or (manifest or {}).get("sha256")
    if manifest_sha is None:
        # 没有清单也没有显式期望值：sha256 无法被"核对"，按未通过处理（不能默认放行）。
        checks.append({"name": "sha256_reference", "ok": False, "value": "missing manifest or expected sha256"})
        sha_ok = False
    else:
        sha_ok = manifest_sha == report.sha256
        checks.append({"name": "manifest_sha256", "ok": sha_ok, "value": manifest_sha})
    if manifest and manifest.get("table_counts") is not None:
        counts_ok = manifest.get("table_counts") == report.table_counts
        checks.append({"name": "manifest_table_counts", "ok": counts_ok, "value": report.table_counts})
    else:
        counts_ok = True
    if manifest and manifest.get("schema_version") is not None:
        version_ok = manifest.get("schema_version") == report.schema_version
        checks.append({"name": "manifest_schema_version", "ok": version_ok, "value": report.schema_version})
    else:
        version_ok = True
    ok = report.ok and sha_ok and counts_ok and version_ok
    return VerifyResult(
        file_path=report.file_path,
        ok=ok,
        sha256=report.sha256,
        size_bytes=report.size_bytes,
        schema_version=report.schema_version,
        table_counts=report.table_counts,
        integrity_check=report.integrity_check,
        foreign_key_violations=report.foreign_key_violations,
        checks=checks,
    )


def restore_backup(
    backup_path: Path,
    target_path: Path,
    *,
    active_db_path: Path | None = None,
    allow_existing_target: bool = False,
    expected_sha256: str | None = None,
) -> RestoreResult:
    """把备份恢复到新路径；默认拒绝覆盖正式库与任何已存在文件。

    - `active_db_path`：当前运行库路径（正式库），相等即拒绝；
    - 目标已存在：默认拒绝（`allow_existing_target=True` 仅限隔离演练/显式确认）；
    - 先校验备份 → 复制到 `.restoring` → 复验 → 原子改名 → 再复验。
    """
    source = Path(backup_path).resolve()
    target = Path(target_path).resolve()
    if active_db_path is not None and target == Path(active_db_path).resolve():
        raise BackupError(
            "REFUSE_OVERWRITE_ACTIVE_DB",
            "拒绝恢复到当前正式数据库路径",
            detail={"target": str(target)},
        )
    if target.exists() and not allow_existing_target:
        raise BackupError("TARGET_EXISTS", f"目标已存在，拒绝覆盖: {target}", detail={"target": str(target)})
    if target.suffix.lower() != BACKUP_SUFFIX and not target.name.lower().endswith((".db", ".sqlite", ".sqlite3")):
        raise BackupError("TARGET_SUFFIX", "恢复目标必须是 .db/.sqlite/.sqlite3 文件")

    verification = verify_backup(source, expected_sha256=expected_sha256)
    if not verification.ok:
        failed = [item["name"] for item in verification.checks if not item["ok"]]
        raise BackupError("BACKUP_INVALID", f"备份未通过校验，拒绝恢复: {failed}", detail=verification.as_dict())

    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.with_name(target.name + ".restoring")
    staging.unlink(missing_ok=True)
    try:
        shutil.copyfile(source, staging)
        staged = inspect_sqlite_file(staging)
        if not staged.ok or staged.sha256 != verification.sha256:
            raise BackupError("RESTORE_STAGE_INVALID", "复制后的文件校验不一致", detail=staged.as_dict())
        os.replace(staging, target)
    except Exception:
        staging.unlink(missing_ok=True)
        raise

    final = inspect_sqlite_file(target)
    if not final.ok or final.sha256 != verification.sha256:
        # 目标原本是新文件：改名后复验失败就把这次恢复的结果删掉，不留"看似恢复成功"的坏库。
        target.unlink(missing_ok=True)
        raise BackupError("RESTORE_VERIFY_FAILED", "恢复后校验不一致", detail=final.as_dict())

    return RestoreResult(
        backup_path=source,
        target_path=target,
        schema_version=final.schema_version,
        table_counts=final.table_counts,
        integrity_check=final.integrity_check,
        foreign_key_violations=final.foreign_key_violations,
        sha256=final.sha256,
    )


def list_backups(backup_dir: Path) -> list[dict]:
    directory = Path(backup_dir)
    if not directory.exists():
        return []
    items: list[dict] = []
    for file_path in sorted(directory.glob(f"*{BACKUP_SUFFIX}")):
        if file_path.name.endswith(PARTIAL_SUFFIX):
            continue
        manifest = load_manifest(file_path) or {}
        items.append(
            {
                "file": file_path.name,
                "path": str(file_path),
                "size_bytes": file_path.stat().st_size,
                "created_at": manifest.get("created_at"),
                "sha256": manifest.get("sha256"),
                "schema_version": manifest.get("schema_version"),
                "has_manifest": bool(manifest),
            }
        )
    return items


__all__ = [
    "BACKUP_TOOL_VERSION",
    "BUSINESS_TABLES",
    "BackupError",
    "BackupResult",
    "FormalDbConfirmationRequired",
    "RestoreResult",
    "VerifyResult",
    "create_backup",
    "inspect_sqlite_file",
    "list_backups",
    "load_manifest",
    "read_schema_version",
    "read_table_counts",
    "restore_backup",
    "sha256_of",
    "verify_backup",
]
