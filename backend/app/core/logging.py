"""结构化日志：JSON 单行输出 + 敏感字段脱敏。"""

from __future__ import annotations

from contextlib import contextmanager
import io
import json
import logging
import os
import re
import sys
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from threading import local
from time import monotonic, sleep
from traceback import extract_tb
from typing import Any

_SENSITIVE_KEYS = re.compile(
    r"(password|passwd|pwd|token|secret|api[_-]?key|authorization|cookie|credentials)",
    re.IGNORECASE,
)
_REDACTED = "***REDACTED***"
_DESKTOP_HANDLER = "runnerdata.desktop.file"
_EVENT_CODE = re.compile(r"[a-z][a-z0-9_]{0,80}", re.IGNORECASE)


def redact(payload: Any) -> Any:
    """递归脱敏：只用于日志与审计载荷。"""
    if isinstance(payload, dict):
        return {
            k: (_REDACTED if _SENSITIVE_KEYS.search(str(k)) else redact(v))
            for k, v in payload.items()
        }
    if isinstance(payload, list):
        return [redact(v) for v in payload]
    if isinstance(payload, tuple):
        return [redact(v) for v in payload]
    return payload


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(timespec="seconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key in ("request_id", "method", "path", "status", "duration_ms", "user_id"):
            value = getattr(record, key, None)
            if value is not None:
                entry[key] = value
        extra = getattr(record, "extra_fields", None)
        if extra:
            entry.update(redact(extra))
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False)


class DesktopFileFormatter(logging.Formatter):
    """Keep persistent diagnostics to structured codes, without URLs, arguments or exception text."""

    def format(self, record: logging.LogRecord) -> str:
        event = record.msg if isinstance(record.msg, str) and _EVENT_CODE.fullmatch(record.msg) else "diagnostic_event"
        entry = {
            "ts": datetime.now(UTC).isoformat(timespec="seconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": event,
        }
        status = getattr(record, "status", None)
        if type(status) is int:
            entry["status"] = status
        code = getattr(record, "code", None)
        if isinstance(code, str) and _EVENT_CODE.fullmatch(code):
            entry["code"] = code
        elapsed = getattr(record, "elapsed_ms", None)
        if type(elapsed) is int:
            entry["elapsed_ms"] = elapsed
        if record.exc_info and record.exc_info[1] is not None:
            stack = []
            exc = record.exc_info[1]
            seen = set()
            while exc is not None and id(exc) not in seen:
                seen.add(id(exc))
                stack.append({
                    "type": type(exc).__name__,
                    "frames": [[Path(frame.filename).name, frame.lineno, frame.name]
                               for frame in extract_tb(exc.__traceback__)],
                })
                exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
            entry["exception_chain"] = stack
        return json.dumps(entry, ensure_ascii=False)


@contextmanager
def _desktop_log_lock(path: str):
    if os.name != "nt":
        yield
        return
    import msvcrt

    with open(path + ".lock", "a+b") as lock:
        deadline = monotonic() + 1
        while True:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if monotonic() >= deadline:
                    raise
                sleep(0.01)
        try:
            yield
        finally:
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


class DesktopRotatingHandler(RotatingFileHandler):
    def emit(self, record):
        try:
            with _desktop_log_lock(self.baseFilename):
                try:
                    super().emit(record)
                finally:
                    if self.stream is not None:
                        self.stream.close()
                        self.stream = None
        except OSError:
            # No fallback stream here. It may point back to this handler.
            pass


class _WindowedStream(io.TextIOBase):
    def __init__(self, event, level):
        self.event = event
        self.level = level
        self.reentry = local()

    def write(self, text):
        if text.strip() and not getattr(self.reentry, "writing", False):
            self.reentry.writing = True
            try:
                logging.getLogger("runnerdata.runtime").log(self.level, self.event)
            finally:
                self.reentry.writing = False
        return len(text)


def install_windowed_streams() -> None:
    """Record raw output activity without persisting potentially sensitive content."""
    if sys.stdout is None:
        sys.stdout = _WindowedStream("runtime_stdout", logging.INFO)
    if sys.stderr is None:
        sys.stderr = _WindowedStream("runtime_stderr", logging.WARNING)


def configure_desktop_file_logging(data_root: Path) -> None:
    path = data_root / "logs" / "runnerdata.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8"):
        pass
    handler = DesktopRotatingHandler(path, maxBytes=5 * 1024 * 1024, backupCount=2,
                                     encoding="utf-8", delay=True)
    handler.set_name(_DESKTOP_HANDLER)
    handler.setFormatter(DesktopFileFormatter())
    handler.addFilter(lambda record: record.name.split(".", 1)[0] in {"runnerdata", "uvicorn", "alembic"})
    root = logging.getLogger()
    for previous in tuple(root.handlers):
        if previous.name == _DESKTOP_HANDLER:
            root.removeHandler(previous)
            previous.close()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    install_windowed_streams()


def configure_logging() -> None:
    from app.core.config import get_settings

    settings = get_settings()
    root = logging.getLogger()
    desktop = [item for item in root.handlers if item.name == _DESKTOP_HANDLER]
    if desktop:
        root.handlers = desktop
    else:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        root.handlers = [handler]
    root.setLevel(logging.INFO if desktop else settings.LOG_LEVEL.upper())
    for noisy in ("uvicorn.access", "sqlalchemy.engine.Engine"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
