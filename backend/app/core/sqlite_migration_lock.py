"""SQLite 迁移跨进程互斥锁（Windows 标准库实现）。

设计约束：
- 只用于迁移/状态检查/探针/迁移后验证，不是应用单实例锁；
- 锁文件位于目标数据库父目录，进程退出由 OS 释放文件句柄；
- 只有明确的锁竞争错误才轮询重试，权限/文件系统/描述符错误立即失败；
- 不引入第三方依赖。
"""

from __future__ import annotations

import errno
import os
import time
from pathlib import Path


class MigrationLockError(RuntimeError):
    """迁移锁错误；code 供测试和启动失败报告使用。"""

    def __init__(self, code: str, message: str, lock_path: Path | None = None) -> None:
        self.code = code
        self.lock_path = lock_path
        detail = f"{message} (lock={lock_path})" if lock_path else message
        super().__init__(detail)


# Windows LockFile 常见竞争错误；不同 Python/Windows 版本可能表现为不同 winerror。
_WIN_CONTENTION_WINERRORS = {32, 33, 36, 167}
_POLL_INTERVAL_S = 0.1


def _is_lock_contention(exc: BaseException) -> bool:
    """仅把明确的“被另一进程占用”错误当作可重试竞争。"""
    if not isinstance(exc, OSError):
        return False
    winerror = getattr(exc, "winerror", None)
    if winerror in _WIN_CONTENTION_WINERRORS:
        return True
    if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
        # os.open 已成功取得读写句柄，因此这里的 EACCES 在 msvcrt.locking
        # 路径上按“区域被占用”处理；真正的目录/文件权限错误会在 open 阶段失败。
        return True
    return False


class MigrationLock:
    """跨进程文件区域锁。

    用法：
        with MigrationLock(db_path.parent) as lock:
            ...
    """

    def __init__(self, db_parent: str | Path, timeout_s: float = 60.0, poll_s: float = _POLL_INTERVAL_S) -> None:
        self.parent = Path(db_parent)
        self.lock_path = self.parent / ".runnerdata.migration.lock"
        self.timeout_s = float(timeout_s)
        self.poll_s = float(poll_s)
        self._fd: int | None = None
        self._locked = False

    @property
    def locked(self) -> bool:
        return self._locked

    def acquire(self) -> "MigrationLock":
        if self._fd is not None:
            raise MigrationLockError("MIGRATION_LOCK_ALREADY_OPEN", "迁移锁已在本对象中打开", self.lock_path)
        try:
            self._fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError as exc:
            raise MigrationLockError("MIGRATION_LOCK_OPEN_FAILED", f"无法打开迁移锁文件: {exc}", self.lock_path) from exc

        try:
            # msvcrt.locking 需要文件内至少存在被锁定的字节区域。
            if os.fstat(self._fd).st_size == 0:
                os.write(self._fd, b"\0")
        except OSError as exc:
            self._close_fd()
            raise MigrationLockError("MIGRATION_LOCK_PREPARE_FAILED", f"无法准备迁移锁文件: {exc}", self.lock_path) from exc

        deadline = time.monotonic() + max(0.0, self.timeout_s)
        while True:
            try:
                self._try_lock()
                self._locked = True
                return self
            except MigrationLockError:
                self._close_fd()
                raise
            except OSError as exc:
                if not _is_lock_contention(exc):
                    self._close_fd()
                    raise MigrationLockError(
                        "MIGRATION_LOCK_IO_ERROR",
                        f"迁移锁遇到非竞争 I/O 错误: {exc}",
                        self.lock_path,
                    ) from exc
                if time.monotonic() >= deadline:
                    self._close_fd()
                    raise MigrationLockError(
                        "MIGRATION_LOCK_TIMEOUT",
                        "等待其他进程释放迁移锁超时",
                        self.lock_path,
                    ) from exc
                time.sleep(self.poll_s)

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            if self._locked:
                self._unlock()
                self._locked = False
        finally:
            self._close_fd()

    def _close_fd(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            finally:
                self._fd = None
                self._locked = False

    def _try_lock(self) -> None:
        assert self._fd is not None
        if os.name == "nt":
            try:
                import msvcrt
            except ImportError as exc:  # pragma: no cover - Windows 标准库缺失属环境异常
                raise MigrationLockError("MIGRATION_LOCK_UNAVAILABLE", "当前 Windows Python 缺少 msvcrt", self.lock_path) from exc
            os.lseek(self._fd, 0, os.SEEK_SET)
            msvcrt.locking(self._fd, msvcrt.LK_NBLCK, 1)
            return
        try:
            import fcntl
        except ImportError as exc:  # pragma: no cover - 目标平台无标准锁实现
            raise MigrationLockError("MIGRATION_LOCK_UNAVAILABLE", "当前平台缺少文件锁实现", self.lock_path) from exc
        fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(self) -> None:
        assert self._fd is not None
        if os.name == "nt":
            import msvcrt
            os.lseek(self._fd, 0, os.SEEK_SET)
            msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
            return
        import fcntl
        fcntl.flock(self._fd, fcntl.LOCK_UN)

    def __enter__(self) -> "MigrationLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:  # noqa: ANN001
        self.release()
