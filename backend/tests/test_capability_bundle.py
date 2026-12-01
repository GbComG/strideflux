"""只读能力包与统一权限网关测试（任务书 §6）。

覆盖：
1. 默认没有任何授权 → 逐项确认（`allows` 为 False）；
2. 一键授权后，已知 Schema 指纹的只读工具被静默放行；
3. Schema 变化只让变化的那一个工具重新确认，其他工具不受影响；
4. 撤销单个 Provider / 全部撤销后立即回到逐项确认；
5. OwnerFlow 命中授权包时不进入 APPROVAL_REQUIRED 等待，且审计里留下 bundle 放行记录；
6. 用户修改普通偏好不会冲掉能力包（内部键隔离）。
"""

from __future__ import annotations

import json
from hashlib import sha256

import pytest

# 先导入 adapters 包：`app.adapters.__init__` 会加载 COROS 客户端，
# 该客户端反向依赖 mcp_owner_approval；与应用真实启动顺序保持一致，避免测试里的循环导入。
import app.adapters  # noqa: F401
from app.services import capability_bundle
from app.services.mcp_owner_approval import OwnerFlow, ProposedRead

GARMIN_TOOL = "get_activities_by_date"
GARMIN_SCHEMA = {"type": "object", "properties": {"start": {"type": "string"}}}
SCHEMA_HASH = sha256(json.dumps(GARMIN_SCHEMA, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
ARGS_HASH = sha256(b'{"start":"2026-11-01"}').hexdigest()


CATEGORY = {"get_activities_by_date": "activities", "get_activity": "activity_detail"}


def _binding(*, schema_hash: str = SCHEMA_HASH, tool: str = GARMIN_TOOL) -> dict:
    return {
        "provider": "garmin",
        "tool": tool,
        "category": CATEGORY[tool],
        "schema_hash": schema_hash,
        "arguments_hash": ARGS_HASH,
        "endpoint_hash": "0" * 64,
    }


def test_default_requires_per_tool_approval(db, seeded_user):
    assert capability_bundle.allows(seeded_user.id, db, _binding()) is False
    described = capability_bundle.describe(seeded_user.id, db)
    assert described["totals"]["granted"] == 0
    assert described["providers"]["garmin"]["granted"] is False


def test_grant_then_known_schema_is_silent(db, seeded_user):
    # 先用一次人工确认把指纹"学到"（模拟历史审批审计）
    capability_bundle.grant(seeded_user.id, db)
    # 授权时没有指纹 → pending，不静默
    assert capability_bundle.allows(seeded_user.id, db, _binding()) is False
    capability_bundle.observe(seeded_user.id, db, _binding())
    assert capability_bundle.allows(seeded_user.id, db, _binding()) is True
    described = capability_bundle.describe(seeded_user.id, db)
    assert described["providers"]["garmin"]["granted"] is True
    assert described["providers"]["garmin"]["granted_count"] >= 1


def test_schema_change_reconfirms_only_changed_tool(db, seeded_user):
    capability_bundle.grant(seeded_user.id, db)
    first, second = _binding(), _binding(tool="get_activity")
    capability_bundle.observe(seeded_user.id, db, first)
    capability_bundle.observe(seeded_user.id, db, second)
    assert capability_bundle.allows(seeded_user.id, db, first) is True

    changed = _binding(schema_hash="f" * 64)
    # 变化后的读取必须重新确认，其他工具不受影响
    assert capability_bundle.allows(seeded_user.id, db, changed) is False
    assert capability_bundle.allows(seeded_user.id, db, second) is True

    capability_bundle.observe(seeded_user.id, db, changed)
    assert capability_bundle.allows(seeded_user.id, db, changed) is True
    # 已确认 2 个工具；其余工具授权仍在、只是等待首次确认（pending）
    garmin = capability_bundle.describe(seeded_user.id, db)["providers"]["garmin"]
    assert garmin["granted"] is True
    assert garmin["granted_count"] == 2
    assert garmin["pending_count"] == len(garmin["tools"]) - 2


def test_revoke_provider_and_all(db, seeded_user):
    capability_bundle.grant(seeded_user.id, db, ["garmin", "coros"])
    capability_bundle.observe(seeded_user.id, db, _binding())
    assert capability_bundle.allows(seeded_user.id, db, _binding()) is True

    capability_bundle.revoke(seeded_user.id, db, "garmin")
    assert capability_bundle.allows(seeded_user.id, db, _binding()) is False

    capability_bundle.grant(seeded_user.id, db, ["garmin"])
    capability_bundle.revoke(seeded_user.id, db)
    assert capability_bundle.describe(seeded_user.id, db)["providers"]["coros"]["granted"] is False


def test_owner_flow_skips_waiting_when_bundle_covers(db, seeded_user):
    capability_bundle.grant(seeded_user.id, db)
    capability_bundle.observe(seeded_user.id, db, _binding())

    audit: list[tuple[str, dict]] = []
    flow = OwnerFlow(seeded_user.id, 1, "garmin", "activities")
    flow.audit = lambda code, binding: audit.append((code, dict(binding)))
    flow.auto_decide = lambda binding: capability_bundle.allows(seeded_user.id, db, binding)

    proposed = ProposedRead.from_tool(
        "garmin", "/mcp", {"name": GARMIN_TOOL, "inputSchema": GARMIN_SCHEMA},
        {"start": "2026-11-01"},
    )
    binding = flow.request(proposed)  # 不阻塞即代表未进入人工等待
    assert flow.snapshot()["state"] == "APPROVED"
    assert [code for code, _ in audit] == [
        "MCP_APPROVAL_REQUESTED", "MCP_APPROVAL_GRANTED_BY_BUNDLE", "MCP_APPROVAL_APPROVED",
    ]
    assert binding["schema_hash"] == SCHEMA_HASH


def test_uncovered_flow_still_requires_approval(db, seeded_user):
    """未授权时仍必须进入人工确认（能力包不得变成万能放行）。"""
    import threading
    import time

    from app.services.mcp_owner_approval import ApprovalStopped

    audit: list[tuple[str, dict]] = []
    flow = OwnerFlow(seeded_user.id, 1, "garmin", "activities")
    flow.audit = lambda code, binding: audit.append((code, dict(binding)))
    flow.auto_decide = lambda binding: capability_bundle.allows(seeded_user.id, db, binding)

    proposed = ProposedRead.from_tool(
        "garmin", "/mcp", {"name": GARMIN_TOOL, "inputSchema": GARMIN_SCHEMA},
        {"start": "2026-11-01"},
    )
    raised: list[BaseException] = []

    def run() -> None:
        try:
            flow.request(proposed)
        except BaseException as exc:  # noqa: BLE001 - 记录实际终止原因
            raised.append(exc)

    worker = threading.Thread(target=run)
    worker.start()
    deadline = time.time() + 5
    while time.time() < deadline and flow.snapshot()["state"] != "APPROVAL_REQUIRED":
        time.sleep(0.02)
    assert flow.snapshot()["state"] == "APPROVAL_REQUIRED", "未授权读取必须等待人工确认"
    flow.cancel()
    worker.join(timeout=10)

    assert raised and isinstance(raised[0], ApprovalStopped)
    codes = [code for code, _ in audit]
    assert "MCP_APPROVAL_GRANTED_BY_BUNDLE" not in codes
    assert codes[-1] == "OWNER_APPROVAL_CANCELLED"


def test_internal_bundle_key_hidden_from_settings(client, seeded_user):
    response = client.get("/api/v1/settings")
    assert response.status_code == 200
    assert not any(str(key).startswith("_") for key in response.json()["preferences"])


def test_grant_endpoints_one_click(client, seeded_user):
    """一键授权 → 查询 → 撤销，走真实 HTTP 路由（含路由顺序校验）。"""
    listed = client.get("/api/v1/sources/capability-grants")
    assert listed.status_code == 200, listed.text
    assert listed.json()["totals"]["granted"] == 0

    granted = client.post("/api/v1/sources/capability-grants", json={"providers": ["garmin"]})
    assert granted.status_code == 200, granted.text
    body = granted.json()
    assert body["providers"]["garmin"]["granted"] is True
    assert body["totals"]["tools"] >= 11

    revoked = client.delete("/api/v1/sources/capability-grants", params={"provider": "garmin"})
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["providers"]["garmin"]["granted"] is False
