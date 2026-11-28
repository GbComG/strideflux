"""T1-T6 / T21-T22：跨进程迁移锁行为。"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.core.sqlite_migration_lock import MigrationLock, MigrationLockError

BACKEND_DIR = Path(__file__).resolve().parents[1]


def test_single_process_mutex_and_file_retained(tmp_path):
    first = MigrationLock(tmp_path, timeout_s=1.0).acquire()
    try:
        assert first.locked
        assert first.lock_path.exists()
        second = MigrationLock(tmp_path, timeout_s=0.2)
        with pytest.raises(MigrationLockError) as exc:
            second.acquire()
        assert exc.value.code == "MIGRATION_LOCK_TIMEOUT"
    finally:
        first.release()
    assert first.lock_path.exists()
    later = MigrationLock(tmp_path, timeout_s=1.0).acquire()
    later.release()
    assert later.lock_path.exists()


def test_release_on_exception(tmp_path):
    lock = MigrationLock(tmp_path, timeout_s=1.0)
    with pytest.raises(RuntimeError):
        with lock:
            raise RuntimeError("simulated migration failure")
    assert lock.locked is False
    replacement = MigrationLock(tmp_path, timeout_s=1.0).acquire()
    replacement.release()


def test_permission_or_missing_parent_fails_immediately(tmp_path):
    missing = tmp_path / "missing"
    lock = MigrationLock(missing, timeout_s=2.0)
    with pytest.raises(MigrationLockError) as exc:
        lock.acquire()
    assert exc.value.code == "MIGRATION_LOCK_OPEN_FAILED"


def test_multiprocess_lock_contention_and_handoff(tmp_path):
    script = r"""
import sys, time
from app.core.sqlite_migration_lock import MigrationLock
with MigrationLock(sys.argv[1], timeout_s=5):
    print("LOCKED", flush=True)
    time.sleep(1.0)
"""
    proc = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=BACKEND_DIR,
        env={**os.environ, "PYTHONPATH": str(BACKEND_DIR), "PYTHONUNBUFFERED": "1"},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = proc.stdout.readline().strip()
        assert line == "LOCKED", f"child={line!r} stderr={proc.stderr.read()!r}"
        waiter = MigrationLock(tmp_path, timeout_s=0.4)
        with pytest.raises(MigrationLockError) as exc:
            waiter.acquire()
        assert exc.value.code == "MIGRATION_LOCK_TIMEOUT"
        proc.wait(timeout=5)
        assert proc.returncode == 0
        handoff = MigrationLock(tmp_path, timeout_s=1.0).acquire()
        handoff.release()
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)


def test_lock_file_is_not_deleted_after_release(tmp_path):
    lock = MigrationLock(tmp_path)
    lock.acquire()
    lock.release()
    assert lock.lock_path.exists()
    assert lock.lock_path.read_bytes() in (b"\x00", b"\x00\x00")


def test_forced_terminate_releases_lock_for_successor(tmp_path):
    """持锁子进程被强制终止后，后继进程必须能取得同一把锁；锁文件保留。"""
    script = r"""
import sys, time
from app.core.sqlite_migration_lock import MigrationLock
MigrationLock(sys.argv[1], timeout_s=5).acquire()
print("LOCKED", flush=True)
time.sleep(30)
"""
    started = time.monotonic()
    proc = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=BACKEND_DIR,
        env={**os.environ, "PYTHONPATH": str(BACKEND_DIR), "PYTHONUNBUFFERED": "1"},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = proc.stdout.readline().strip()
        assert line == "LOCKED", f"child={line!r} stderr={proc.stderr.read()!r}"

        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        assert proc.returncode is not None
        assert proc.returncode != 0

        successor = MigrationLock(tmp_path, timeout_s=3.0).acquire()
        successor.release()
        assert successor.lock_path.exists()
        assert time.monotonic() - started < 30.0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
