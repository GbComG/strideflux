"""内部只读工具执行入口。审计暂存内存，D 阶段接入会话持久化。

同步 handler 在固定线程池中执行，必须在线程内创建/关闭自己的 Session。
等待超时后工作线程可能继续运行，直到实际结束才释放并发名额。

任务登记覆盖排队、领取和退出清理。工作线程的可调度状态先于故障终态发布更新。
结果未知的任务不会被自动重放。强制终止进程或中断清理代码不在恢复保证范围内。
"""
from __future__ import annotations

import copy
import json
import math
import re
import threading
from pathlib import Path
import time
import traceback
from collections import deque
from concurrent.futures import CancelledError, Future, InvalidStateError, TimeoutError
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any, Callable
from uuid import uuid4

from jsonschema import Draft202012Validator, FormatChecker

from app.core.context import UserContext
from app.core.errors import ErrorCode, NotFoundError, ValidationAppError
from app.core.logging import get_logger, redact


_FORMATS = FormatChecker()


@_FORMATS.checks("date-time", raises=ValueError)
def _date_time(value: Any) -> bool:
    # jsonschema 的 RFC3339 校验依赖可选包。用标准库补足当前安装环境的该格式。
    if not isinstance(value, str):
        return True
    match = re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt]"
        r"(?P<hour>[0-9]{2}):(?P<minute>[0-9]{2}):(?P<second>[0-9]{2})"
        r"(?:\.[0-9]+)?(?:[Zz]|(?P<offset>[+-][0-9]{2}:[0-9]{2}))", value)
    if match is None:
        return False
    # 当前工具合同不支持闰秒，秒 60 一律拒绝。先检查原始分量，避免标准库规范化。
    if (int(match.group("hour")) > 23 or int(match.group("minute")) > 59
            or int(match.group("second")) > 59):
        return False
    offset = match.group("offset")
    if offset is not None and (int(offset[1:3]) > 23 or int(offset[4:6]) > 59):
        return False
    datetime.fromisoformat(value.upper().replace("Z", "+00:00"))
    return True


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[..., Any]
    permission_scope: str = "user:read"
    timeout_s: float = 30.0
    max_items: int = 500
    audit: bool = True
    enabled: bool = True


@dataclass(slots=True)
class ToolResult:
    ok: bool
    tool: str
    data: Any = None
    error_code: str | None = None
    error_message: str | None = None
    duration_ms: int = 0
    audit: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"


class _PayloadLimit(ValueError):
    pass


class WorkerLostBeforeStart(RuntimeError):
    """工作线程在任务开始执行前异常退出：handler 未运行，可安全重试。"""


class WorkerLostDuringExecution(RuntimeError):
    """工作线程在任务开始后异常退出：已可能产生业务副作用，禁止自动重放。"""


class _ExecutorClosed(RuntimeError):
    """执行器已关闭，拒绝新任务。"""


class _CapacityLease:
    """Future 回调和任务清理共享一次容量结算。"""

    def __init__(self, slots: threading.BoundedSemaphore) -> None:
        self._slots = slots
        self._lock = threading.Lock()
        self._released = False

    def release(self) -> None:
        with self._lock:
            if not self._released:
                self._slots.release()
                self._released = True


class _Task:
    """执行器内部任务记录：绑定 Future、所属 worker 与"是否已开始执行"。"""

    __slots__ = ("future", "fn", "args", "kwargs", "started", "worker", "release_slot")

    def __init__(self, future: Future, fn: Callable, args: tuple, kwargs: dict,
                 release_slot: Callable[[], None]) -> None:
        self.future = future
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.started = False
        self.worker: threading.Thread | None = None
        self.release_slot = release_slot


class _ToolExecutor:
    """只承载 Registry 的同步任务，启动成功后才入队，不依赖线程池私有实现。

    _tasks 是已接受任务的权威登记，队列和 inflight 是调度索引。
    退出线程先撤出可调度集合，再在锁外结算任务。无有效 worker 接管的排队任务
    明确失败，后续显式调用可创建新 worker。
    """

    def __init__(self, max_workers: int) -> None:
        self._max_workers = max_workers
        self._condition = threading.Condition()
        self._pending: deque[_Task] = deque()
        self._inflight: dict[Future, _Task] = {}
        self._tasks: dict[Future, _Task] = {}
        self._threads: set[threading.Thread] = set()
        self._starting: set[threading.Thread] = set()
        self._retiring: set[threading.Thread] = set()
        self._closed = False
        self._closing = False
        self._workers_lost = 0

    def _effective_workers(self) -> set[threading.Thread]:
        return {worker for worker in self._threads - self._retiring
                if worker.is_alive() or (worker in self._starting and worker.ident is None)}

    # -- 提交 ----------------------------------------------------------
    def submit(self, fn: Callable, /, *args: Any, future: Future,
               release_slot: Callable[[], None], **kwargs: Any) -> Future:
        self.reap_orphans()
        with self._condition:
            if self._closed:
                raise _ExecutorClosed("工具执行器已关闭")
            if len(self._pending) >= self._max_workers:
                raise RuntimeError("工具待执行队列已满")
            effective = self._effective_workers()
            can_start = len(self._threads | self._retiring) < 2 * self._max_workers
            if not effective and not can_start:
                raise RuntimeError("退出线程尚未回收，工具执行器暂不可用")
            if len(effective) < self._max_workers and can_start:
                self._start_worker()
            task = _Task(future, fn, args, kwargs, release_slot)
            self._tasks[future] = task
            self._pending.append(task)
            self._condition.notify()
            return future

    def _start_worker(self) -> None:
        """调用者持有 Condition，成功确认后才允许线程接管任务。"""
        decided = threading.Event()
        accepted = False

        def enter() -> None:
            decided.wait()
            if accepted:
                self._work()
            else:
                # start 中断时线程可能稍后才进入 Python，入口仍必须拒绝接管。
                worker = threading.current_thread()
                with self._condition:
                    self._retiring.add(worker)
                self._retire(worker)

        worker = threading.Thread(target=enter, name="runnerdata-tool", daemon=False)
        self._threads.add(worker)
        self._starting.add(worker)
        try:
            worker.start()
            accepted = True
        except BaseException:
            self._threads.discard(worker)
            self._starting.discard(worker)
            # ident=None 表示尚未确认启动，迟到的线程仍受 decided/accepted 门禁约束。
            if worker.ident is not None:
                self._retiring.add(worker)
            raise
        finally:
            decided.set()

    def _abort_submission(self, future: Future, release_slot: Callable[[], None]) -> None:
        """回滚未运行的提交，已运行任务保有原生命周期。"""
        try:
            future.cancel()
        finally:
            if future.done():
                release_slot()
                with self._condition:
                    task = self._tasks.get(future)
                    self._pending = deque(item for item in self._pending if item.future is not future)
                if task is not None:
                    self._forget(task)

    # -- worker 主循环 --------------------------------------------------
    def _work(self) -> None:
        worker = threading.current_thread()
        failed = False
        try:
            with self._condition:
                self._starting.discard(worker)
            while True:
                with self._condition:
                    while not self._pending:
                        if self._closed:
                            return
                        # 空闲退出使未显式 close 的本地实例也能释放线程。
                        if not self._condition.wait(timeout=1.0) and not self._pending:
                            self._retiring.add(worker)
                            self._threads.discard(worker)
                            return
                    # 先标识所有者，离队之前始终可从权威登记或队列定位。
                    task = self._pending[0]
                    task.worker = worker
                    self._inflight[task.future] = task
                    self._pending.popleft()
                self._run(task)
                self._settle(task)
                self._forget(task)
        except BaseException:
            failed = True
            raise
        finally:
            self._retire(worker, failed)

    def _forget(self, task: _Task) -> None:
        if task.future.done():
            with self._condition:
                self._inflight.pop(task.future, None)
                self._tasks.pop(task.future, None)

    def _retire(self, worker: threading.Thread, failed: bool = False) -> int:
        with self._condition:
            owned = [task for task in self._tasks.values() if task.worker is worker]
            if worker not in self._threads | self._retiring and not owned:
                return 0
            first_exit = worker not in self._retiring
            self._retiring.add(worker)
            self._threads.discard(worker)
            self._starting.discard(worker)
            if first_exit and (failed or any(not task.future.done() for task in owned)):
                self._workers_lost += 1
            # 最后一个可接管 worker 退出时，不把排队任务留给未来的提交者。
            if not self._effective_workers():
                owned.extend(task for task in self._tasks.values() if task.worker is None)
            removed = set(owned)
            self._pending = deque(task for task in self._pending if task not in removed)
        settled = 0
        try:
            for task in owned:
                if self._settle(task):
                    settled += 1
                self._forget(task)
        finally:
            with self._condition:
                self._threads.discard(worker)
                self._retiring.discard(worker)
                self._condition.notify_all()
        return settled

    def _run(self, task: _Task) -> None:
        future = task.future
        if not future.set_running_or_notify_cancel():
            return  # 已被取消：done 回调已释放名额
        task.started = True
        try:
            result = task.fn(*task.args, **task.kwargs)
        except Exception as exc:  # noqa: BLE001 - 业务异常写回 Future
            future.set_exception(exc)
        else:
            future.set_result(result)

    # -- 终态收敛 ------------------------------------------------------
    def _settle(self, task: _Task) -> bool:
        """幂等：把未完成的 Future 收敛为明确终态，返回本次是否收敛。

        - 未开始执行 → ``WorkerLostBeforeStart``（可安全重试，不产生副作用）
        - 已开始执行 → ``WorkerLostDuringExecution``（结果未知，禁止自动重放）
        """
        future = task.future
        if future.done():
            task.release_slot()
            return False
        lost: BaseException
        if task.started:
            lost = WorkerLostDuringExecution("任务已开始执行但执行线程异常退出，结果未知")
        else:
            lost = WorkerLostBeforeStart("执行线程在任务开始前异常退出，任务未执行")
        try:
            future.set_exception(lost)
        except InvalidStateError:
            if not future.done():
                raise
            return False
        finally:
            if future.done():
                task.release_slot()
        return True

    def reap_orphans(self) -> int:
        """收敛"已领取但 worker 已死"的任务，返回本次收敛数量。"""
        with self._condition:
            tasks = list(self._tasks.values())
            dead = {worker for worker in self._threads | self._retiring
                    if worker.ident is not None and not worker.is_alive()}
            dead.update(task.worker for task in tasks
                        if task.worker is not None and not task.worker.is_alive())
        return sum(self._retire(worker, failed=True) for worker in dead)

    # -- 健康状态 ------------------------------------------------------
    def health(self) -> dict[str, Any]:
        with self._condition:
            live = sum(1 for worker in self._threads | self._retiring if worker.is_alive())
            tasks = [task for task in self._tasks.values() if not task.future.done()]
            starting = {worker for worker in self._starting
                        if worker.ident is None or worker.is_alive()}
            effective = self._effective_workers()
            orphaned = any(task.worker is not None and not task.worker.is_alive() for task in tasks)
            if self._closed:
                state = "closing" if self._closing or tasks else "closed"
            elif self._workers_lost > 0 or orphaned or (tasks and not effective):
                state = "degraded"
            else:
                state = "ok"
            return {"state": state, "max_workers": self._max_workers, "live_workers": live,
                    "pending": sum(task.worker is None for task in tasks),
                    "inflight": sum(task.worker is not None for task in tasks),
                    "starting_workers": len(starting), "exiting_workers": len(self._retiring),
                    "effective_workers": len(effective),
                    "quiescent": not live and not starting and not self._retiring and not tasks,
                    "thread_limit": 2 * self._max_workers,
                    "workers_lost": self._workers_lost, "closed": self._closed,
                    "closing": state == "closing", "shutdown_in_progress": self._closing}

    # -- 关闭 ----------------------------------------------------------
    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False,
                 join_timeout: float | None = None) -> None:
        with self._condition:
            self._closing = True
            self._closed = True
            cancelled = [task for task in self._tasks.values() if task.worker is None] if cancel_futures else []
            if cancel_futures:
                self._pending.clear()
            workers = list(self._threads | self._retiring)
            self._condition.notify_all()
        # Future 回调可重入调用者代码，在 Condition 锁外通知取消。
        for task in cancelled:
            task.future.cancel()
            if task.future.done():
                task.release_slot()
                self._forget(task)
        # 已领取但 worker 已死的任务同样收敛，关闭时不留悬挂 Future。
        self.reap_orphans()
        if wait:
            deadline = None if join_timeout is None else time.monotonic() + join_timeout
            for worker in workers:
                if worker is threading.current_thread():
                    continue
                timeout = None if deadline is None else max(0.0, deadline - time.monotonic())
                worker.join(timeout)
        with self._condition:
            self._closing = False


class ToolRegistry:
    def __init__(self, *, allowed_tools: frozenset[str] = frozenset({"activities_query"}),
                 max_workers: int = 4, max_input_bytes: int = 16384,
                 max_output_bytes: int = 262144, max_input_items: int = 100,
                 max_string_chars: int = 4096, audit_capacity: int = 1000) -> None:
        limits = (max_workers, max_input_bytes, max_output_bytes, max_input_items,
                  max_string_chars, audit_capacity)
        if any(type(value) is not int or value < 1 for value in limits):
            raise ValueError("工具执行限制必须为正整数")
        self._tools: dict[str, ToolSpec] = {}
        self._validators: dict[str, Draft202012Validator] = {}
        self._allowed_tools = frozenset(allowed_tools)
        self._max_input_bytes = max_input_bytes
        self._max_output_bytes = max_output_bytes
        self._max_input_items = max_input_items
        self._max_string_chars = max_string_chars
        self._audit_log: deque[dict[str, Any]] = deque(maxlen=audit_capacity)
        self._lock = threading.RLock()
        self._slots = threading.BoundedSemaphore(max_workers)
        self._executor = _ToolExecutor(max_workers)
        self._logger = get_logger("runnerdata.tools")
        self._closed = False

    def register(self, spec: ToolSpec, *, replace: bool = False) -> None:
        schema = copy.deepcopy(spec.parameters)
        if schema.get("type") != "object":
            raise ValueError("工具参数 Schema 顶层必须为 object")
        # 内部工具一律关闭顶层额外字段，原 schema 不受修改。
        schema["additionalProperties"] = False
        # 工具 Schema 是本地声明，禁止解析远程或递归引用。
        def check_refs(value: Any) -> None:
            if isinstance(value, dict):
                if "$ref" in value or "$dynamicRef" in value:
                    raise ValueError("工具 Schema 必须内联定义")
                for item in value.values():
                    check_refs(item)
            elif isinstance(value, list):
                for item in value:
                    check_refs(item)
        check_refs(schema)
        Draft202012Validator.check_schema(schema)
        if (not isinstance(spec.name, str) or not spec.name.isascii()
                or not spec.name.replace("_", "").isalnum() or len(spec.name) > 64):
            raise ValueError("工具名必须为 ASCII 字母、数字或下划线，长度不超过 64")
        if (not isinstance(spec.timeout_s, (int, float)) or isinstance(spec.timeout_s, bool)
                or not math.isfinite(spec.timeout_s) or not 0 < spec.timeout_s <= 60
                or type(spec.max_items) is not int or not 0 < spec.max_items <= 500):
            raise ValueError("工具超时须在 (0,60] 秒，返回条数须在 [1,500]")
        stored = ToolSpec(spec.name, spec.description, schema, spec.handler,
                          spec.permission_scope, spec.timeout_s, spec.max_items, spec.audit, spec.enabled)
        with self._lock:
            if not replace and spec.name in self._tools:
                raise ValueError(f"工具已注册: {spec.name}")
            self._tools[spec.name] = stored
            self._validators[spec.name] = Draft202012Validator(schema, format_checker=_FORMATS)

    def unregister(self, name: str) -> bool:
        with self._lock:
            self._validators.pop(name, None)
            return self._tools.pop(name, None) is not None

    def get(self, name: str) -> ToolSpec | None:
        with self._lock:
            spec = self._tools.get(name)
            return copy.deepcopy(spec) if spec else None

    def list_tools(self, *, include_disabled: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(name=s.name, description=s.description, parameters=copy.deepcopy(s.parameters),
                         permission_scope=s.permission_scope, timeout_s=s.timeout_s, max_items=s.max_items)
                    for s in self._tools.values()
                    if s.name in self._allowed_tools and s.permission_scope in EXPOSED_SCOPES
                    and (include_disabled or s.enabled)]

    def openai_tool_schemas(self) -> list[dict[str, Any]]:
        return [{"type": "function", "function": {"name": s["name"], "description": s["description"],
                                                    "parameters": s["parameters"]}}
                for s in self.list_tools()]

    @staticmethod
    def _json_bytes(value: Any, *, max_items: int, max_chars: int,
                    max_bytes: int, depth: int = 0) -> bytes:
        # 在序列化前限制深度、节点数、列表与字符串，拒绝 Session 等非 JSON 对象。
        remaining = [10000]
        def check(item: Any, level: int) -> None:
            remaining[0] -= 1
            if level > 16 or remaining[0] < 0:
                raise _PayloadLimit()
            if type(item) is dict:
                if len(item) > 100:
                    raise _PayloadLimit()
                for key, child in item.items():
                    if type(key) is not str:
                        raise ValueError("非 JSON key")
                    check(key, level + 1)
                    check(child, level + 1)
            elif type(item) is list:
                if len(item) > max_items:
                    raise _PayloadLimit()
                for child in item:
                    check(child, level + 1)
            elif type(item) is str:
                if len(item) > max_chars:
                    raise _PayloadLimit()
            elif item is not None and type(item) not in (int, float, bool):
                raise ValueError("非 JSON value")
        check(value, depth)
        # iterencode 避免先构造无界的完整 JSON 字符串。
        result = bytearray()
        encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        for chunk in encoder.iterencode(value):
            result.extend(chunk.encode("utf-8"))
            if len(result) > max_bytes:
                raise _PayloadLimit()
        return bytes(result)

    def execute(self, name: str, user_ctx: UserContext, /, *args: Any, **kwargs: Any) -> ToolResult:
        """兼容现有关键字参数，也允许第三个位置参数传 JSON object。禁止两种形式混用。"""
        return self._execute(name, user_ctx, args, kwargs, before_handler=None)

    def fingerprint_call(self, name: str, arguments: dict[str, Any]) -> str | None:
        """Identify a valid logical call without storing the argument values."""
        with self._lock:
            spec = self._tools.get(name)
            validator = self._validators.get(name)
        if spec is None or validator is None or not spec.enabled or name not in self._allowed_tools:
            return None
        if spec.permission_scope != "user:read" or {"user_id", "user_ctx", "max_items"}.intersection(arguments):
            return None
        try:
            raw = self._json_bytes(arguments, max_items=self._max_input_items,
                                   max_chars=self._max_string_chars, max_bytes=self._max_input_bytes)
            params = json.loads(raw)
            if not validator.is_valid(params):
                return None
            for field, schema in spec.parameters.get("properties", {}).items():
                if "default" in schema:
                    params.setdefault(field, schema["default"])
                value = params.get(field)
                if schema.get("type") == "integer" and type(value) is float and value.is_integer():
                    params[field] = int(value)
                if schema.get("format") == "date-time" and isinstance(value, str):
                    # Canonicalize timezone offsets within the validated RFC3339 subset.
                    params[field] = datetime.fromisoformat(value.upper()).astimezone(UTC).isoformat()
            canonical = json.dumps([name, params], sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
            return None
        return sha256(canonical.encode("ascii")).hexdigest()

    def execute_observed(
        self, name: str, user_ctx: UserContext, params: dict[str, Any],
        *, before_handler: Callable[[], bool],
    ) -> ToolResult:
        """Use a server-owned gate immediately before a worker invokes the handler."""
        return self._execute(name, user_ctx, (params,), {}, before_handler=before_handler)

    def _execute(
        self, name: str, user_ctx: UserContext, args: tuple, kwargs: dict,
        *, before_handler: Callable[[], bool] | None,
    ) -> ToolResult:
        started = time.perf_counter()
        call_id = uuid4().hex
        with self._lock:
            spec = self._tools.get(name) if isinstance(name, str) else None
            validator = self._validators.get(name) if spec else None
        tool = spec.name if spec else "unknown"
        def finish(code: str | None = None, message: str | None = None,
                   status: str = "error", data: Any = None) -> ToolResult:
            result = ToolResult(code is None, tool, data=data, error_code=code,
                                error_message=message, status=status)
            result.duration_ms = int((time.perf_counter() - started) * 1000)
            # 仅记结构化控制元数据，避免自由文本参数/结果中的运动数据与凭据泄漏。
            safe_user_id = user_ctx.user_id if isinstance(user_ctx, UserContext) and type(user_ctx.user_id) is int else None
            entry = redact(dict(call_id=call_id, user_id=safe_user_id,
                                tool=tool, status=status, error_code=code, duration_ms=result.duration_ms,
                                args_recorded=False, persisted=False))
            result.audit = entry
            with self._lock:
                self._audit_log.append(copy.deepcopy(entry))
            self._logger.info("tool_call", extra={"extra_fields": entry})
            return result
        if (not isinstance(user_ctx, UserContext) or user_ctx.is_authenticated is not True
                or type(user_ctx.user_id) is not int or user_ctx.user_id < 1):
            return finish(ErrorCode.UNAUTHORIZED, "需要服务端用户上下文", "denied")
        if spec is None:
            return finish(ErrorCode.NOT_FOUND, "工具未注册", "denied")
        if not spec.enabled:
            return finish(ErrorCode.FORBIDDEN, "工具已禁用", "denied")
        if spec.name not in self._allowed_tools or spec.permission_scope not in EXPOSED_SCOPES:
            return finish(ErrorCode.FORBIDDEN, "工具不在授权清单内", "denied")
        if len(args) > 1 or (args and kwargs):
            return finish(ErrorCode.VALIDATION_ERROR, "参数必须为单个 JSON object", "rejected")
        params = args[0] if args else kwargs
        if type(params) is not dict or {"user_id", "user_ctx", "max_items"}.intersection(params):
            return finish(ErrorCode.VALIDATION_ERROR, "参数格式或保留字段不合法", "rejected")
        try:
            raw = self._json_bytes(params, max_items=self._max_input_items,
                                   max_chars=self._max_string_chars, max_bytes=self._max_input_bytes)
            params = json.loads(raw)
            if not validator.is_valid(params):
                return finish(ErrorCode.VALIDATION_ERROR, "工具参数不符合 Schema", "rejected")
        except _PayloadLimit:
            return finish("INPUT_LIMIT_EXCEEDED", "工具输入超出限制", "rejected")
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return finish(ErrorCode.VALIDATION_ERROR, "参数必须为有效 JSON object", "rejected")
        with self._lock:
            if self._closed:
                return finish("TOOL_CLOSED", "工具执行器已关闭", "rejected")
            # register/unregister 与最终准入共享锁。配置变更后旧校验结果失效。
            current = self._tools.get(name)
            if current is None:
                return finish(ErrorCode.NOT_FOUND, "工具已注销", "denied")
            if (not current.enabled or current.name not in self._allowed_tools
                    or current.permission_scope not in EXPOSED_SCOPES):
                return finish(ErrorCode.FORBIDDEN, "工具当前未获授权", "denied")
            if current is not spec:
                return finish("TOOL_CONFIGURATION_CHANGED", "工具配置已变更，请重新调用", "rejected")
            if not self._slots.acquire(blocking=False):
                # 名额可能被"worker 已死但 Future 未完成"的孤儿任务占着：先收敛再重试一次。
                if not (self._executor.reap_orphans() and self._slots.acquire(blocking=False)):
                    return finish(ErrorCode.RATE_LIMITED, "工具并发名额已满", "rejected")
            # 提交前绑定生命周期，即使调用线程在提交返回边界中断也不会丢失 Future。
            future = Future()
            lease = _CapacityLease(self._slots)
            future.add_done_callback(lambda _: lease.release())
            try:
                invoke = self._invoke
                if before_handler is not None:
                    def invoke(spec, user_ctx, params, call_id):
                        # Invoked by the worker, outside the registry lock.
                        if not before_handler():
                            return "TOOL_EXECUTION_NOT_ADMITTED", "工具执行记录已失效或暂不可写", None
                        return self._invoke(spec, user_ctx, params, call_id)

                self._executor.submit(invoke, spec, user_ctx, params, call_id,
                                      future=future, release_slot=lease.release)
            except Exception as exc:
                self._executor._abort_submission(future, lease.release)
                self._logger.warning("tool_submit_error", extra={"extra_fields": {
                    "call_id": call_id, "exception_type": type(exc).__name__}})
                return finish("TOOL_CLOSED", "工具执行器暂不可用", "rejected")
            except BaseException:
                # 提交边界只做清理与审计，调用线程的控制流异常原样传播。
                self._executor._abort_submission(future, lease.release)
                finish("TOOL_WAIT_INTERRUPTED", "调用线程中断提交，已运行的只读任务可能继续", "interrupted")
                raise
        try:
            code, message, data = future.result(timeout=spec.timeout_s)
        except WorkerLostBeforeStart:
            return finish("TOOL_EXECUTOR_LOST", "执行线程在任务开始前异常退出，任务未执行", "error")
        except WorkerLostDuringExecution:
            return finish("TOOL_OUTCOME_UNKNOWN",
                          "任务已开始执行但执行线程异常退出，结果未知；系统不会自动重试", "unknown")
        except CancelledError:
            return finish("TOOL_CANCELLED", "工具在开始执行前已取消", "cancelled")
        except TimeoutError:
            # 也清理尚未来得及进入 worker 主循环便死亡的线程及其排队任务。
            self._executor.reap_orphans()
            return finish("TOOL_TIMEOUT", "等待工具结果超时，底层只读任务可能继续运行", "timeout")
        except KeyboardInterrupt:
            # 调用线程中断只结束等待。Future 仍持有名额，直到任务实际结束。
            finish("TOOL_WAIT_INTERRUPTED", "调用线程中断等待，底层只读任务可能继续运行", "interrupted")
            raise
        return finish(code, message, "error" if code else "ok", data)

    def _invoke(self, spec: ToolSpec, user_ctx: UserContext, params: dict, call_id: str) -> tuple:
        try:
            data = spec.handler(user_ctx=user_ctx, max_items=spec.max_items, **params)
            raw = self._json_bytes(data, max_items=spec.max_items, max_chars=self._max_output_bytes,
                                   max_bytes=self._max_output_bytes)
            return None, None, json.loads(raw)
        except _PayloadLimit:
            return "OUTPUT_LIMIT_EXCEEDED", "工具结果超出限制，需缩小查询范围", None
        except ValidationAppError as exc:
            return ErrorCode.VALIDATION_ERROR, exc.message, None
        except NotFoundError:
            return ErrorCode.NOT_FOUND, "数据不存在或不属于当前用户", None
        except BaseException as exc:
            # 仅工作线程边界隔离 handler 控制流异常，调用线程的中断仍向上传播。
            frames = traceback.extract_tb(exc.__traceback__)
            location = frames[-1] if frames else None
            self._logger.warning("tool_handler_error", extra={"extra_fields": {
                "call_id": call_id, "exception_type": type(exc).__name__,
                "module": location.filename.rsplit("/", 1)[-1].rsplit(chr(92), 1)[-1] if location else None,
                "line": location.lineno if location else None}})
            return ErrorCode.INTERNAL_ERROR, "工具执行失败，请凭调用编号排查", None

    def executor_health(self) -> dict[str, Any]:
        """执行器健康快照（只读）：ok / degraded / closing / closed。"""
        return self._executor.health()

    def audit_entries(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(list(self._audit_log))

    def close(self) -> None:
        """停止准入。正在运行的同步任务继续占用线程，直到实际返回。"""
        with self._lock:
            self._closed = True
            self._executor.shutdown(wait=False, cancel_futures=True)


#: Agent 可用的工具白名单：训练数据只读 + 训练资产（含草稿写入）。
#: 草稿写入只能生成 ``confirmed_by_user=False`` 的版本，正式生效仍需用户确认。
AGENT_READ_TOOLS = frozenset({
    "activities_query", "activity_detail", "activity_stream", "stats_compute", "personal_best",
    "training_load", "performance", "plan_progress", "vendor_health", "training_context",
    "training_asset_index", "plan_read", "log_read", "log_append", "plan_check", "plan_save_draft",
    "weekly_review_generate", "monthly_review_generate", "session_check",
    "compare_training_periods", "remember_profile_fact", "distance_performance",
    "training_rule_review",
    # RunnerData 扩展：DSH 原生有 read/write/edit/glob/grep，但没有删除/复制/移动/建目录。
    "file_copy", "file_move", "file_delete", "directory_create",
})

#: 暴露给模型的作用域：只读 + 仅草稿写入（正式生效必须用户确认）。
EXPOSED_SCOPES = frozenset({"user:read", "user:write:draft"})

_registry: ToolRegistry | None = None
_registry_lock = threading.Lock()


def get_tool_registry() -> ToolRegistry:
    global _registry
    with _registry_lock:
        if _registry is None:
            from app.core.data_root import resolve_data_root
            from app.tools.builtin import register_builtin_tools
            from app.tools.training_asset_tools import asset_root, register_training_asset_tools

            _registry = ToolRegistry(allowed_tools=AGENT_READ_TOOLS)
            register_builtin_tools(_registry)
            register_training_asset_tools(_registry, root=asset_root(resolve_data_root()))
            from app.tools.file_tools import register_file_tools

            register_file_tools(_registry)
            from app.tools.session_tools import register_session_tools

            register_session_tools(_registry)
        return _registry


__all__ = ["ToolSpec", "ToolResult", "ToolRegistry", "WorkerLostBeforeStart",
           "WorkerLostDuringExecution", "get_tool_registry"]
