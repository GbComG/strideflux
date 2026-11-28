"""Check real loopback HTTP startup and a fresh SQLite migration for public CI."""

from __future__ import annotations

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

HEALTH = "/api/v1/system/health"
HEAD = "0012_agent_currencies"


def check(base_url: str, process: subprocess.Popen) -> None:
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + 60
    while True:
        if process.poll() is not None:
            raise RuntimeError("RunnerData exited before it served health")
        try:
            with opener.open(base_url + HEALTH, timeout=2) as response:
                status = json.load(response)
            break
        except (URLError, TimeoutError):
            if time.monotonic() >= deadline:
                raise RuntimeError("RunnerData did not serve health within 60 seconds") from None
            time.sleep(0.2)

    assert status["status"] == status["db"] == "ok", status
    assert status["migration"] == HEAD, status
    for endpoint in ("/api/v1/sources", "/api/v1/activities", "/api/v1/agent/tools"):
        with opener.open(base_url + endpoint, timeout=5) as response:
            assert response.status == 200
            json.load(response)
    print(f"Loopback HTTP and feature endpoints OK; SQLite health reports {HEAD}", flush=True)


@contextmanager
def temporary_profile():
    directory = tempfile.TemporaryDirectory(prefix="runnerdata-public-smoke-")
    try:
        yield Path(directory.name)
    finally:
        deadline = time.monotonic() + 4
        while True:
            try:
                directory.cleanup()
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in {32, 33} or time.monotonic() >= deadline:
                    raise
                time.sleep(0.2)


def main() -> None:
    backend = Path(__file__).resolve().parents[1]
    with temporary_profile() as root:
        home = root / "home"
        db = home / "data" / "runnerdata.db"
        assert not db.exists()
        environment = {
            key: value for key, value in os.environ.items()
            if not key.startswith("RUNNERDATA_") and key not in {"DATABASE_URL", "APP_ENCRYPTION_KEY"}
        }
        environment.update(
            RUNNERDATA_HOME=str(home),
            RUNNERDATA_DESKTOP="1",
            RUNNERDATA_COROS_PROXY="",
            APP_ENV="test",
            PYTHONUTF8="1",
        )
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        log = root / "startup.log"
        with log.open("wb") as output:
            process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
                cwd=backend,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
            try:
                check(url, process)
                assert db.is_file()
                with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
                    assert connection.execute("SELECT version_num FROM alembic_version").fetchall() == [(HEAD,)]
                    assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                    assert not connection.execute("PRAGMA foreign_key_check").fetchall()
                print("Fresh SQLite database migrated, integrity_check and foreign_key_check OK")
            except Exception:
                print(log.read_text(encoding="utf-8", errors="replace"), file=sys.stderr)
                raise
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)


if __name__ == "__main__":
    main()
