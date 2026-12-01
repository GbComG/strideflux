"""DSH 运行时托管（StrideFlux 侧的唯一入口）。

职责：
- 生成/维护 ``<data-root>/dsh`` 这个隔离 home 与 profile patch；
- 以子进程方式启动官方 ``dsh --profile sdk``，走 newline-delimited JSON-RPC；
- 把服务端 → 客户端请求（``approval/request``、``user-question/ask``）转给 StrideFlux 的判定函数；
- 把 ``session.event`` / ``session.status`` 通知转给上层的执行状态泵；
- 退出时按 POC-3 的结论**回收整棵进程树**（DSH 自身 terminate 会留下 MCP 子进程）。

约定（重要）：
- 一个 StrideFlux 数据根只允许一个运行时实例（8765 单实例桌面服务的自然延伸）；
- 运行时不可用时，Agent 必须**降级而不是假装成功**：``start()`` 抛出明确错误码；
- 不发模型请求的地方（未配置模型/预算不足）不得调用 ``prompt()``。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.core.logging import get_logger

logger = get_logger("runnerdata.dsh")

#: 官方 runtime 的 serverInfo.name，用于确认握手对象正确（防止连到别的实现）。
EXPECTED_SERVER = "deepseek-harness-sdk-runtime"
DEFAULT_PROFILE = "sdk"


class DshRuntimeError(RuntimeError):
    """运行时不可用/协议不符。"""

    def __init__(self, message: str, *, code: str = "DSH_RUNTIME_UNAVAILABLE") -> None:
        super().__init__(message)
        self.code = code


@dataclass(slots=True)
class DshEvent:
    method: str
    params: dict[str, Any]
    at: float = field(default_factory=time.time)


def _dependency_root() -> Path | None:
    """运行时把 Node 依赖根写死在构建机路径上；这里给出可配置的镜像位置。

    探测二进制里没有可用的字面量（路径在压缩快照里），所以采用显式约定：
    环境变量 ``STRIDEFLUX_DSH_DEPS_ROOT`` 优先，默认 ``E:\snapshot\node``（与官方
    运行时的写死值一致）。等上游修掉硬编码后可整体移除。
    """
    override = (os.environ.get("STRIDEFLUX_DSH_DEPS_ROOT") or "").strip()
    if override:
        return Path(override)
    for drive in ("E:", "D:", "C:"):
        candidate = Path(drive + chr(92) + "snapshot" + chr(92) + "node")
        if candidate.drive and Path(candidate.drive + chr(92)).exists():
            return candidate
    return None


def provision_dependency_root(dsh_bin: str, node_modules: Path) -> str | None:
    """在运行时写死的依赖根上建立联结点（幂等）；失败返回 None。"""
    root = _dependency_root()
    if root is None or not node_modules.is_dir():
        return None
    target = root / "node_modules"
    if target.exists():
        return None
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    separator = str(node_modules)
    creation = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(target), separator],
        capture_output=True, text=True, errors="replace", check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if creation.returncode != 0 or not target.exists():
        return None
    _record_provisioned(target)
    return str(target)


def _record_provisioned(target: Path) -> None:
    """登记本次创建的联结点，便于卸载/排障时定位（不触碰用户数据）。"""
    try:
        base = Path(os.environ.get("RUNNERDATA_HOME") or
                    (Path(os.environ.get("LOCALAPPDATA", ".")) / "RunnerData"))
        registry = base / "dsh" / "provisioned.json"
        registry.parent.mkdir(parents=True, exist_ok=True)
        existing = []
        if registry.exists():
            try:
                existing = json.loads(registry.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                existing = []
        if str(target) not in existing:
            existing.append(str(target))
        registry.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


class DshRuntime:
    """官方 DSH SDK 运行时的受管句柄（线程安全的最小实现）。"""

    def __init__(
        self,
        *,
        home: Path,
        workspace: Path,
        patches: list[Path] | None = None,
        dsh_bin: str | None = None,
        profile: str = DEFAULT_PROFILE,
        provider: str = "deepseek-official",
        model: str = "deepseek-flash",
        on_event: Callable[[DshEvent], None] | None = None,
        on_approval: Callable[[dict[str, Any]], str | None] | None = None,
        on_user_question: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
        extra_env: dict[str, str] | None = None,
        request_timeout: float = 60.0,
    ) -> None:
        self.home = Path(home)
        self.workspace = Path(workspace)
        self.patches = [Path(item) for item in (patches or [])]
        self.dsh_bin = dsh_bin or os.environ.get("STRIDEFLUX_DSH_BIN") or "dsh"
        self.profile = profile
        self.provider = provider
        self.model = model
        self.on_event = on_event
        self.on_approval = on_approval
        self.on_user_question = on_user_question
        self.extra_env = dict(extra_env or {})
        self.request_timeout = request_timeout

        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._pending: dict[int, dict[str, Any]] = {}
        self._closed = threading.Event()
        self._reader: threading.Thread | None = None
        self._stderr: list[str] = []
        self._next_id = 0
        self.initialized = False

    def _child_env(self) -> dict[str, str]:
        """子进程环境：清掉宿主继承来的 DSH_* 会话上下文，只保留我们显式设置的值。

        不清理会让运行时误以为自己是"某个已有会话的续跑"，把无关的上下文（甚至别的
        部署的开发指令）注入系统提示——嵌入式场景必须隔离。
        """
        env = {key: value for key, value in os.environ.items() if not key.startswith("DSH_")}
        env.update({
            "DSH_HOME": str(self.home),
            "NO_COLOR": "1",
        })
        env.update(self.extra_env)
        return env

    # ---------------------------------------------------------------- 生命周期
    def start(self) -> dict[str, Any]:
        if self._proc is not None:
            raise DshRuntimeError("运行时已经启动", code="DSH_RUNTIME_ALREADY_STARTED")
        self.home.mkdir(parents=True, exist_ok=True)
        self.workspace.mkdir(parents=True, exist_ok=True)
        env = self._child_env()
        bundled_modules = Path(self.dsh_bin).parent / "node_modules"
        provisioned = provision_dependency_root(self.dsh_bin, bundled_modules)
        if provisioned:
            self._provisioned = provisioned
        cmd = [self.dsh_bin, "--profile", self.profile]
        for patch in self.patches:
            cmd.extend(["--patch", str(patch)])
        try:
            self._proc = subprocess.Popen(
                cmd, cwd=str(self.workspace), env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1, shell=False,
                # Windows 下运行时是控制台程序：桌面版启动 Agent 时会闪出 CMD 窗口。
                # 只对这一个子进程隐藏窗口，管道仍然正常读取，不影响开发环境行为。
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
        except FileNotFoundError as exc:
            raise DshRuntimeError(
                f"未找到 DSH 运行时：{self.dsh_bin}", code="DSH_RUNTIME_MISSING",
            ) from exc
        self._reader = threading.Thread(target=self._read_loop, name="dsh-reader", daemon=True)
        self._reader.start()
        threading.Thread(target=self._read_stderr, name="dsh-stderr", daemon=True).start()

        result = self.request("initialize", {
            "cwd": str(self.workspace), "provider": self.provider, "model": self.model,
            "approvalRequests": True, "capabilities": {"userQuestions": True},
        })
        server = (result.get("serverInfo") or {}).get("name")
        if server != EXPECTED_SERVER:
            self._force_kill()
            raise DshRuntimeError(
                f"DSH 运行时握手对象不符：{server!r}（期望 {EXPECTED_SERVER!r}）",
                code="DSH_RUNTIME_MISMATCH",
            )
        self.initialized = True
        logger.info("dsh_runtime_started", extra={"home": str(self.home), "provider": self.provider})
        return result

    def stop(self, *, timeout: float = 20.0) -> int:
        """优雅关闭；超时或异常一律回收整棵进程树（POC-3 的孤儿进程结论）。"""
        proc = self._proc
        if proc is None:
            return 0
        code = -1
        try:
            if proc.poll() is None:
                try:
                    self.request("shutdown", {}, timeout=timeout)
                except DshRuntimeError:
                    pass
                code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            code = self._force_kill()
        finally:
            self._closed.set()
            self._proc = None
            self.initialized = False
            logger.info("dsh_runtime_stopped", extra={"exit_code": code})
        return code

    def terminate(self, *, timeout: float = 5.0) -> int:
        """快速回收：先关 stdin（运行时以 stdin 结束为退出信号），超时再杀进程树。

        与 ``stop()`` 的区别是**不尝试 ``shutdown`` 请求**——本运行时没有该 RPC，
        发过去只会拿到一个错误再干等超时，切权限模式时会让界面卡 20 秒。
        """
        proc = self._proc
        if proc is None:
            return 0
        code = -1
        try:
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            code = self._force_kill()
        finally:
            self._closed.set()
            self._proc = None
            self.initialized = False
        return code

    def _force_kill(self) -> int:
        proc = self._proc
        if proc is None:
            return -1
        # Windows 上必须杀进程树，否则 MCP stdio 子进程会残留（Stage 1 POC-3 实测）。
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                               capture_output=True, text=True, errors="replace", check=False)
            else:
                proc.kill()
        except Exception:  # noqa: BLE001 - 回收失败不得掩盖原始错误
            logger.exception("dsh_runtime_kill_failed")
        try:
            return proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            return -1

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    # ---------------------------------------------------------------- 协议
    def request(self, method: str, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise DshRuntimeError("运行时未启动", code="DSH_RUNTIME_NOT_STARTED")
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
        frame = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        with self._lock:
            self._pending[request_id] = {"event": threading.Event(), "reply": None}
            slot = self._pending[request_id]
        try:
            proc.stdin.write(json.dumps(frame, ensure_ascii=False) + "\n")
            proc.stdin.flush()
        except OSError as exc:
            with self._lock:
                self._pending.pop(request_id, None)
            raise DshRuntimeError(f"写入运行时失败：{exc}", code="DSH_RUNTIME_IO") from exc
        if not slot["event"].wait(timeout or self.request_timeout):
            with self._lock:
                self._pending.pop(request_id, None)
            raise DshRuntimeError(f"运行时未在时限内响应 {method}", code="DSH_RUNTIME_TIMEOUT")
        reply = slot["reply"] or {}
        if "error" in reply:
            error = reply["error"]
            raise DshRuntimeError(
                f"{method} 失败：{error.get('message') if isinstance(error, dict) else error}",
                code="DSH_RUNTIME_ERROR",
            )
        return reply.get("result") or {}

    def prompt(self, text: str, *, session_id: str, time_zone: str | None = None) -> dict[str, Any]:
        if not self.initialized:
            raise DshRuntimeError("运行时尚未完成 initialize", code="DSH_RUNTIME_NOT_READY")
        params: dict[str, Any] = {
            "sessionId": session_id,
            "contentBlocks": [{"type": "text", "text": text}],
        }
        if time_zone:
            params["timeZone"] = time_zone
        return self.request("session/prompt", params)

    def new_session_id(self) -> str:
        return f"strideflux-{uuid.uuid4().hex}"

    # ---------------------------------------------------------------- 读循环
    def _read_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                logger.warning("dsh_runtime_bad_frame", extra={"frame": line[:300]})
                continue
            self._dispatch(message)

    def _dispatch(self, message: dict[str, Any]) -> None:
        if "method" in message:
            method = message["method"]
            params = message.get("params") or {}
            request_id = message.get("id")
            try:
                if method == "approval/request" and self.on_approval is not None:
                    outcome = self.on_approval(params)
                    self._respond(request_id, {"outcome": outcome or "rejected"})
                    return
                if method == "user-question/ask" and self.on_user_question is not None:
                    answer = self.on_user_question(params)
                    self._respond(request_id, answer if answer is not None else {"cancelled": True})
                    return
            except Exception:  # noqa: BLE001 - 判定失败必须 fail-closed
                logger.exception("dsh_runtime_client_request_failed", extra={"method": method})
                if request_id is not None:
                    self._respond(request_id, {"outcome": "rejected"})
                return
            if self.on_event is not None:
                try:
                    self.on_event(DshEvent(method=method, params=params))
                except Exception:  # noqa: BLE001 - 事件消费者异常不得影响协议
                    logger.exception("dsh_runtime_event_handler_failed", extra={"method": method})
            if request_id is not None:
                self._respond(request_id, {})
            return
        request_id = message.get("id")
        if request_id is None:
            return
        with self._lock:
            slot = self._pending.pop(int(request_id), None)
        if slot is not None:
            slot["reply"] = message
            slot["event"].set()

    def _respond(self, request_id: Any, result: Any) -> None:
        proc = self._proc
        if request_id is None or proc is None or proc.stdin is None:
            return
        frame = {"jsonrpc": "2.0", "id": request_id, "result": result}
        try:
            proc.stdin.write(json.dumps(frame, ensure_ascii=False) + "\n")
            proc.stdin.flush()
        except OSError:
            logger.warning("dsh_runtime_respond_failed", extra={"id": request_id})

    def _read_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        for line in proc.stderr:
            text = line.rstrip()
            if not text:
                continue
            self._stderr.append(text)
            del self._stderr[:-200]
            logger.info("dsh_runtime_stderr", extra={"line": text[:400]})

    @property
    def stderr_tail(self) -> list[str]:
        return list(self._stderr)


def resolve_dsh_bin() -> str | None:
    """按优先级解析运行时可执行文件。

    1. ``STRIDEFLUX_DSH_BIN``（运维/测试显式指定）
    2. PyInstaller 打包目录 ``_MEIPASS/dsh/dsh.exe``
    3. 已安装的 ``deepseek-harness-runtime-bin`` 自带可执行文件（``requirements-dsh.txt``）
    4. PATH 上的 ``dsh``
    """
    env = os.environ.get("STRIDEFLUX_DSH_BIN")
    if env:
        return env
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        # 打包目录：优先 dsh.exe，其次 dsh/ 下任意可执行文件（官方 wheel 的
        # 文件名是 deepseek-harness-sdk-runtime-<platform>-<arch>.exe）。
        directory = Path(meipass) / "dsh"
        exact = directory / "dsh.exe"
        if exact.exists():
            return str(exact)
        if directory.is_dir():
            for candidate in sorted(directory.glob("*.exe")):
                return str(candidate)
    try:  # 官方运行时轮子自带 Node 依赖树，无需系统 Node
        from deepseek_harness_runtime import bundled_runtime_path

        path = bundled_runtime_path()
        if path and Path(path).exists():
            return str(path)
    except Exception:  # noqa: BLE001 - 未安装该轮子时按 PATH 回退
        pass
    return shutil.which("dsh")


__all__ = ["DshEvent", "DshRuntime", "DshRuntimeError", "EXPECTED_SERVER", "resolve_dsh_bin"]
