"""测试替身：模拟官方 DSH SDK 运行时的 stdio JSON-RPC 行为。

只实现 StrideFlux 托管层用到的方法：
- initialize → serverInfo（可切换成错误实现用于握手校验测试）
- session/prompt → 先推一条 session.event，再向客户端发 approval/request，
  收到决定后把结果写到 FAKE_DSH_OUTCOME_FILE，最后返回入队回执
- shutdown → 回复并退出

环境变量：
- FAKE_DSH_MODE = normal | wrong-server
- FAKE_DSH_OUTCOME_FILE = 记录审批决定路径
"""
from __future__ import annotations

import json
import os
import sys

MODE = os.environ.get("FAKE_DSH_MODE", "normal")
OUTCOME_FILE = os.environ.get("FAKE_DSH_OUTCOME_FILE", "")


def send(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> int:
    pending_approval: str | None = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        method = message.get("method")
        request_id = message.get("id")
        if method is None and request_id == 100 and pending_approval is not None:
            outcome = (message.get("result") or {}).get("outcome")
            if OUTCOME_FILE:
                with open(OUTCOME_FILE, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps({"outcome": outcome}) + "\n")
            if pending_approval:
                send({"jsonrpc": "2.0", "id": int(pending_approval), "result": {"messageId": "msg-1"}})
                pending_approval = None
            continue
        if method == "initialize":
            name = "not-deepseek-harness" if MODE == "wrong-server" else "deepseek-harness-sdk-runtime"
            send({"jsonrpc": "2.0", "id": request_id,
                  "result": {"serverInfo": {"name": name, "version": "fake-0"}}})
        elif method == "session/prompt":
            send({"jsonrpc": "2.0", "method": "session.status",
                  "params": {"sessionId": "s", "status": "running"}})
            send({"jsonrpc": "2.0", "method": "session.event",
                  "params": {"sessionId": "s", "event": {"type": "turn/start", "data": {"turn": 1}}}})
            pending_approval = str(request_id)
            send({"jsonrpc": "2.0", "id": 100, "method": "approval/request",
                  "params": {"requestId": "req-1", "sessionId": "s",
                             "toolName": "get_activities_by_date", "reason": "read training data"}})
        elif method == "shutdown":
            send({"jsonrpc": "2.0", "id": request_id, "result": {}})
            return 0
        else:
            send({"jsonrpc": "2.0", "id": request_id, "result": {}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
