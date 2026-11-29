"""Own the packaged Garmin child processes and never expose their local bearer token."""

from hashlib import file_digest
from datetime import datetime, timezone
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
from threading import RLock

import httpx

from app.adapters.base import AdapterError
from app.adapters.garmin_contract import READ_TOOLS, T10_READ_TOOLS
from app.adapters.garmin_health import TOOL_PINS as HEALTH_TOOL_PINS
from app.core.errors import ConflictError
from app.core.logging import get_logger
from app.core.process_guard import ProcessGuard

logger = get_logger("runnerdata.garmin_sidecar")

UPSTREAM = "a2ca5fcac34524b83814fe2fcf3d479f8a75983f"
MANAGED = "runnerdata_garmin_sidecar"
_SERVER = "garmin-mcp/garmin-mcp.exe"
_AUTH = "garmin-mcp-auth/garmin-mcp-auth.exe"
_FILES = (_SERVER, _AUTH, "LICENSE", "THIRD_PARTY_NOTICES.txt")
_PRIVATE_DIRECTORY = """
$ErrorActionPreference = 'Stop'
$directory = $env:RUNNERDATA_GARMIN_PRIVATE_DIR
$ownerSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$principal = '*' + $ownerSid + ':(OI)(CI)F'
$icacls = Join-Path $env:SystemRoot 'System32/icacls.exe'
& $icacls $directory '/grant:r' $principal '/inheritance:r'
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$owner = [Security.Principal.SecurityIdentifier]::new($ownerSid)
$security = [IO.DirectoryInfo]::new($directory).GetAccessControl()
$rules = $security.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])
if (-not $security.AreAccessRulesProtected -or $rules.Count -ne 1 -or $rules[0].IdentityReference -ne $owner) {
    exit 1
}
"""
_STATE_FILE = "sidecar.state.json"


def _process_created(pid: int) -> int | None:
    """Creation timestamp of a live process, used to reject PID reuse."""
    if os.name != "nt":
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)  # query limited information
        if not handle:
            return None
        try:
            created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
            if not kernel32.GetProcessTimes(
                handle, ctypes.byref(created), ctypes.byref(exited),
                ctypes.byref(kernel), ctypes.byref(user),
            ):
                return None
            return (created.dwHighDateTime << 32) | created.dwLowDateTime
        finally:
            kernel32.CloseHandle(handle)
    except (OSError, AttributeError, ValueError, TypeError):
        return None


def _terminate(pid: int) -> bool:
    if os.name != "nt":
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x0001, False, pid)  # process terminate
        if not handle:
            return False
        try:
            return bool(kernel32.TerminateProcess(handle, 1))
        finally:
            kernel32.CloseHandle(handle)
    except (OSError, AttributeError, ValueError, TypeError):
        return False


def _make_private(path: Path) -> None:
    """Apply an inheritable local-user ACL before the sidecar writes tokens."""
    path.mkdir(parents=True, exist_ok=True)
    system = Path(os.environ["SystemRoot"])
    powershell = system / "System32/WindowsPowerShell/v1.0/powershell.exe"
    env = dict(os.environ, RUNNERDATA_GARMIN_PRIVATE_DIR=str(path))
    try:
        subprocess.run(
            [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _PRIVATE_DIRECTORY],
            check=True, env=env, timeout=10, capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        raise ConflictError("无法保护 Garmin 凭据目录") from None


def inspect_bundle(root: Path) -> bool:
    """Match all packaged files to the release manifest before using executable code."""
    try:
        manifest = json.loads((root / "sidecar-manifest.json").read_text(encoding="utf-8"))
        if manifest["upstream_commit"] != UPSTREAM:
            return False
        hashes = manifest["files"]
        if not isinstance(hashes, dict) or not set(_FILES) <= hashes.keys():
            return False
        actual = {
            item.relative_to(root).as_posix(): item for item in root.rglob("*")
            if item.is_file() and item.name != "sidecar-manifest.json"
        }
        if actual.keys() != hashes.keys():
            return False
        for name, path in actual.items():
            if not path.resolve().is_relative_to(root.resolve()):
                return False
            with path.open("rb") as f:
                if file_digest(f, "sha256").hexdigest() != hashes[name]:
                    return False
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


class GarminSidecar:
    def __init__(self, runtime: Path, data: Path, owner: int, notify=None) -> None:
        self.runtime = runtime
        self.data = data / "integrations" / "garmin" / str(owner)
        self.owner = owner
        self._notify = notify
        self._lock = RLock()
        self._server = None
        self._auth = None
        self._port: int | None = None
        self._token: str | None = None
        self._last_event = "stopped"
        self._available = inspect_bundle(runtime)
        self._guard = ProcessGuard()
        if self._read_state() is not None:
            self._last_event = "stale_record_present"

    def _state_path(self) -> Path:
        return self.data / _STATE_FILE

    def _read_state(self) -> dict | None:
        try:
            payload = json.loads(self._state_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    def _write_state(self) -> None:
        if self._server is None:
            return
        pid = getattr(self._server, "pid", None)
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return
        created = _process_created(pid)
        record = {
            "pid": pid,
            "port": self._port,
            "created": created or 0,
            "upstream_commit": UPSTREAM,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
        temporary = self._state_path().with_suffix(".tmp")
        try:
            temporary.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            temporary.replace(self._state_path())
        except OSError:
            temporary.unlink(missing_ok=True)
            self._record("state_record_unavailable")

    def _clear_state(self) -> None:
        self._state_path().unlink(missing_ok=True)

    def _reconcile(self) -> str:
        """Terminate a verified survivor of a previous parent, otherwise report it."""
        state = self._read_state()
        if state is None:
            return "none"
        pid = state.get("pid")
        created = state.get("created")
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or pid == os.getpid():
            self._clear_state()
            return "unverified"
        current = _process_created(pid)
        if current is None:
            self._clear_state()
            return "gone"
        if not isinstance(created, int) or created == 0 or current != created:
            self._clear_state()
            return "unverified"
        if not _terminate(pid):
            return "unverified"
        self._clear_state()
        return "terminated"


    def _record(self, event: str) -> None:
        self._last_event = event
        logger.info(event)
        self.data.mkdir(parents=True, exist_ok=True)
        log = self.data / "lifecycle.log"
        if log.exists() and log.stat().st_size > 65536:
            log.replace(self.data / "lifecycle.previous.log")
        with log.open("a", encoding="utf-8") as out:
            out.write(f"{datetime.now(timezone.utc).isoformat()} {event}\n")

    def _env(self) -> dict[str, str]:
        result = {key: value for key, value in os.environ.items()
                  if key.upper() in {"SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP"}}
        result.update(GARMIN_IS_CN="true",
                      GARMINTOKENS=str(self.data / "credentials"),
                      GARMINTOKENS_BASE64=str(self.data / "credentials.export"),
                      PYTHONNOUSERSITE="1")
        return result

    def _require_bundle(self) -> None:
        if not self._available or not inspect_bundle(self.runtime):
            raise ConflictError("此版本未附带可核验的 Garmin Sidecar")

    def authorize(self) -> None:
        """Open the packaged interactive login. Only the user enters credentials or MFA."""
        with self._lock:
            self._require_bundle()
            if self._server and self._server.poll() is None:
                raise ConflictError("请先停止 Garmin 服务再进行授权")
            if self._auth and self._auth.poll() is None:
                raise ConflictError("Garmin 授权窗口已打开")
            if self._notify is None and getattr(sys, "frozen", False):
                raise ConflictError("请从桌面快捷方式打开长风赴遥，再进行 Garmin 授权。")
            _make_private(self.data)
            if self._notify is not None and os.name == "nt":
                from app.services.garmin_authorization import GarminAuthorization

                try:
                    self._auth = GarminAuthorization(self.runtime / _AUTH, self._env(),
                                                      self.data, self._notify, self._guard)
                except (OSError, AttributeError):
                    logger.exception("garmin_authorization_launch_failed")
                    raise ConflictError("无法打开 Garmin 授权窗口。请查看运行日志。") from None
            else:
                # The development CLI remains usable outside the packaged desktop.
                self._auth = subprocess.Popen(
                    [str(self.runtime / _AUTH), "--force-reauth"],
                    env=self._env(), cwd=self.data,
                )
                self._guard.assign(self._auth)
            self._record("authorization_window_opened")

    def start(self) -> None:
        with self._lock:
            if self._server and self._server.poll() is None:
                return
            reconciled = self._reconcile()
            if reconciled != "none":
                self._record(f"stale_{reconciled}")
            self._require_bundle()
            if self._auth and self._auth.poll() is None:
                raise ConflictError("请先完成 Garmin 授权窗口中的操作")
            if not (self.data / "credentials" / "garmin_tokens.json").is_file():
                self._record("garmin_credentials_missing")
                raise ConflictError("Garmin 授权尚未完成。请先完成授权，再启动服务。")
            _make_private(self.data)
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            token = secrets.token_urlsafe(32)
            env = self._env()
            env.update(GARMIN_MCP_TRANSPORT="streamable-http", GARMIN_MCP_HOST="127.0.0.1",
                       GARMIN_MCP_PORT=str(port), GARMIN_MCP_HTTP_TOKEN=token,
                       GARMIN_ENABLED_TOOLS=",".join((*READ_TOOLS, *T10_READ_TOOLS, *HEALTH_TOOL_PINS)))
            try:
                self._server = subprocess.Popen(
                    [str(self.runtime / _SERVER)], env=env, cwd=self.data,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError as exc:
                self._record("garmin_server_launch_failed")
                logger.exception("garmin_child_create_failed")
                raise ConflictError("无法启动 Garmin 服务。请查看运行日志。") from exc
            self._port = port
            self._token = token
            self._guard.assign(self._server)
            self._write_state()
            self._record("server_started")

    def _ready(self) -> bool:
        if self._server is None or self._server.poll() is not None:
            return False
        try:
            with httpx.Client(trust_env=False, timeout=0.8, follow_redirects=False) as client:
                reply = client.get(f"http://127.0.0.1:{self._port}/readyz")
                return reply.status_code == 200 and reply.json() == {"status": "ready"} and self._server.poll() is None
        except (httpx.HTTPError, ValueError):
            return False

    def binding(self, owner: int) -> tuple[str, str]:
        with self._lock:
            if owner != self.owner or not self._ready():
                raise AdapterError("Garmin Sidecar 未就绪，请到数据源页查看授权和服务状态", code="GARMIN_SIDECAR_NOT_READY")
            assert self._token is not None
            return f"http://127.0.0.1:{self._port}/mcp", self._token

    def status(self) -> dict:
        with self._lock:
            if not self._available:
                state = "not_bundled"
            elif self._auth and self._auth.poll() is None:
                state = "authorizing"
            elif self._server and self._server.poll() is None:
                state = "ready" if self._ready() else "starting_or_authorization_required"
            elif self._server:
                state = "exited"
                if self._last_event == "server_started":
                    self._record("garmin_server_exited")
                    logger.warning("garmin_child_exit_code", extra={"status": self._server.returncode})
            else:
                state = "stopped"
            event = getattr(self._auth, "result", None) if self._last_event == "authorization_window_opened" else None
            return {"state": state, "bundled": self._available,
                    "upstream_commit": UPSTREAM if self._available else None, "last_event": event or self._last_event}

    def stop(self) -> None:
        with self._lock:
            if self._server is None and self._auth is None:
                reconciled = self._reconcile()
                if reconciled != "none":
                    self._record(f"stale_{reconciled}")
            try:
                for child in (self._server, self._auth):
                    if child and child.poll() is None:
                        child.terminate()
                        try:
                            child.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            child.kill()
                            child.wait(timeout=3)
                if self._server or self._auth:
                    self._record("processes_stopped")
                self._clear_state()
            finally:
                self._guard.close()
                self._server = self._auth = None
                self._port = self._token = None


_active: GarminSidecar | None = None


def current_sidecar() -> GarminSidecar | None:
    return _active


def configure_sidecar(runtime: Path, data: Path, owner: int, *, notify=None) -> GarminSidecar:
    global _active
    if _active is not None:
        _active.stop()
    _active = GarminSidecar(runtime, data, owner, notify)
    return _active

