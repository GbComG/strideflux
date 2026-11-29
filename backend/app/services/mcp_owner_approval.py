"""Explicit, one-shot consent for an individual vendor read in a desktop sync."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
import json
from threading import Condition, Lock
from time import monotonic
from uuid import uuid4

from app.adapters.base import AdapterError
from app.core.errors import ConflictError, NotFoundError


APPROVAL_TIMEOUT_S = 90
#: How long ``cancel`` waits for an in-progress wire entry before acknowledging anyway.
#: The wait only orders the two threads; correctness comes from the stop flag and the
#: entry counter, both of which are read and written under the flow condition.
CANCEL_ADMISSION_WAIT_S = 0.5
#: Upper bound for one read to wait its turn on the wire entry. The entry lock is only
#: held across the HTTP request/response-header phase, never across the body read.
ENTRY_ADMISSION_WAIT_S = 60
DESKTOP_RUN = uuid4().hex
active_flow: ContextVar[OwnerFlow | None] = ContextVar("mcp_owner_flow", default=None)

# Labels and purpose are controlled locally. A vendor description cannot change consent.
DATA_READS = {
    "garmin": {
        "get_activities_by_date": "activities",
        "get_activity": "activity_detail",
        "get_activity_splits": "activity_laps",
        "get_activity_fit_data": "activity_samples",
        "get_training_status": "training_status",
        "get_training_load_trend": "training_load",
        "get_sleep_data": "sleep",
        "get_hrv_data": "sleep_hrv",
        "get_lactate_threshold": "lactate_threshold",
        "get_body_battery": "body_battery",
        "get_recovery_time_remaining": "recovery",
    },
    "coros": {
        "querySportRecords": "activities",
        "getActivityDetail": "activity_detail",
        "queryActivityLapData": "activity_laps",
        "querySleepOverview": "sleep",
        "querySleepHrv": "sleep_hrv",
        "queryFitnessAssessmentOverview": "fitness",
    },
}


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


class ApprovalStopped(Exception):
    """Stop the pipeline even when an optional provider operation catches AdapterError."""

    def __init__(self, code: str):
        super().__init__("本次同步的读取确认已结束")
        self.code = code


@dataclass(frozen=True, slots=True)
class ProposedRead:
    provider: str
    tool: str
    endpoint: str
    schema: str
    arguments: str
    category: str

    @classmethod
    def from_tool(cls, provider: str, endpoint: str, descriptor: dict, arguments: dict):
        name = descriptor.get("name")
        category = DATA_READS.get(provider, {}).get(name)
        schema = descriptor.get("inputSchema")
        if not category or not isinstance(schema, dict) or schema.get("type") != "object":
            raise AdapterError("无法确认工具的读取范围", code="MCP_APPROVAL_TOOL_UNVERIFIED")
        return cls(provider, name, endpoint, canonical(schema), canonical(arguments), category)

    def binding(self) -> dict:
        return {
            "provider": self.provider, "tool": self.tool, "category": self.category,
            "schema_hash": digest(self.schema), "arguments_hash": digest(self.arguments),
            "endpoint_hash": digest(self.endpoint),
        }


class OwnerFlow:
    def __init__(self, user_id: int, source_id: int, provider: str, scope: str):
        self.user_id = user_id
        self.source_id = source_id
        self.provider = provider
        self.scope = scope
        self.condition = Condition()
        self.state = "CONNECTED"
        self.challenge = None
        self.deadline = 0.0
        self.stop_code = None
        self.audit = None
        self._sealed = False
        self._request_in_flight = False
        self._dispatched_reads = 0
        #: Wire-entry arbitration. Held from the admission check until the transport has
        #: accepted the request (response headers received), so ``cancel`` can never slip
        #: into the gap between "read admitted" and "read on the wire".
        self._admission = Lock()
        #: Reads whose transport entry is currently executing inside that lock.
        self._entries = 0

    def snapshot(self) -> dict:
        with self.condition:
            challenge = self.challenge if self.state == "APPROVAL_REQUIRED" else None
            return {"state": self.state, "challenge": challenge,
                    "request_in_flight": self._request_in_flight or self._entries > 0,
                    "dispatched_reads": self._dispatched_reads}

    def decide(self, challenge_id: str, decision: str, binding: dict) -> None:
        with self.condition:
            expected = self.challenge
            if (self.state != "APPROVAL_REQUIRED" or expected is None or monotonic() >= self.deadline
                    or challenge_id != expected["id"]
                    or set(binding) != {"provider", "tool", "schema_hash", "arguments_hash"}
                    or any(value != expected[key] for key, value in binding.items())):
                raise ConflictError("这项读取确认已失效，请查看当前请求", code="MCP_APPROVAL_MISMATCH")
            self.state = "APPROVED" if decision == "approve" else "CANCELLING"
            if decision == "reject":
                self.stop_code = "OWNER_APPROVAL_REJECTED"
            self.condition.notify_all()

    def cancel(self) -> bool:
        """Record the stop under the lock that admits outgoing reads.

        Cancellation and the wire entry share ``_admission``. Whichever takes it first
        decides: an accepted stop means no read can start afterwards, and an entry that
        already holds it is reported as in flight and will be counted when accepted.
        """
        admitted = self._admission.acquire(timeout=CANCEL_ADMISSION_WAIT_S)
        try:
            with self.condition:
                if self.stop_code:
                    return True
                if self._sealed:
                    return False
                self.stop_code = "OWNER_APPROVAL_CANCELLED"
                self.state = "CANCELLING"
                self.condition.notify_all()
                return True
        finally:
            if admitted:
                self._admission.release()

    def check(self):
        with self.condition:
            if self.stop_code:
                raise ApprovalStopped(self.stop_code)

    def finish(self, status: str):
        with self.condition:
            if self._request_in_flight or self._entries:
                raise RuntimeError("MCP request still in flight at sync completion")
            self._sealed = True
            self.state = {"succeeded": "SYNCED", "cancelled": "CANCELLED"}.get(status, "FAILED")
            self.challenge = None

    def seal(self) -> str | None:
        """Commit to final job processing and return any cancellation already accepted."""
        with self.condition:
            self._sealed = True
            return self.stop_code

    @property
    def dispatched_reads(self) -> int:
        with self.condition:
            return self._dispatched_reads

    @contextmanager
    def dispatch(self):
        """Lease one read for the current task without touching the wire.

        The lease keeps ``request_in_flight`` truthful from the moment the transport
        accepts the read until the response has been read and closed. The actual wire
        entry is performed by :meth:`enter_transport`, which is where cancellation and
        dispatch are arbitrated.
        """
        with self.condition:
            self.check()
            if (self._sealed or self._request_in_flight or self._entries
                    or self.state != "APPROVED"):
                raise AdapterError("此读取请求尚未得到负责人确认", code="OWNER_APPROVAL_REQUIRED")
        try:
            yield
        finally:
            with self.condition:
                self._request_in_flight = False

    def enter_transport(self, enter):
        """Hand one read to the transport, or lose the race to cancellation.

        ``enter`` performs the request/response-header phase and returns the accepted
        handle, or ``(None, error)`` when the server answered with an HTTP error status.
        The admission lock is held across that call, so a concurrent cancel either waits
        here and revokes the read before it reaches the wire, or observes
        ``_entries > 0`` and acknowledges that the read is already being handed over.
        Cancellation can therefore never acknowledge a read that has not started and
        still let it through afterwards.
        """
        if not self._admission.acquire(timeout=ENTRY_ADMISSION_WAIT_S):
            raise AdapterError("等待 MCP 传输受理超时", code="TRANSPORT_ERROR", retryable=True)
        try:
            with self.condition:
                self.check()
                if (self._sealed or self._request_in_flight or self._entries
                        or self.state != "APPROVED"):
                    raise AdapterError("此读取请求尚未得到负责人确认", code="OWNER_APPROVAL_REQUIRED")
                # Counted before the call so a cancellation accepted in the admission
                # window reports an entry that is truly crossing the wire: past this
                # point the read is committed and can no longer be revoked.
                self._entries += 1
                self._dispatched_reads += 1
                self.state = "SYNCING"
            try:
                opened = enter()
            except BaseException:
                # No response was accepted, so the read never reached the transport:
                # release the admission and withdraw the provisional dispatch record.
                with self.condition:
                    self._entries -= 1
                    self._dispatched_reads -= 1
                raise
            with self.condition:
                self._entries -= 1
                self._request_in_flight = True
            return opened
        finally:
            self._admission.release()

    def request(self, proposed: ProposedRead) -> dict:
        if self.provider != proposed.provider or self.audit is None:
            raise AdapterError("此读取请求尚未得到负责人确认", code="OWNER_APPROVAL_REQUIRED")
        self.check()
        binding = {"id": uuid4().hex, **proposed.binding()}
        self.audit("MCP_APPROVAL_REQUESTED", binding)
        with self.condition:
            self.check()
            self.challenge = {**binding, "arguments": json.loads(proposed.arguments),
                              "schema": json.loads(proposed.schema), "purpose": self.scope}
            self.deadline = monotonic() + APPROVAL_TIMEOUT_S
            self.state = "APPROVAL_REQUIRED"
            self.condition.wait_for(lambda: self.state != "APPROVAL_REQUIRED", APPROVAL_TIMEOUT_S)
            if self.state == "APPROVAL_REQUIRED":
                self.stop_code = "OWNER_APPROVAL_TIMEOUT"
                self.state = "CANCELLING"
            outcome = self.stop_code or "MCP_APPROVAL_APPROVED"
            self.challenge = None
        self.audit(outcome, binding)
        self.check()
        return binding

    def consume(self, binding: dict):
        self.check()
        self.audit("MCP_APPROVAL_CONSUMED", binding)


class OwnerFlows:
    """Hold active workflows. Database events persist decisions but never recreate a grant."""

    def __init__(self):
        self.active: dict[str, OwnerFlow] = {}
        self.lock = Lock()

    def start(self, flow_id: str, flow: OwnerFlow):
        with self.lock:
            if (flow_id in self.active or len(self.active) >= 4
                    or any((item.user_id, item.source_id) == (flow.user_id, flow.source_id)
                           for item in self.active.values())):
                raise ConflictError("已有同步请求正在处理", detail={"reason": "running_job_conflict"})
            self.active[flow_id] = flow

    def get(self, flow_id: str, user_id: int, source_id: int) -> OwnerFlow:
        with self.lock:
            flow = self.active.get(flow_id)
            if flow is None or (flow.user_id, flow.source_id) != (user_id, source_id):
                raise NotFoundError("同步确认请求已结束或不存在")
            return flow

    def release(self, flow_id: str):
        with self.lock:
            self.active.pop(flow_id, None)

    def cancel_all(self):
        with self.lock:
            for flow in self.active.values():
                flow.cancel()
