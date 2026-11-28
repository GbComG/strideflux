"""Real-process regressions: no survivor after parent death, accurate PID record, job reaping."""

import json
import os
import subprocess
import sys
import time
from hashlib import sha256

import pytest

from app.services import garmin_sidecar as sidecar

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows process/job semantics")


def _bundle(path):
    path.mkdir()
    files = {}
    for name in sidecar._FILES:
        data = ("test stub " + name).encode()
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_bytes(data)
        files[name] = sha256(data).hexdigest()
    (path / "sidecar-manifest.json").write_text(
        json.dumps({"upstream_commit": sidecar.UPSTREAM, "files": files}), encoding="utf-8"
    )
    return path


def _spawn():
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _kill(proc):
    if proc.poll() is None:
        proc.kill()
        proc.wait(timeout=5)


def _wait_exit(proc, timeout=5.0):
    """Wait for a terminated process to actually report an exit code.

    ``sidecar._terminate`` calls Win32 ``TerminateProcess``, which is asynchronous: the exit
    is signaled shortly afterwards, not by the time that call returns. Asserting ``poll()``
    immediately after ``stop()`` therefore races the OS. The invariant stays the same
    (the survivor must be reclaimed); only the observation is given a bounded deadline,
    matching ``test_job_close_kills_child``.
    """
    deadline = time.time() + timeout
    while proc.poll() is None and time.time() < deadline:
        time.sleep(0.05)
    return proc.poll() is not None


def _manager(tmp_path, monkeypatch, owner=42):
    runtime = _bundle(tmp_path / "bundle")
    data = tmp_path / "data"
    manager = sidecar.GarminSidecar(runtime, data, owner=owner)
    (manager.data / "credentials").mkdir(parents=True, exist_ok=True)
    (manager.data / "credentials/garmin_tokens.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(sidecar, "_make_private", lambda path: path.mkdir(parents=True, exist_ok=True))
    return manager


def test_state_record_matches_child_and_is_cleared_on_stop(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch)
    child = _spawn()
    monkeypatch.setattr(sidecar.subprocess, "Popen", lambda *a, **k: child)
    try:
        manager.start()
        state = manager._read_state()
        assert state is not None
        assert state["pid"] == child.pid
        assert state["port"] == manager._port
        assert state["created"] == sidecar._process_created(child.pid)
        assert manager._guard.last_result == "job"
    finally:
        manager.stop()
    assert manager._read_state() is None
    assert child.poll() is not None


def test_verified_survivor_from_previous_parent_is_terminated(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch)
    survivor = _spawn()
    try:
        state = {
            "pid": survivor.pid,
            "port": 1,
            "created": sidecar._process_created(survivor.pid),
            "upstream_commit": sidecar.UPSTREAM,
        }
        manager._state_path().write_text(json.dumps(state), encoding="utf-8")
        assert sidecar.GarminSidecar(
            manager.runtime, tmp_path / "data", owner=42
        ).status()["last_event"] == "stale_record_present"

        replacement = _spawn()
        monkeypatch.setattr(sidecar.subprocess, "Popen", lambda *a, **k: replacement)
        try:
            manager.start()
        finally:
            _kill(replacement)
        assert _wait_exit(survivor)
        assert manager._guard.last_result == "job"
        assert "stale_terminated" in (manager.data / "lifecycle.log").read_text(encoding="utf-8")
        assert manager._read_state()["pid"] == replacement.pid
    finally:
        _kill(survivor)
        manager.stop()


def test_pid_reuse_or_foreign_record_is_never_terminated(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch)
    state = {"pid": os.getpid(), "port": 1, "created": 0, "upstream_commit": sidecar.UPSTREAM}
    manager._state_path().write_text(json.dumps(state), encoding="utf-8")
    assert manager._reconcile() == "unverified"
    assert manager._read_state() is None


def test_stop_without_start_reclaims_verified_survivor(tmp_path, monkeypatch):
    manager = _manager(tmp_path, monkeypatch)
    survivor = _spawn()
    try:
        manager._state_path().write_text(json.dumps({
            "pid": survivor.pid, "port": 2,
            "created": sidecar._process_created(survivor.pid),
            "upstream_commit": sidecar.UPSTREAM,
        }), encoding="utf-8")
        manager.stop()
        assert _wait_exit(survivor)
        assert manager._read_state() is None
        assert "stale_terminated" in (manager.data / "lifecycle.log").read_text(encoding="utf-8")
    finally:
        _kill(survivor)


def test_job_close_kills_child(tmp_path):
    from app.core.process_guard import ProcessGuard

    guard = ProcessGuard()
    child = _spawn()
    try:
        assert guard.assign(child) == "job"
        guard.close()
        deadline = time.time() + 5
        while child.poll() is None and time.time() < deadline:
            time.sleep(0.05)
        assert child.poll() is not None
    finally:
        _kill(child)
        guard.close()
