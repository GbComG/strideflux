"""T01 环境与入口自检：确认 Phase 1 的验收环境“能跑、跑得对、不会误触正式库”。

用法（在 backend 目录执行，必须先显式设置隔离 SQLite 的 DATABASE_URL）：

    $env:DATABASE_URL="sqlite:///$((Join-Path (Get-Location) "tmp_pytest/phase1_test.db").Replace([char]92, [char]47))"
    .\\.venv\\Scripts\\python.exe scripts\\phase1_preflight.py
    .\\.venv\\Scripts\\python.exe scripts\\phase1_preflight.py --json

退出码：0 = PREFLIGHT_OK；2 = PREFLIGHT_BLOCKED（原因见输出与“下一步建议”）。

设计要点（均为 T01 的硬要求）：

1. **安全门禁优先于任何连接**：只接受“显式环境变量 + SQLite + 绝对路径 + 位于
   ``backend/tmp_pytest/`` 内”的目标；非 SQLite（含 MySQL）一律 BLOCKED，且**在
   建引擎之前**就返回，确保不会生产生任何向正式库/MySQL 的连接尝试。
2. **不读 .env 兜底**：``.env`` 当前指向不可达 MySQL（属待决策项），若允许兜底，
   在 .env 被改为默认值时可能静默落到 ``%LOCALAPPDATA%\\RunnerData\\data\\runnerdata.db``
   即正式库。T01 宁可要求显式变量，也不冒这个险。
3. **普通模式写入探针**：必须使用与应用一致的 SQLite 配置（同 ``connect_args``、
   同两条 PRAGMA，对应 ``app/core/db.py:42-59``），**禁止**用
   ``PRAGMA locking_mode=EXCLUSIVE`` 代替普通模式判定。
4. **独占模式只作诊断**：``exclusive_ok`` 不参与放行，出现“独占通过、普通失败”
   时整体仍为 BLOCKED。
5. **不动目标库**：探针写在同一目录下的独立文件（同目录 = 同一文件锁语义），
   用完即删，不在目标数据库里留表，避免污染后续 Alembic 状态识别。
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent
TMP_DIR = BACKEND_DIR / "tmp_pytest"

sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.engine import URL, Engine, make_url  # noqa: E402

PREFLIGHT_OK = "PREFLIGHT_OK"
PREFLIGHT_BLOCKED = "PREFLIGHT_BLOCKED"

#: 探针使用与 ``app/core/db.py`` 完全一致的 SQLite 连接参数。
PROBE_CONNECT_ARGS: dict[str, Any] = {"timeout": 30, "check_same_thread": False}
PROBE_PRAGMAS: tuple[str, ...] = ("PRAGMA foreign_keys=ON", "PRAGMA busy_timeout=30000")

PROBE_TABLE = "phase1_preflight_probe"
PROBE_VALUE = "runnerdata-preflight"


# ---------------------------------------------------------------------------
# 1. URL 解析与脱敏
# ---------------------------------------------------------------------------
def mask_database_url(url: URL, *, backend_dir: Path = BACKEND_DIR, tmp_dir: Path = TMP_DIR) -> str:
    """只暴露 dialect 与“可安全展示的路径”，永不输出账号/密码/查询参数。"""
    dialect = url.get_backend_name()
    database = url.database or ""
    if dialect == "sqlite" and database:
        try:
            path = Path(database).resolve()
        except OSError:
            return f"{dialect}:///<unresolved>"
        for root, label in ((tmp_dir.resolve(), "tmp_pytest"), (backend_dir.resolve(), "<backend>")):
            if path.is_relative_to(root):
                return f"sqlite:///{label}/{path.relative_to(root).as_posix()}"
        return "sqlite:///<outside-allowed-scope>"
    # 非 SQLite：只给 dialect，不给 host/user/password
    return f"{dialect}://<masked>"


def _load_url(raw: str) -> URL:
    return make_url(raw)


# ---------------------------------------------------------------------------
# 2. 安全门禁（不建连接）
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class SafetyIssue:
    code: str
    message: str


def safety_issues(url: URL, *, tmp_dir: Path = TMP_DIR, formal_paths: tuple[Path, ...] = ()) -> list[SafetyIssue]:
    issues: list[SafetyIssue] = []
    if url.get_backend_name() != "sqlite":
        issues.append(SafetyIssue(
            "NOT_SQLITE",
            "T01 只允许隔离 SQLite；当前 URL 不是 sqlite（MySQL 一律拒绝，避免任何真实库连接）",
        ))
        return issues

    database = url.database
    if not database:
        issues.append(SafetyIssue("SQLITE_DATABASE_EMPTY", "SQLite URL 的 database 为空（:memory: 或空路径不允许）"))
        return issues
    if database == ":memory:":
        issues.append(SafetyIssue("SQLITE_MEMORY_DB", "不允许 :memory:，探针必须落盘才能验证写入"))
        return issues

    path = Path(database)
    if not path.is_absolute():
        issues.append(SafetyIssue("SQLITE_PATH_NOT_ABSOLUTE", f"SQLite 路径必须是绝对路径：{database}"))
        return issues

    try:
        resolved = path.resolve()
    except OSError as exc:
        issues.append(SafetyIssue("SQLITE_PATH_UNRESOLVABLE", f"路径无法解析：{exc}"))
        return issues

    tmp_resolved = tmp_dir.resolve()
    for formal in formal_paths:
        try:
            formal_resolved = Path(formal).resolve()
        except OSError:
            continue
        if resolved == formal_resolved or resolved.is_relative_to(formal_resolved.parent):
            issues.append(SafetyIssue(
                "FORMAL_DB_FORBIDDEN",
                "目标是正式数据库或其目录，T01 禁止对正式库做任何探测",
            ))
            return issues

    if not resolved.is_relative_to(tmp_resolved):
        issues.append(SafetyIssue(
            "PATH_OUTSIDE_TMP_PYTEST",
            f"目标必须位于 {tmp_resolved} 内（当前解析为 {resolved}）；禁止用 ../ 或短路径绕过",
        ))
        return issues

    if resolved.exists() and not resolved.is_file():
        issues.append(SafetyIssue("PATH_NOT_FILE", f"目标已存在但不是普通文件：{resolved}"))
    return issues


def formal_db_candidates(*, local_app_data: str | None = None, runnerdata_home: str | None = None) -> tuple[Path, ...]:
    """正式库候选：LOCALAPPDATA 约定 + RUNNERDATA_HOME；仅用于“拒绝”，不用于连接。"""
    candidates: list[Path] = []
    lad = local_app_data if local_app_data is not None else os.environ.get("LOCALAPPDATA")
    if lad:
        candidates.append(Path(lad) / "RunnerData" / "data" / "runnerdata.db")
    if runnerdata_home:
        candidates.append(Path(runnerdata_home) / "data" / "runnerdata.db")
    return tuple(candidates)


# ---------------------------------------------------------------------------
# 3. 写入探针
# ---------------------------------------------------------------------------
def inspect_target_readonly(path: Path) -> tuple[bool, str, str]:
    """以 ``mode=ro`` 只读打开目标库：验证“目标库本身可读/未被锁死”，绝不写入。"""
    if not path.exists():
        return True, "TARGET_ABSENT", "目标库尚未创建（由迁移阶段创建；写入能力由同目录探针文件验证）"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5)
        tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        version = None
        if "alembic_version" in tables:
            fetched = conn.execute("SELECT version_num FROM alembic_version").fetchone()
            version = fetched[0] if fetched else None
        return True, "OK", f"只读打开成功；表 {len(tables)} 张；version={version}"
    except sqlite3.Error as exc:
        code = "TARGET_LOCKED" if "locked" in str(exc).lower() else "TARGET_UNREADABLE"
        return False, code, f"{type(exc).__name__}: {exc}"
    finally:
        if conn is not None:
            conn.close()


@dataclass
class ProbeResult:
    ok: bool
    code: str
    message: str
    path: str = ""
    journal_mode: str | None = None
    size_bytes: int | None = None
    tables_after_create: list[str] = field(default_factory=list)
    row_after_commit: str | None = None
    duration_ms: int = 0
    stage: str = ""
    leftover: list[str] = field(default_factory=list)


def build_probe_engine(path: Path, *, exclusive: bool = False) -> Engine:
    """按 ``app/core/db.py`` 的 SQLite 分支装配引擎（connect_args + 两条 PRAGMA 一致）。

    ``exclusive=True`` 时额外使用 NullPool：独占锁是连接级语义，诊断必须绑定单条连接，
    否则连接归还池后锁语义与后续连接不一致，结论不可信。仅诊断使用。
    """
    url = URL.create("sqlite+pysqlite", database=str(path))
    kwargs: dict[str, Any] = {"connect_args": dict(PROBE_CONNECT_ARGS), "future": True}
    if exclusive:
        from sqlalchemy.pool import NullPool

        kwargs["poolclass"] = NullPool
    engine = create_engine(url, **kwargs)

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection, _record) -> None:  # noqa: ANN001
        cursor = dbapi_connection.cursor()
        try:
            for statement in PROBE_PRAGMAS:
                cursor.execute(statement)
            if exclusive:
                # 诊断专用：普通模式判定绝不使用该分支
                cursor.execute("PRAGMA locking_mode=EXCLUSIVE")
                cursor.execute("PRAGMA synchronous=FULL")
        finally:
            cursor.close()

    return engine


def _probe_file(target: Path, kind: str) -> Path:
    """唯一探针文件名：避免上一次运行的残留文件（Windows 句柄延迟）干扰本次结论。"""
    stamp = f"{os.getpid()}_{int(time.time() * 1000)}"
    return target.with_name(f"{target.stem}.preflight_{kind}_{stamp}.db")


def _cleanup_probe_files(path: Path) -> list[str]:
    """删除探针文件（含 -journal/-wal/-shm）；返回仍残留的路径（供上报，不隐藏）。

    注意：本机曾出现“``unlink`` 不报错但文件仍存在”的情况（删除副作用被环境吞掉），
    因此判定必须以删除后的 ``exists()`` 为准，而不是以是否抛异常为准。
    """
    candidates = [
        path.with_name(path.name + suffix) if suffix else path
        for suffix in ("", "-journal", "-wal", "-shm")
    ]
    for _ in range(5):
        _gc_collect()
        for candidate in candidates:
            if not candidate.exists():
                continue
            try:
                candidate.unlink()
            except OSError:
                pass
        if not any(candidate.exists() for candidate in candidates):
            return []
        time.sleep(0.05)
    return [str(candidate) for candidate in candidates if candidate.exists()]


def _best_effort_evidence(engine: Engine | None, path: Path) -> tuple[list[str], int | None, str | None]:
    """失败后补证据：文件大小 + 能否读到 sqlite_master；只读，不再写。"""
    size = path.stat().st_size if path.exists() else None
    tables: list[str] = []
    journal: str | None = None
    if engine is None:
        return tables, size, journal
    try:
        with engine.connect() as conn:
            journal = str(conn.exec_driver_sql("PRAGMA journal_mode").fetchone()[0])
            tables = [row[0] for row in conn.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )]
    except Exception:  # noqa: BLE001 - 诊断失败不影响主判定
        pass
    return tables, size, journal


def _gc_collect() -> None:
    """Windows 下 SQLite 句柄释放依赖引用计数/GC；删除前主动回收，减少句柄延迟。"""
    import gc

    gc.collect()


def _classify_failure(exc: Exception, stage: str, tables: list[str], size: int | None) -> tuple[str, str]:
    text = str(exc).lower()
    if "database is locked" in text or "locked" in text:
        return "SQLITE_LOCKED", f"数据库被锁定（stage={stage}）：{exc}"
    if PROBE_TABLE in text and "no such table" in text:
        return (
            "SQLITE_WRITE_DISCARDED",
            f"DDL 提交后表不存在（stage={stage}）；sqlite_master={tables}；文件大小={size} B",
        )
    return "PROBE_FAILED", f"stage={stage} {type(exc).__name__}: {exc}"


def _judge(tables: list[str], value: str | None, size: int | None) -> tuple[bool, str, str]:
    if PROBE_TABLE not in tables:
        return False, "SQLITE_WRITE_DISCARDED", "CREATE TABLE 无报错但 sqlite_master 中不存在该表（写入被丢弃）"
    if value != PROBE_VALUE:
        return False, "SQLITE_READBACK_MISMATCH", f"提交后回读值不符：{value!r} != {PROBE_VALUE!r}"
    if not size:
        return False, "SQLITE_FILE_SIZE_ANOMALY", "提交成功但数据库文件为空（0 B）"
    return True, "PROBE_OK", "create/insert/commit/回读 全部成功"


def run_probe(path: Path, *, exclusive: bool = False) -> ProbeResult:
    """在独立探针文件上做 create → insert → commit → 回读 → 查 sqlite_master → 查文件大小。

    普通模式（``exclusive=False``）走**应用真实形态**：SQLAlchemy 连接池 + 每次
    ``engine.begin()`` 取连接，和 ``app/core/db.py`` 装配出的引擎行为一致。
    独占模式（``exclusive=True``）走单条 NullPool 连接，仅作诊断。
    """
    _cleanup_probe_files(path)
    result = _probe_once(path, exclusive=exclusive)
    result.leftover = _cleanup_probe_files(path)
    return result


def _probe_once(path: Path, *, exclusive: bool) -> ProbeResult:
    started = time.perf_counter()
    engine: Engine | None = None
    stage = "init"
    try:
        stage = "engine"
        engine = build_probe_engine(path, exclusive=exclusive)
        if exclusive:
            stage = "create"
            with engine.connect() as conn:  # 单连接贯穿全过程
                journal = conn.exec_driver_sql("PRAGMA journal_mode").fetchone()
                conn.exec_driver_sql(
                    f"CREATE TABLE {PROBE_TABLE} (id INTEGER PRIMARY KEY, value TEXT NOT NULL)"
                )
                stage = "insert"
                conn.exec_driver_sql(f"INSERT INTO {PROBE_TABLE} (value) VALUES ('{PROBE_VALUE}')")
                conn.commit()
                stage = "readback"
                tables = [row[0] for row in conn.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )]
                row = conn.exec_driver_sql(f"SELECT value FROM {PROBE_TABLE} WHERE id=1").fetchone()
        else:
            stage = "create"
            with engine.begin() as conn:
                journal = conn.exec_driver_sql("PRAGMA journal_mode").fetchone()
                conn.exec_driver_sql(
                    f"CREATE TABLE {PROBE_TABLE} (id INTEGER PRIMARY KEY, value TEXT NOT NULL)"
                )
            stage = "insert"
            with engine.begin() as conn:
                conn.exec_driver_sql(f"INSERT INTO {PROBE_TABLE} (value) VALUES ('{PROBE_VALUE}')")
            stage = "readback"
            with engine.connect() as conn:
                tables = [row[0] for row in conn.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )]
                row = conn.exec_driver_sql(f"SELECT value FROM {PROBE_TABLE} WHERE id=1").fetchone()

        engine.dispose()
        engine = None

        size = path.stat().st_size if path.exists() else None
        value = row[0] if row else None
        journal_mode = str(journal[0]) if journal else None
        ok, code, message = _judge(tables, value, size)
        return ProbeResult(ok, code, message, str(path), journal_mode, size, tables, value,
                           _elapsed(started), stage)
    except Exception as exc:  # noqa: BLE001 - sqlite3 与 SQLAlchemy 包装错误统一分类
        tables, size, journal_mode = _best_effort_evidence(engine, path)
        code, message = _classify_failure(exc, stage, tables, size)
        return ProbeResult(False, code, message, str(path), journal_mode, size, tables, None,
                           _elapsed(started), stage)
    finally:
        if engine is not None:
            try:
                engine.dispose()
            except Exception:
                pass
        _gc_collect()


def _elapsed(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


# ---------------------------------------------------------------------------
# 4. 汇总判定
# ---------------------------------------------------------------------------
@dataclass
class Check:
    name: str
    ok: bool
    code: str
    detail: str
    critical: bool = True


def _versions() -> dict[str, str]:
    import sqlalchemy

    return {
        "python": sys.version.split()[0],
        "sqlite": sqlite3.sqlite_version,
        "sqlalchemy": sqlalchemy.__version__,
    }


def _alembic_head() -> tuple[str | None, str]:
    try:
        from app.core.sqlite_guard import get_expected_head

        return get_expected_head(), "从 Alembic 迁移链读取"
    except Exception as exc:  # noqa: BLE001 - 只报告，不吞错原因
        return None, f"{type(exc).__name__}: {exc}"


def _dir_writable(path: Path) -> tuple[bool, str]:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write_probe_{os.getpid()}.txt"
        probe.write_text("probe", encoding="utf-8")
        content = probe.read_text(encoding="utf-8")
        probe.unlink()
        return content == "probe", str(path)
    except OSError as exc:
        return False, f"{path}: {exc}"


@dataclass
class Verdict:
    verdict: str
    checks: list[Check]
    info: dict[str, Any]
    ordinary_probe: ProbeResult
    exclusive_probe: ProbeResult
    next_steps: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "checks": [asdict(c) for c in self.checks],
            "info": self.info,
            "ordinary_probe": asdict(self.ordinary_probe),
            "exclusive_probe": asdict(self.exclusive_probe),
            "next_steps": self.next_steps,
        }


def decide(
    *,
    checks: list[Check],
    info: dict[str, Any],
    ordinary: ProbeResult,
    exclusive: ProbeResult,
) -> Verdict:
    """放行判定只看关键项；exclusive 与残留清理仅作诊断，不参与。"""
    critical = [c for c in checks if c.critical]
    blocked = [c for c in critical if not c.ok]
    verdict = PREFLIGHT_OK if not blocked else PREFLIGHT_BLOCKED
    return Verdict(verdict, checks, info, ordinary, exclusive, _next_steps(blocked, ordinary))


def _next_steps(blocked: list[Check], ordinary: ProbeResult) -> list[str]:
    if not blocked:
        return ["环境自检通过；可继续执行迁移往返与 pytest（命令见规划 §J）"]
    steps: list[str] = []
    codes = {c.code for c in blocked}
    if "DATABASE_URL_MISSING" in codes or "NOT_SQLITE" in codes or "PATH_OUTSIDE_TMP_PYTEST" in codes:
        steps.append(
            '$env:DATABASE_URL="sqlite:///$((Join-Path (Get-Location) "tmp_pytest/phase1_test.db").Replace([char]92, [char]47))"'
            " 后重跑；不要依赖 .env 兜底"
        )
    if "FORMAL_DB_FORBIDDEN" in codes:
        steps.append("把目标改到 backend/tmp_pytest/ 下的隔离库；正式库只允许备份/迁移授权窗口触碰")
    if ordinary.code == "SQLITE_WRITE_DISCARDED":
        steps.append(
            "当前环境普通锁定模式下 SQLite 写入被丢弃：在用户本机终端或可写环境执行验收；"
            "禁止用独占锁探针冒充通过，也禁止改应用代码绕过"
        )
    if ordinary.code == "SQLITE_LOCKED":
        steps.append("存在残留锁/进程占用：关闭占用该库的进程后重试")
    if "TARGET_LOCKED" in codes:
        steps.append("目标库被其他进程占用：关闭占用进程（或换一个隔离库路径）后重试")
    if "TARGET_UNREADABLE" in codes:
        steps.append("目标库文件不可读（可能损坏或权限异常）：先备份证据再重建隔离库")
    if "ALEMBIC_HEAD_UNREADABLE" in codes:
        steps.append("检查 backend/alembic/versions 与 alembic.ini 是否完整")
    steps.append("如仍失败：保留本输出原文上报，不做连续补丁")
    return steps


def evaluate(*, exclusive: bool = True) -> Verdict:
    info: dict[str, Any] = {"versions": _versions(), "backend_dir": str(BACKEND_DIR), "tmp_dir": str(TMP_DIR)}
    checks: list[Check] = []

    raw = os.environ.get("DATABASE_URL", "").strip()
    info["database_url_dialect"] = None
    info["database_url_masked"] = None
    if not raw:
        checks.append(Check("database_url", False, "DATABASE_URL_MISSING",
                            "未显式设置 DATABASE_URL；T01 不读 .env 兜底（避免落到正式库）"))
        ordinary = ProbeResult(False, "SKIPPED_NO_URL", "未提供 DATABASE_URL，未执行探针")
        return decide(checks=checks, info=info, ordinary=ordinary,
                      exclusive=ProbeResult(False, "SKIPPED_NO_URL", "未执行", ))

    try:
        url = _load_url(raw)
    except Exception as exc:  # noqa: BLE001
        checks.append(Check("database_url", False, "DATABASE_URL_UNPARSEABLE", f"{type(exc).__name__}: {exc}"))
        ordinary = ProbeResult(False, "SKIPPED_NO_URL", "URL 无法解析，未执行探针")
        return decide(checks=checks, info=info, ordinary=ordinary,
                      exclusive=ProbeResult(False, "SKIPPED_NO_URL", "未执行"))

    info["database_url_dialect"] = url.get_backend_name()
    info["database_url_masked"] = mask_database_url(url)
    checks.append(Check("database_url", True, "OK", "已显式提供 DATABASE_URL"))

    issues = safety_issues(url, tmp_dir=TMP_DIR, formal_paths=formal_db_candidates(
        runnerdata_home=os.environ.get("RUNNERDATA_HOME")))
    for issue in issues:
        checks.append(Check("safety_gate", False, issue.code, issue.message))
    if not issues:
        checks.append(Check("safety_gate", True, "OK", f"目标位于 {TMP_DIR.resolve()} 内"))

    head, head_detail = _alembic_head()
    info["alembic_head"] = head
    checks.append(Check("alembic_head", head is not None,
                        "OK" if head else "ALEMBIC_HEAD_UNREADABLE", head or head_detail))

    dir_ok, dir_detail = _dir_writable(TMP_DIR)
    checks.append(Check("tmp_pytest_writable", dir_ok,
                        "OK" if dir_ok else "TMP_DIR_NOT_WRITABLE", dir_detail))

    # 安全门禁未通过时，绝不建引擎、绝不做探针
    if issues:
        skipped = ProbeResult(False, "SKIPPED_UNSAFE_TARGET", "安全门禁未通过，未执行任何数据库操作")
        return decide(checks=checks, info=info, ordinary=skipped,
                      exclusive=ProbeResult(False, "SKIPPED_UNSAFE_TARGET", "未执行"))

    target = Path(url.database).resolve()
    info["target_parent_is_tmp_pytest"] = True
    target_ok, target_code, target_detail = inspect_target_readonly(target)
    info["target_state"] = {"code": target_code, "detail": target_detail}
    checks.append(Check("target_readonly_open", target_ok, target_code, target_detail))

    probe_path = _probe_file(target, "ordinary")
    info["probe_path_ordinary"] = str(probe_path)
    ordinary = run_probe(probe_path)
    checks.append(Check("sqlite_ordinary_write", ordinary.ok, ordinary.code, ordinary.message))

    if exclusive:
        exclusive_path = _probe_file(target, "exclusive")
        info["probe_path_exclusive"] = str(exclusive_path)
        exclusive_probe = run_probe(exclusive_path, exclusive=True)
    else:
        exclusive_probe = ProbeResult(False, "SKIPPED_BY_FLAG", "未执行独占诊断")
    checks.append(Check(
        "exclusive_mode_diagnostic", True,
        "DIAGNOSTIC_ONLY",
        f"exclusive_ok={exclusive_probe.ok}（仅诊断，不参与放行）",
        critical=False,
    ))

    leftovers = ordinary.leftover + exclusive_probe.leftover
    info["probe_leftovers"] = leftovers
    checks.append(Check(
        "probe_artifacts_cleaned", not leftovers,
        "OK" if not leftovers else "PROBE_ARTIFACT_LEFTOVER",
        "探针文件已删除" if not leftovers else f"残留 {len(leftovers)} 个（句柄延迟）：{leftovers[:3]}",
        critical=False,
    ))

    return decide(checks=checks, info=info, ordinary=ordinary, exclusive=exclusive_probe)


def _print_human(result: Verdict) -> None:
    info = result.info
    print("RunnerData Phase 1 · T01 环境与入口自检")
    print("-" * 62)
    v = info.get("versions", {})
    print(f"Python      : {v.get('python')}")
    print(f"SQLite      : {v.get('sqlite')}")
    print(f"SQLAlchemy  : {v.get('sqlalchemy')}")
    print(f"DB dialect  : {info.get('database_url_dialect') or '-'}")
    print(f"DB path     : {info.get('database_url_masked') or '-'}")
    print(f"Alembic head: {info.get('alembic_head') or '-'}")
    print("-" * 62)
    for check in result.checks:
        mark = "OK  " if check.ok else "FAIL"
        print(f"[{mark}] {check.name:<24} {check.code:<26} {check.detail}")
    print("-" * 62)
    print(f"普通模式探针: ok={result.ordinary_probe.ok} code={result.ordinary_probe.code} "
          f"size={result.ordinary_probe.size_bytes} journal={result.ordinary_probe.journal_mode} "
          f"{result.ordinary_probe.duration_ms}ms")
    print(f"独占模式诊断: ok={result.exclusive_probe.ok} code={result.exclusive_probe.code} "
          f"（仅诊断，不参与放行）")
    print("-" * 62)
    print(f"VERDICT     : {result.verdict}")
    for step in result.next_steps:
        print(f"下一步建议  : {step}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="RunnerData Phase 1 T01 环境与入口自检")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出（可用于证据归档）")
    parser.add_argument("--no-exclusive", action="store_true", help="跳过独占模式诊断")
    args = parser.parse_args(argv)

    result = evaluate(exclusive=not args.no_exclusive)
    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        _print_human(result)
    return 0 if result.verdict == PREFLIGHT_OK else 2


if __name__ == "__main__":
    raise SystemExit(main())
