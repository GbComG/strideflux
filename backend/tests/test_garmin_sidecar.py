"""Exercise only fabricated processes, package files and readiness responses."""

import json
from hashlib import sha256
from unittest.mock import MagicMock, Mock

import pytest

from app.adapters.base import AdapterError
from app.core.errors import ConflictError
from app.services import garmin_sidecar as sidecar


def _bundle(path):
    path.mkdir()
    files = {}
    for name in sidecar._FILES:
        data = ("test stub " + name).encode()
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_bytes(data)
        files[name] = sha256(data).hexdigest()
    (path / "sidecar-manifest.json").write_text(json.dumps({
        "upstream_commit": sidecar.UPSTREAM, "files": files,
    }), encoding="utf-8")
    return path


def test_lifecycle_uses_only_owned_processes_and_private_auth(tmp_path, monkeypatch):
    runtime = _bundle(tmp_path / "bundle")
    manager = sidecar.GarminSidecar(runtime, tmp_path, owner=42)
    child_auth = Mock()
    child_auth.poll.return_value = None
    child_server = Mock()
    child_server.poll.return_value = None
    popen = Mock(side_effect=[child_auth, child_server])
    monkeypatch.setattr(sidecar.subprocess, "Popen", popen)
    monkeypatch.setattr(sidecar, "_make_private", lambda path: path.mkdir(parents=True, exist_ok=True))
    assert manager.status()["state"] == "stopped"
    with pytest.raises(ConflictError):
        manager.start()
    manager.authorize()
    assert manager.status()["state"] == "authorizing"
    with pytest.raises(ConflictError):
        manager.start()
    child_auth.poll.return_value = 0
    (manager.data / "credentials").mkdir()
    (manager.data / "credentials/garmin_tokens.json").write_text("{}", encoding="utf-8")
    manager.start()
    args, kwargs = popen.call_args
    assert args == ([str(runtime / sidecar._SERVER)],)
    assert kwargs["env"]["GARMIN_MCP_HOST"] == "127.0.0.1"
    assert kwargs["env"]["GARMIN_MCP_TRANSPORT"] == "streamable-http"
    assert kwargs["cwd"] == manager.data

    loopback = Mock()
    loopback.get.return_value.status_code = 200
    client = MagicMock()
    loopback.get.return_value.json.return_value = {"status": "ready"}
    client.return_value.__enter__.return_value = loopback
    monkeypatch.setattr(sidecar.httpx, "Client", client)
    with pytest.raises(AdapterError):
        manager.binding(43)
    loopback.get.assert_not_called()
    url, token = manager.binding(42)
    assert url.startswith("http://127.0.0.1:") and url.endswith("/mcp")
    assert token == kwargs["env"]["GARMIN_MCP_HTTP_TOKEN"]
    assert manager.status()["state"] == "ready"
    client.assert_called_with(trust_env=False, timeout=0.8, follow_redirects=False)
    manager.stop()
    child_server.terminate.assert_called_once()
    child_auth.terminate.assert_not_called()
    assert manager.status()["state"] == "stopped"
    assert token not in (manager.data / "lifecycle.log").read_text(encoding="utf-8")


def test_missing_or_changed_bundle_blocks_execution(tmp_path, monkeypatch):
    missing = sidecar.GarminSidecar(tmp_path / "missing", tmp_path, owner=42)
    assert missing.status()["state"] == "not_bundled"
    runtime = _bundle(tmp_path / "bundle")
    manager = sidecar.GarminSidecar(runtime, tmp_path, owner=42)
    (runtime / sidecar._SERVER).write_bytes(b"changed")
    popen = Mock()
    monkeypatch.setattr(sidecar.subprocess, "Popen", popen)
    with pytest.raises(ConflictError):
        manager.authorize()
    popen.assert_not_called()
