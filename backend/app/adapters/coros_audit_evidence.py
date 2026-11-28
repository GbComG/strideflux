"""Private, append-only files for owner-interactive MCP audits."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from app.adapters.base import AdapterError


_WINDOWS_ACL_CHECK = r"""
$ErrorActionPreference = 'Stop'
$drive = [System.IO.DriveInfo]::new([System.IO.Path]::GetPathRoot($env:RUNNERDATA_COROS_PRIVATE_ROOT))
if ($drive.DriveType -ne 'Fixed' -or $drive.DriveFormat -ne 'NTFS') { exit 1 }
$directory = [System.IO.DirectoryInfo]::new($env:RUNNERDATA_COROS_PRIVATE_ROOT)
$acl = $directory.GetAccessControl([Security.AccessControl.AccessControlSections]'Access,Owner')
$type = [System.Security.Principal.SecurityIdentifier]
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
if (!$acl.AreAccessRulesProtected -or $acl.GetOwner($type).Value -ne $user) { exit 1 }
$own = $false
foreach ($entry in $acl.GetAccessRules($true, $true, $type)) {
    $sid = $entry.IdentityReference.Value
    if (($sid -ne $user -and $sid -ne 'S-1-5-18') -or
        $entry.AccessControlType -ne 'Allow' -or $entry.IsInherited) { exit 1 }
    if ($sid -eq $user -and $entry.FileSystemRights -eq 'FullControl' -and
        [int]$entry.InheritanceFlags -eq 3 -and $entry.PropagationFlags -eq 'None') { $own = $true }
}
if (!$own) { exit 1 }
"""


def _private_permissions(root: Path, metadata: os.stat_result) -> bool:
    if os.name == "posix":
        return metadata.st_uid == os.geteuid() and stat.S_IMODE(metadata.st_mode) == 0o700
    if os.name == "nt":
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_ACL_CHECK],
            env={**os.environ, "PSModulePath": str(powershell.parent / "Modules"),
                 "RUNNERDATA_COROS_PRIVATE_ROOT": str(root)},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False,
        )
        return result.returncode == 0
    return False


def _physical_directory(path: Path) -> os.stat_result:
    if not path.is_absolute() or ".." in path.parts:
        raise OSError("Evidence location must be absolute")
    for part in (*reversed(path.parents), path):
        item = part.lstat()
        if (not stat.S_ISDIR(item.st_mode) or part.is_symlink()
                or getattr(item, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise OSError("Evidence location traverses an unsafe directory")
        try:
            (part / ".git").lstat()
        except FileNotFoundError:
            pass
        else:
            raise OSError("Evidence location is in a Git workspace")
    return path.stat()


class PrivateEvidence:
    """Use a pre-provisioned local directory, never a caller-provided raw sink."""

    def __init__(self, directory: Path):
        self.root = directory
        self.identity: str | None = None

    def preflight(self) -> str:
        try:
            metadata = _physical_directory(self.root)
            if not metadata.st_ino or not _private_permissions(self.root, metadata):
                raise OSError("Evidence permissions or identity could not be verified")
            self.identity = f"{metadata.st_dev}:{metadata.st_ino}"
            return self.identity
        except (OSError, KeyError, subprocess.SubprocessError):
            raise AdapterError("Private evidence storage is unavailable", code="AUDIT_STORAGE_UNAVAILABLE") from None

    def _ensure_directory(self) -> None:
        current = _physical_directory(self.root)
        if self.identity != f"{current.st_dev}:{current.st_ino}":
            raise OSError("Evidence directory changed")

    def _flush_directory(self) -> None:
        if os.name == "posix":
            fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def already_consumed(self, approval_id: str) -> bool:
        self._ensure_directory()
        try:
            (self.root / f"used-{approval_id}.json").lstat()
        except FileNotFoundError:
            return False
        return True

    def consume(self, approval_id: str, attempt: dict) -> None:
        self._ensure_directory()
        marker = self.root / f"used-{approval_id}.json"
        try:
            fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        except FileExistsError:
            raise AdapterError("Approval was already consumed", code="AUDIT_APPROVAL_USED") from None
        # An incomplete marker still consumes the approval. Never roll it back.
        with os.fdopen(fd, "wb") as stream:
            self._write(stream, self._json(attempt))
        self._flush_directory()

    def record(self, name: str, fields: dict) -> None:
        self.save(name, self._json(fields))

    @staticmethod
    def _json(fields: dict) -> bytes:
        return json.dumps(fields, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")

    @staticmethod
    def _write(stream, data: bytes) -> None:
        if stream.write(data) != len(data):
            raise OSError("Short write")
        stream.flush()
        os.fsync(stream.fileno())

    def save(self, name: str, data: bytes) -> None:
        self._ensure_directory()
        if (not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", name) or name.endswith(".")
                or re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", name.split(".", 1)[0], re.I)):
            raise OSError("Unsafe evidence filename")
        target = self.root / name
        fd, temporary = tempfile.mkstemp(prefix=".partial-", dir=self.root)
        staged = Path(temporary)
        try:
            with os.fdopen(fd, "wb") as stream:
                self._write(stream, data)
            if staged.read_bytes() != data:
                raise OSError("Staged evidence differs from response")
            # A new hard link publishes the verified entity atomically without replacing a file.
            os.link(staged, target)
            if target.read_bytes() != data:
                raise OSError("Published evidence differs from response")
            self._flush_directory()
        finally:
            staged.unlink()

def acceptance_evidence_root() -> Path:
    """Resolve the fixed per-user Windows evidence directory via the shell."""
    if os.name != "nt":
        raise OSError("V1 acceptance evidence requires local Windows storage")
    import ctypes

    directory = ctypes.create_unicode_buffer(260)
    # CSIDL_LOCAL_APPDATA, current-user location. No environment-supplied override.
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x001C, None, 0, directory):
        raise OSError("Windows LocalAppData is unavailable")
    return Path(directory.value) / "RunnerData" / "v1-acceptance-evidence"


class AcceptanceEvidence(PrivateEvidence):
    """Keep the approved directory and its ancestors in place during an audit."""

    def preflight(self) -> str:
        try:
            if self.root != acceptance_evidence_root():
                raise OSError("Evidence location is outside the V1 acceptance directory")
        except OSError:
            raise AdapterError("V1 acceptance evidence is unavailable",
                               code="AUDIT_STORAGE_UNAVAILABLE") from None
        return super().preflight()

    @contextmanager
    def pinned(self):
        import ctypes
        from ctypes import wintypes

        identity = self.preflight()
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        open_directory = kernel.CreateFileW
        open_directory.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        open_directory.restype = wintypes.HANDLE
        close_handle = kernel.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL
        with ExitStack() as handles:
            # Share read and write, never delete. Open the reparse object itself
            # and check the complete physical path again under the held handles.
            # FILE_LIST_DIRECTORY participates in share enforcement. Merely
            # requesting FILE_READ_ATTRIBUTES does not block a rename on NTFS.
            list_directory = 0x0001
            share_read_write = 0x0003
            open_existing = 3
            open_directory_itself = 0x02200000  # BACKUP_SEMANTICS | OPEN_REPARSE_POINT
            for directory in (*reversed(self.root.parents), self.root):
                handle = open_directory(str(directory), list_directory, share_read_write,
                                        None, open_existing, open_directory_itself, None)
                if handle == ctypes.c_void_p(-1).value:
                    raise OSError(ctypes.get_last_error(), "Could not pin evidence path")
                handles.callback(close_handle, handle)
            self._ensure_directory()
            if self.preflight() != identity:
                raise OSError("Evidence directory changed while pinning")
            yield

    def _ensure_directory(self) -> None:
        super()._ensure_directory()
        try:
            if not _private_permissions(self.root, self.root.stat()):
                raise OSError("Evidence permissions changed")
        except (KeyError, subprocess.SubprocessError) as exc:
            raise OSError("Evidence permissions could not be verified") from exc

    def verify_approved_directory(self) -> None:
        self._ensure_directory()
