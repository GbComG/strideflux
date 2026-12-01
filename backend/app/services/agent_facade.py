"""Agent 会话门面：把 DSH 运行时的原始事件归一化成 StrideFlux 的 run 事件。

职责边界：
- **只做编排与翻译**：不实现 Agent 循环、不实现工具、不实现模型调用（这些是 DSH 的）；
- 事件名与前端契约一致（任务书「新增核心工作包」§6）：``run_started / plan_updated /
  tool_call_started / approval_required / tool_call_completed / tool_call_failed /
  run_completed / run_cancelled``；
- 所有状态都来自运行时真实事件，**没有假进度**；
- 运行时不可用时 ``start_run`` 直接失败（明确错误码），不返回"看起来在跑"的空状态。
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from app.core.logging import get_logger
from app.services.dsh_runtime import DshEvent, DshRuntime, DshRuntimeError

logger = get_logger("runnerdata.agent_facade")


@dataclass
class AgentRun:
    """一次用户提问的可见状态（线程安全的追加模型）。"""

    run_id: str
    session_id: str
    conversation_id: int | None = None
    status: str = "running"           # running | completed | failed | cancelled | waiting_approval
    finish_reason: str | None = None
    final_text: str = ""
    error: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    condition: threading.Condition = field(default_factory=threading.Condition, repr=False)
    started_at: float = field(default_factory=time.time)
    #: 快照落盘回调（由门面注入；测试可为 None）。
    listener: Any = field(default=None, repr=False)
    #: ``callId -> 工具名``：``tool/result`` 事件不带工具名，只能从 ``tool/call`` 回填。
    tool_names: dict[str, str] = field(default_factory=dict, repr=False)

    def _notify(self) -> None:
        if self.listener is not None:
            try:
                self.listener(self.snapshot())
            except Exception:  # noqa: BLE001 - 落盘失败不影响执行
                logger.exception("agent_run_listener_failed")

    def publish(self, event: dict[str, Any]) -> None:
        with self.condition:
            self.events.append(event)
            self.condition.notify_all()
        self._notify()

    def finish(self, *, status: str, finish_reason: str | None = None, error: str | None = None) -> None:
        with self.condition:
            if self.status in {"completed", "failed", "cancelled"}:
                return
            self.status = status
            self.finish_reason = finish_reason
            self.error = error
            self.condition.notify_all()
        self._notify()

    def snapshot(self) -> dict[str, Any]:
        with self.condition:
            return {
                "run_id": self.run_id,
                "session_id": self.session_id,
                "conversation_id": self.conversation_id,
                "status": self.status,
                "finish_reason": self.finish_reason,
                "final_text": self.final_text,
                "error": self.error,
                "events": list(self.events),
            }

    def events_after(self, index: int, *, timeout: float = 0.0) -> tuple[list[dict], int]:
        """返回 ``index`` 之后的事件与新游标（SSE 拉取用）。"""
        with self.condition:
            if index >= len(self.events) and self.status == "running" and timeout:
                self.condition.wait_for(
                    lambda: len(self.events) > index or self.status != "running", timeout,
                )
            return list(self.events[index:]), len(self.events)


def _text_of(message: dict[str, Any]) -> str:
    parts = []
    for block in (message.get("content") or []):
        if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
            parts.append(block["text"])
    return "".join(parts)


def normalize_event(method: str, params: dict[str, Any], run: AgentRun) -> list[dict[str, Any]]:
    """把一条运行时通知翻译成零到多条 StrideFlux 事件。"""
    out: list[dict[str, Any]] = []
    if method == "session.status":
        status = params.get("status")
        if status == "running":
            out.append({"type": "run_started", "session_id": params.get("sessionId")})
        elif status == "idle":
            out.append({"type": "run_idle"})
        return out
    if method != "session.event":
        return out
    event = params.get("event") or {}
    kind = event.get("type")
    data = event.get("data") or {}
    if kind == "step/start":
        out.append({"type": "plan_updated", "step": data.get("step"), "turn": data.get("turn")})
    elif kind == "tool/call":
        if data.get("callId") and data.get("name"):
            run.tool_names[str(data["callId"])] = str(data["name"])
        out.append({
            "type": "tool_call_started",
            "tool": data.get("name"),
            "call_id": data.get("callId"),
            "arguments": data.get("arguments"),
            "step": data.get("step"),
        })
    elif kind == "tool/result":
        message = data.get("message") or {}
        text = _text_of(message)
        # 0.2.2 的工具失败结果是 `Error: ...` 文本（不再是 JSON `ok:false`），
        # 只认 JSON 会把失败渲染成成功——这里两种形状都判。
        ok = (not text.lstrip().startswith("Error:")
              and '"ok": false' not in text and '"ok":false' not in text
              and not message.get("isError"))
        call_id = message.get("toolCallId")
        out.append({
            "type": "tool_call_completed" if ok else "tool_call_failed",
            "tool": run.tool_names.get(str(call_id)) if call_id else None,
            "call_id": call_id,
            "ok": ok,
            "summary": text[:600],
            "step": data.get("step"),
        })
    elif kind == "assistant/message":
        message = data.get("message") or {}
        text = _text_of(message)
        if text:
            run.final_text = text
            out.append({"type": "answer", "text": text})
    elif kind == "turn/end":
        reason = (data.get("reason") or {})
        finish = reason.get("kind")
        error = ((reason.get("error") or {}).get("message")) if isinstance(reason, dict) else None
        out.append({"type": "run_completed", "finish_reason": finish, "error": error})
        run.finish(status="completed" if finish == "completed" else "failed",
                   finish_reason=finish, error=error)
    return out


class AgentFacade:
    """持有唯一的 DSH 运行时，并把提问派发成 run。"""

    def __init__(
        self,
        *,
        runtime_factory: Callable[[dict[str, Any]], DshRuntime] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._runtime: DshRuntime | None = None
        self._runtime_factory = runtime_factory
        self._runs: dict[str, AgentRun] = {}
        self._store = None
        self._lock = threading.Lock()
        self._clock = clock
        #: 启动前回调：预算网关用它把本次 run 绑定成当前计费归属。
        self.on_run_start: Callable[[AgentRun], None] | None = None

    # ------------------------------------------------------------ runtime
    def runtime(self) -> DshRuntime:
        with self._lock:
            if self._runtime is not None and self._runtime.running:
                return self._runtime
            raise DshRuntimeError("DSH 运行时尚未启动", code="DSH_RUNTIME_NOT_STARTED")

    def attach_runtime(self, runtime: DshRuntime) -> None:
        with self._lock:
            self._runtime = runtime

    def shutdown(self) -> int:
        with self._lock:
            runtime, self._runtime = self._runtime, None
        return runtime.stop() if runtime is not None else 0

    # ------------------------------------------------------------ runs
    def start_run(self, *, prompt: str, session_id: str | None = None,
                  time_zone: str = "Asia/Shanghai", conversation_id: int | None = None) -> AgentRun:
        runtime = self.runtime()
        # 同一会话固定 DSH session id：运行时按 session 持久化历史，后续可接 resume。
        sid = session_id or (f"conv-{conversation_id}" if conversation_id else runtime.new_session_id())
        run = AgentRun(run_id=uuid.uuid4().hex, session_id=sid, conversation_id=conversation_id)
        if self._store is not None:
            run.listener = self._store.save
        with self._lock:
            self._runs[run.run_id] = run

        def on_event(event: DshEvent) -> None:
            for normalized in normalize_event(event.method, event.params, run):
                run.publish(normalized)

        def on_approval(params: dict[str, Any]) -> str | None:
            # DSH 原生语义：没有 answerer 就 fail-closed。这里把请求交给前端审批卡，
            # 用户点的"允许"只覆盖这一次操作（allowed-once），不做授权累积。
            from app.services import agent_permission as perm

            reason = params.get("reason")
            blocked = perm.protected_targets(reason)
            if blocked:
                # 升级审批一旦放行，原生写入就不再受沙箱围栏约束；命中保护位置时
                # RunnerData 直接拒绝，并把原因回给模型，而不是交给用户去赌。
                run.publish({
                    "type": "approval_denied_automatic",
                    "tool": params.get("toolName"),
                    "reason": reason,
                    "targets": blocked,
                    "request_id": params.get("requestId"),
                })
                return "rejected"
            outcome = perm.get_broker().request(
                run_id=run.run_id, params=params, notify=run.publish,
            )
            run.publish({
                "type": "approval_settled",
                "request_id": params.get("requestId"),
                "outcome": outcome,
            })
            return outcome

        runtime.on_event = on_event
        runtime.on_approval = on_approval
        if self.on_run_start is not None:
            try:
                self.on_run_start(run)
            except Exception:  # noqa: BLE001 - 计费归属失败必须阻止本次调用，而不是照常花钱
                run.publish({"type": "run_failed", "code": "BUDGET_BIND_FAILED",
                             "message": "预算网关未能绑定本次任务"})
                run.finish(status="failed", error="BUDGET_BIND_FAILED")
                return run
        try:
            runtime.prompt(prompt, session_id=run.session_id, time_zone=time_zone)
        except DshRuntimeError as exc:
            run.publish({"type": "run_failed", "code": exc.code, "message": str(exc)})
            run.finish(status="failed", error=str(exc))
        return run

    def attach_store(self, store: Any) -> None:
        """挂载快照库：之后的 run 变更会落盘，`get()` 也能读回历史。"""
        self._store = store

    def get(self, run_id: str) -> AgentRun | None:
        with self._lock:
            run = self._runs.get(run_id)
        if run is not None:
            return run
        if self._store is None:
            return None
        return self._restore(run_id)

    def _restore(self, run_id: str) -> AgentRun | None:
        from app.services.agent_run_store import mark_interrupted

        snapshot = self._store.load(run_id)
        if snapshot is None:
            return None
        snapshot = mark_interrupted(snapshot)
        run = AgentRun(
            run_id=str(snapshot.get("run_id") or run_id),
            session_id=str(snapshot.get("session_id") or ""),
            conversation_id=snapshot.get("conversation_id"),
            status=str(snapshot.get("status") or "failed"),
            finish_reason=snapshot.get("finish_reason"),
            final_text=str(snapshot.get("final_text") or ""),
            error=snapshot.get("error"),
            events=[event for event in (snapshot.get("events") or []) if isinstance(event, dict)],
        )
        with self._lock:
            self._runs[run.run_id] = run
        return run

    def recent_runs(self, limit: int = 20, *, conversation_id: int | None = None) -> list[dict[str, Any]]:
        from app.services.agent_run_store import mark_interrupted

        if self._store is None:
            with self._lock:
                items = [run.snapshot() for run in list(self._runs.values())][::-1]
        else:
            items = [mark_interrupted(item) for item in self._store.recent(limit)]
        if conversation_id is not None:
            items = [item for item in items if item.get("conversation_id") == conversation_id]
        return items[:limit]

    def wait(self, run_id: str, timeout: float = 120.0) -> AgentRun | None:
        run = self.get(run_id)
        if run is None:
            return None
        with run.condition:
            run.condition.wait_for(
                lambda: run.status in {"completed", "failed", "cancelled"}, timeout,
            )
        return run

    def iter_events(self, run_id: str, *, poll: float = 0.5) -> Iterable[dict[str, Any]]:
        """SSE 友好的事件迭代器：跑到结束为止。"""
        run = self.get(run_id)
        if run is None:
            return
        cursor = 0
        while True:
            events, cursor = run.events_after(cursor, timeout=poll)
            for event in events:
                yield event
            if run.status in {"completed", "failed", "cancelled"}:
                # 收尾：把最后一批事件发完再结束
                events, cursor = run.events_after(cursor)
                for event in events:
                    yield event
                return


_facade: AgentFacade | None = None


def get_agent_facade() -> AgentFacade:
    global _facade
    if _facade is None:
        _facade = AgentFacade()
    return _facade


__all__ = ["AgentFacade", "AgentRun", "get_agent_facade", "normalize_event"]
