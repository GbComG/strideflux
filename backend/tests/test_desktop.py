import sqlite3
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from app.desktop import local_application


def test_desktop_one_use_session_and_same_origin(tmp_path, seeded_user):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>RunnerData</html>", encoding="utf-8")
    app, bootstrap = local_application(tmp_path, 8765, "fixture-session")
    url = urlsplit(bootstrap)
    ticket_path = url.path + "?" + url.query
    base = "http://127.0.0.1:8765"
    with TestClient(app, base_url=base) as browser:
        assert browser.get("/api/v1/system/health").json()["status"] == "ok"
        assert browser.get("/api/v1/agent/plans").status_code == 401
        assert browser.get("/", headers={"Host": "invalid.local"}).status_code == 403
        opened = browser.get(ticket_path, follow_redirects=False)
        assert opened.status_code == 303 and opened.headers["location"] == "/"
        assert "httponly" in opened.headers["set-cookie"].lower()
        assert browser.get(ticket_path).status_code == 403
        assert browser.get("/").text == "<html>RunnerData</html>"
        assert browser.get("/agent").text == "<html>RunnerData</html>"
        assert browser.get("/api/v1/not-found").status_code == 404
        assert browser.get("/api/v1/agent/plans").status_code == 200
        route = "/api/v1/agent/conversations"
        assert browser.post(route, json={}, headers={"Origin": "http://external.invalid"}).status_code == 403
        assert browser.post(route, json={}, headers={"Origin": base}).status_code == 201


def test_desktop_coros_callback_is_exact_unauthenticated_route(tmp_path, seeded_user):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>RunnerData</html>", encoding="utf-8")
    app, bootstrap = local_application(tmp_path, 8765, "fixture-session")
    base = "http://127.0.0.1:8765"
    with TestClient(app, base_url=base) as browser:
        # 外部 OAuth 回跳不带 SameSite=Strict 会话 Cookie；只放行精确 callback，
        # 其他 API 仍然需要桌面会话。
        callback = browser.get(
            "/api/v1/sources/coros/callback?state=not-a-real-state&code=synthetic",
            follow_redirects=False,
        )
        assert callback.status_code == 303
        assert "coros=error" in callback.headers["location"]
        assert browser.get("/api/v1/sources").status_code == 401


def test_desktop_backup_and_restore_profile(tmp_path, monkeypatch):
    from app.core.config import get_settings
    from app.core.sqlite_guard import ensure_sqlite_ready
    from app.desktop_maintenance import backup_profile, profile_database, restore_profile
    from app.services.backup_service import BackupError

    source = tmp_path / "source"
    try:
        with monkeypatch.context() as env:
            env.delenv("DATABASE_URL", raising=False)
            env.setenv("RUNNERDATA_DESKTOP", "1")
            env.setenv("RUNNERDATA_HOME", str(source))
            get_settings.cache_clear()
            ensure_sqlite_ready(get_settings())
    finally:
        get_settings.cache_clear()
    destination = tmp_path / "recovered"
    backup = backup_profile(source, tmp_path / "exports")
    assert backup.file_path.is_file() and backup.manifest_path.is_file()

    with pytest.raises(BackupError, match="DESTINATION_NOT_EMPTY"):
        restore_profile(backup.file_path, source, source)
    restored = restore_profile(backup.file_path, destination, source)
    assert restored.target_path == profile_database(destination)
    assert restored.sha256 == backup.sha256
    with sqlite3.connect(restored.target_path) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == ("0012_agent_currencies",)
    with pytest.raises(BackupError, match="DESTINATION_NOT_EMPTY"):
        restore_profile(backup.file_path, destination, source)
    backup.manifest_path.unlink()
    with pytest.raises(BackupError, match="BACKUP_INVALID"):
        restore_profile(backup.file_path, tmp_path / "invalid", source)
    assert not profile_database(tmp_path / "invalid").exists()


def test_desktop_occupied_port_stops_without_alternate_listener(tmp_path, monkeypatch, capsys):
    import errno
    import sys
    from app import desktop
    from app.core import credential_key

    (tmp_path / "index.html").write_text("<html>RunnerData</html>", encoding="utf-8")
    for key in ("DATABASE_URL", "RUNNERDATA_HOME", "RUNNERDATA_DESKTOP", "CORS_ORIGINS", "API_V1_PREFIX"):
        monkeypatch.setenv(key, "")
    monkeypatch.setattr(credential_key, "ensure_root_key_for_desktop", lambda _: None)
    monkeypatch.setattr(sys, "argv", ["RunnerData", "--frontend", str(tmp_path), "--data-root", str(tmp_path)])
    binds = []

    class OccupiedSocket:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def setsockopt(self, *args):
            assert args == (desktop.socket.SOL_SOCKET, desktop.socket.SO_EXCLUSIVEADDRUSE, 1)

        def bind(self, address):
            binds.append(address)
            raise OSError(errno.EADDRINUSE, "occupied")

    monkeypatch.setattr(desktop.socket, "socket", OccupiedSocket)
    with pytest.raises(SystemExit) as exit_info:
        desktop.main()
    assert exit_info.value.code == 1
    assert binds == [("127.0.0.1", 8765)]
    assert "127.0.0.1:8765" in capsys.readouterr().err


def test_desktop_rejects_non_contract_port_before_start(tmp_path, monkeypatch, capsys):
    import sys
    from app import desktop

    (tmp_path / "index.html").write_text("<html>RunnerData</html>", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "RunnerData", "--frontend", str(tmp_path), "--data-root", str(tmp_path), "--port", "43123",
    ])
    with pytest.raises(SystemExit) as exit_info:
        desktop.main()
    assert exit_info.value.code == 2
    assert "fixed loopback port 8765" in capsys.readouterr().err
