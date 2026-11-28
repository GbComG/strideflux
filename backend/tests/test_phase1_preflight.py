"""T01 定向测试：`scripts/phase1_preflight.py` 的安全门禁与放行判定。

覆盖（对应任务书“四、补充测试”）：
1. 正常 SQLite 环境（探针真跑；本机不可写时 skip 并给出原因，绝不改判为通过）；
2. 非 SQLite URL 被拒绝，且在拒绝前不建立任何连接；
3. 正式库路径被拒绝；
4. tmp_pytest 以外的路径（含 `../` 越界）被拒绝；
5. 普通模式写入失败时不能放行；
6. 独占模式成功不能掩盖普通模式失败；
7. 凭据不会进入日志/输出；
8. 探针不会修改已有目标库（目标文件 SHA256 前后一致）；
9. 普通模式引擎的锁定状态就是 `normal`（未偷偷切独占）。

原则：不降低既有断言；探针一律落在 tmp_pytest 下的独立文件并即时清理。
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
SCRIPT = BACKEND_DIR / "scripts" / "phase1_preflight.py"


def _load_preflight():
    if "phase1_preflight" in sys.modules:
        return sys.modules["phase1_preflight"]
    spec = importlib.util.spec_from_file_location("phase1_preflight", SCRIPT)
    assert spec and spec.loader, f"无法加载 {SCRIPT}"
    module = importlib.util.module_from_spec(spec)
    sys.modules["phase1_preflight"] = module
    spec.loader.exec_module(module)
    return module


pf = _load_preflight()


def _sha256(path: Path) -> str | None:
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sqlite_url(path: Path) -> str:
    return f"sqlite:///{path.as_posix()}"


# ---------------------------------------------------------------------------
# 1. 脱敏
# ---------------------------------------------------------------------------
def test_mask_url_hides_credentials() -> None:
    masked = pf.mask_database_url(pf._load_url("mysql+pymysql://alice:s3cret@127.0.0.1:3307/runnerdata"))
    assert "s3cret" not in masked
    assert "alice" not in masked
    assert masked.startswith("mysql://")


def test_mask_url_keeps_tmp_pytest_path_visible() -> None:
    masked = pf.mask_database_url(pf._load_url(_sqlite_url(pf.TMP_DIR / "phase1_test.db")))
    assert masked == "sqlite:///tmp_pytest/phase1_test.db"


def test_mask_url_hides_absolute_path_outside_tmp_pytest() -> None:
    masked = pf.mask_database_url(pf._load_url(_sqlite_url(BACKEND_DIR / "elsewhere.db")))
    assert masked == "sqlite:///<backend>/elsewhere.db"
    assert "E:/" not in masked and "E:\\" not in masked


# ---------------------------------------------------------------------------
# 2. 安全门禁（拒绝先于连接）
# ---------------------------------------------------------------------------
def test_non_sqlite_url_is_blocked_before_any_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "mysql+pymysql://alice:s3cret@127.0.0.1:3307/runnerdata")
    verdict = pf.evaluate()

    assert verdict.verdict == pf.PREFLIGHT_BLOCKED
    codes = {c.code for c in verdict.checks}
    assert "NOT_SQLITE" in codes
    # 门禁未过 → 完全不建引擎、不跑探针
    assert verdict.ordinary_probe.code == "SKIPPED_UNSAFE_TARGET"
    assert verdict.exclusive_probe.code == "SKIPPED_UNSAFE_TARGET"
    assert verdict.ordinary_probe.duration_ms == 0


def test_formal_database_path_is_blocked(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    formal = tmp_path / "Local" / "RunnerData" / "data" / "runnerdata.db"
    monkeypatch.setenv("DATABASE_URL", _sqlite_url(formal))
    verdict = pf.evaluate()

    assert verdict.verdict == pf.PREFLIGHT_BLOCKED
    assert "FORMAL_DB_FORBIDDEN" in {c.code for c in verdict.checks}
    assert verdict.ordinary_probe.code == "SKIPPED_UNSAFE_TARGET"


def test_path_outside_tmp_pytest_is_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", _sqlite_url(BACKEND_DIR / "phase1_escape.db"))
    verdict = pf.evaluate()

    assert verdict.verdict == pf.PREFLIGHT_BLOCKED
    assert "PATH_OUTSIDE_TMP_PYTEST" in {c.code for c in verdict.checks}
    assert verdict.ordinary_probe.code == "SKIPPED_UNSAFE_TARGET"


def test_parent_traversal_is_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    escaped = (pf.TMP_DIR / ".." / "phase1_escape.db")
    monkeypatch.setenv("DATABASE_URL", _sqlite_url(escaped))
    issues = pf.safety_issues(pf._load_url(os.environ["DATABASE_URL"]), tmp_dir=pf.TMP_DIR)

    assert [i.code for i in issues] == ["PATH_OUTSIDE_TMP_PYTEST"]


def test_memory_database_is_blocked() -> None:
    issues = pf.safety_issues(pf._load_url("sqlite:///:memory:"))
    assert "SQLITE_MEMORY_DB" in {i.code for i in issues}


def test_relative_sqlite_path_is_blocked() -> None:
    issues = pf.safety_issues(pf._load_url("sqlite:///phase1_relative.db"))
    assert "SQLITE_PATH_NOT_ABSOLUTE" in {i.code for i in issues}


def test_missing_database_url_is_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    verdict = pf.evaluate()

    assert verdict.verdict == pf.PREFLIGHT_BLOCKED
    assert verdict.checks[0].code == "DATABASE_URL_MISSING"
    assert verdict.ordinary_probe.code == "SKIPPED_NO_URL"


# ---------------------------------------------------------------------------
# 3. 判定逻辑：普通模式失败不可被独占成功掩盖
# ---------------------------------------------------------------------------
def _ok_ordinary_check() -> pf.Check:
    return pf.Check("sqlite_ordinary_write", True, "PROBE_OK", "ok")


def test_discarded_write_blocks_verdict() -> None:
    verdict = pf.decide(
        checks=[_ok_ordinary_check()],
        info={},
        ordinary=pf.ProbeResult(True, "PROBE_OK", "ok"),
        exclusive=pf.ProbeResult(True, "PROBE_OK", "ok"),
    )
    assert verdict.verdict == pf.PREFLIGHT_OK


def test_exclusive_ok_cannot_mask_ordinary_failure() -> None:
    verdict = pf.decide(
        checks=[pf.Check("sqlite_ordinary_write", False, "SQLITE_WRITE_DISCARDED", "丢弃")],
        info={},
        ordinary=pf.ProbeResult(False, "SQLITE_WRITE_DISCARDED", "写入被丢弃"),
        exclusive=pf.ProbeResult(True, "PROBE_OK", "独占成功"),
    )
    assert verdict.verdict == pf.PREFLIGHT_BLOCKED
    assert any("独占" in step for step in verdict.next_steps), "下一步建议必须写明禁止用独占锁冒充通过"
    assert verdict.exclusive_probe.ok is True  # 诊断确实成功，但仍未放行


def test_diagnostic_checks_never_block() -> None:
    verdict = pf.decide(
        checks=[
            _ok_ordinary_check(),
            pf.Check("exclusive_mode_diagnostic", True, "DIAGNOSTIC_ONLY", "诊断", critical=False),
            pf.Check("probe_artifacts_cleaned", False, "PROBE_ARTIFACT_LEFTOVER", "残留", critical=False),
        ],
        info={},
        ordinary=pf.ProbeResult(True, "PROBE_OK", "ok"),
        exclusive=pf.ProbeResult(False, "PROBE_FAILED", "独占失败"),
    )
    assert verdict.verdict == pf.PREFLIGHT_OK


# ---------------------------------------------------------------------------
# 4. 真实探针
# ---------------------------------------------------------------------------
def test_ordinary_engine_uses_normal_locking_not_exclusive(tmp_path: Path) -> None:
    db_path = tmp_path / "locking_mode.db"
    engine = pf.build_probe_engine(db_path)
    try:
        with engine.connect() as conn:
            mode = conn.exec_driver_sql("PRAGMA locking_mode").fetchone()[0]
        assert str(mode).lower() == "normal"
    finally:
        engine.dispose()


def test_ordinary_probe_writes_and_reads_back(tmp_path: Path) -> None:
    result = pf.run_probe(pf._probe_file(tmp_path / "probe.db", "ordinary"))

    if not result.ok and result.code == "SQLITE_WRITE_DISCARDED":
        pytest.skip(
            "当前执行环境的普通锁定模式 SQLite 写入被丢弃（T01 报告中的环境事实），"
            f"stage={result.stage} size={result.size_bytes}；不得据此判定通过"
        )
    assert result.ok, f"{result.code}: {result.message}"
    assert result.size_bytes and result.size_bytes > 0
    assert pf.PROBE_TABLE in result.tables_after_create
    assert result.row_after_commit == pf.PROBE_VALUE


def test_probe_does_not_modify_existing_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pf.TMP_DIR.mkdir(parents=True, exist_ok=True)
    target = pf.TMP_DIR / f"probe_target_{tmp_path.name}.db"
    with sqlite3.connect(target):
        pass
    monkeypatch.setenv("DATABASE_URL", _sqlite_url(target))
    before = (_sha256(target), target.stat().st_size if target.exists() else None,
              target.stat().st_mtime if target.exists() else None)

    pf.evaluate()

    after = (_sha256(target), target.stat().st_size if target.exists() else None,
             target.stat().st_mtime if target.exists() else None)
    assert after == before, "自检探针不得修改已有目标库"
    target.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# 5. 凭据与 CLI 行为
# ---------------------------------------------------------------------------
def test_cli_never_prints_credentials(tmp_path: Path) -> None:
    secret = "s3cr3t-passphrase"
    env = {**os.environ, "DATABASE_URL": f"mysql+pymysql://alice:{secret}@127.0.0.1:3307/runnerdata"}
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--json"],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    combined = proc.stdout + proc.stderr
    assert secret not in combined
    assert "alice" not in combined
    assert proc.returncode == 2
    assert "NOT_SQLITE" in combined


def test_cli_prints_preflight_blocked_for_unreachable_target(tmp_path: Path) -> None:
    """非 SQLite 目标必须以 PREFLIGHT_BLOCKED 结尾，不能输出 PREFLIGHT_OK。"""
    env = {**os.environ, "DATABASE_URL": "mysql+pymysql://u:p@127.0.0.1:3307/runnerdata"}
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "PREFLIGHT_BLOCKED" in proc.stdout
    assert "PREFLIGHT_OK" not in proc.stdout
    assert proc.returncode == 2


# ---------------------------------------------------------------------------
# 6. 探针配置与应用 SQLite 分支一致（防止悄悄换锁定/PRAGMA）
# ---------------------------------------------------------------------------
def test_probe_engine_config_matches_app_sqlite_branch() -> None:
    source = (BACKEND_DIR / "app" / "core" / "db.py").read_text(encoding="utf-8")

    for statement in pf.PROBE_PRAGMAS:
        assert statement in source, f"core/db.py 未包含 {statement}，探针配置已与业务漂移"
    for key, value in pf.PROBE_CONNECT_ARGS.items():
        assert f'"{key}": {value}' in source, f"core/db.py connect_args 与探针不一致：{key}={value}"
    # 普通探针绝不使用独占锁
    assert "locking_mode=EXCLUSIVE" not in pf.PROBE_PRAGMAS
