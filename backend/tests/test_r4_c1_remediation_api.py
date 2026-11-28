"""R4-C1 生产装配 API 回归（P3 延期）。

三个用例依赖 P3 的 source 创建/同步 HTTP 接口，因此从
``test_r4_c1_remediation.py`` 完整迁移到本文件；业务逻辑、HTTP 请求与断言不变。

全部使用 Fake HTTP / Fake MCP 传输，**不发起任何真实 Garmin 请求**。
"""

from __future__ import annotations

import json

from app.adapters.garmin import GarminMCPAdapter
from app.adapters.garmin_contract import R4_MAX_ACTIVITIES, R4_WINDOW_PAD_DAYS
from app.adapters.garmin_mcp_client import make_http

SESSION_ID = "sess-r4c1"
ENDPOINT = "http://127.0.0.1:8765/mcp"


# --------------------------------------------------------------------- fakes
def _tool(name: str, *, read_only: bool | None = True,
          destructive: bool = False, union: bool = False) -> dict:
    activity_id = {"anyOf": [{"type": "integer"}, {"type": "string"}]} if union else {"type": "string"}
    schema: dict = {"type": "object", "properties": {}, "required": []}
    if name in ("get_activity", "get_activity_splits"):
        schema = {"type": "object", "properties": {"activity_id": activity_id},
                  "required": ["activity_id"]}
    annotations: dict = {}
    if read_only is not None:
        annotations = {"readOnlyHint": read_only, "destructiveHint": destructive}
    return {"name": name, "description": f"{name}（fake）",
            "inputSchema": schema, "annotations": annotations}


DEFAULT_TOOLS = [
    _tool("get_activities_by_date"), _tool("get_activity", union=True),
    _tool("get_activity_splits", union=True), _tool("get_training_status"),
    _tool("get_training_load_trend"),
]


def _activity(activity_id: int, *, start: str = "2026-11-18 07:30:00",
              distance: float = 10_000.0, duration: int = 3600) -> dict:
    return {
        "id": activity_id, "name": f"Run {activity_id}", "type": "running",
        "start_time": start, "distance_meters": distance, "duration_seconds": duration,
        "avg_hr_bpm": 150, "max_hr_bpm": 175, "calories": 620,
        "elevation_gain_meters": 42.0, "elevation_loss_meters": 40.0,
    }


def _envelope(text: str) -> dict:
    return {"jsonrpc": "2.0", "id": 1,
            "result": {"content": [{"type": "text", "text": text}], "isError": False}}


class FakePagedTransport:
    """按页码返回预设响应；可精确控制 has_more / next_page / 溢出。"""

    def __init__(self, pages: dict[int, dict] | None = None, *,
                 tools: list[dict] | None = None) -> None:
        # pages[page] = {"activities": [...], "has_more": bool, "next_page": int|None|"omit"}
        self.pages = pages or {}
        self.tools = DEFAULT_TOOLS if tools is None else tools
        self.calls: list[tuple[str, dict | None, str | None]] = []
        self.cursor_requests: list[dict] = []
        self.init_count = 0

    @staticmethod
    def _json(payload: dict, status: int = 200, headers: dict | None = None):
        base = {"Content-Type": "application/json"}
        base.update(headers or {})
        return status, json.dumps(payload).encode("utf-8"), base

    def __call__(self, payload: dict, token: str | None, session_id: str | None):
        method = payload.get("method")
        params = payload.get("params") or {}
        self.calls.append((method, params, session_id))
        if method == "initialize":
            self.init_count += 1
            return self._json(
                {"jsonrpc": "2.0", "id": 1,
                 "result": {"protocolVersion": "2025-06-18", "capabilities": {},
                            "serverInfo": {"name": "Garmin Connect v1.0"}}},
                headers={"Mcp-Session-Id": SESSION_ID},
            )
        if method == "notifications/initialized":
            return 202, b"", {}
        if method == "tools/list":
            return self._json({"jsonrpc": "2.0", "id": 1, "result": {"tools": self.tools}})
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments") or {}
            activity_id = arguments.get("activity_id")
            if name == "get_activity":
                return self._json(_envelope(json.dumps({"id": activity_id})))
            if name == "get_activity_splits":
                return self._json(_envelope(json.dumps({"activity_id": activity_id, "laps": []})))
            if name != "get_activities_by_date":
                return self._json({"jsonrpc": "2.0", "id": 1,
                                   "error": {"code": -32601, "message": "unknown tool"}})
            self.cursor_requests.append(dict(arguments))
            page = int(arguments.get("page", 0))
            spec = self.pages.get(page, {"activities": [], "has_more": False})
            body = {
                "count": len(spec.get("activities") or []),
                "page": page,
                "page_size": int(arguments.get("page_size", 100)),
                "has_more": spec.get("has_more", False),
                "activities": list(spec.get("activities") or []),
            }
            next_page = spec.get("next_page", "omit")
            if next_page != "omit":
                body["next_page"] = next_page
            return self._json(_envelope(json.dumps(body, indent=2)))
        return self._json({"jsonrpc": "2.0", "id": 1, "error": {"code": -32601}})


def _create_source(client) -> dict:
    response = client.post("/api/v1/sources", json={
        "source_type": "garmin_mcp", "name": "Garmin R4C1",
        "implementation": "Taxuspt/garmin_mcp",
        "config": {"endpoint": ENDPOINT},  # 与正式库一致：没有 tz_offset_min
    })
    assert response.status_code == 201, response.text
    return response.json()


def _set_profile_timezone(db, timezone_name: str) -> None:
    from app.models.user import UserProfile

    profile = db.query(UserProfile).filter(UserProfile.user_id == 1).one_or_none()
    if profile is None:
        profile = UserProfile(user_id=1)
        db.add(profile)
    profile.timezone = timezone_name
    db.commit()


def test_production_sync_without_source_tz_uses_profile_timezone(
    client, seeded_user, db, monkeypatch,
):
    """正式库现状（config 无 tz_offset_min）下，同步必须靠用户时区正常工作。"""
    from app.api.v1 import sources as sources_api

    created = _create_source(client)
    _set_profile_timezone(db, "Asia/Shanghai")
    transport = FakePagedTransport(
        {0: {"activities": [_activity(1, start="2026-11-18 07:30:00")], "has_more": False}}
    )
    monkeypatch.setattr(
        sources_api, "build_adapter",
        lambda ds: GarminMCPAdapter(
            endpoint=ENDPOINT, http=make_http(ENDPOINT, raw=transport),
            window_pad_days=R4_WINDOW_PAD_DAYS, max_activities=R4_MAX_ACTIVITIES,
            enforce_window=True, require_next_page=True,
        ),
    )

    response = client.post(f"/api/v1/sources/{created['id']}/sync", json={})

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["created"] == 1
    assert body["fetched"] == 1


def test_production_sync_invalid_profile_tz_without_source_offset_fails_closed(
    client, seeded_user, db, monkeypatch,
):
    """时区无效且数据源没有显式偏移 → 在发起请求前明确失败（不猜测）。"""
    from app.api.v1 import sources as sources_api

    created = _create_source(client)
    _set_profile_timezone(db, "Mars/Olympus")
    transport = FakePagedTransport({0: {"activities": [_activity(1)], "has_more": False}})
    monkeypatch.setattr(
        sources_api, "build_adapter",
        lambda ds: GarminMCPAdapter(endpoint=ENDPOINT,
                                    http=make_http(ENDPOINT, raw=transport),
                                    window_pad_days=R4_WINDOW_PAD_DAYS,
                                    max_activities=R4_MAX_ACTIVITIES,
                                    enforce_window=True, require_next_page=True),
    )

    response = client.post(f"/api/v1/sources/{created['id']}/sync", json={})

    assert response.status_code == 422
    assert "时区" in response.json()["message"]
    assert transport.cursor_requests == []  # 没有任何业务取数请求


def test_mixed_aware_and_naive_window_bounds_return_422_not_500(client, seeded_user, monkeypatch):
    """复核建议 #4：混用 aware/naive 的 since/until 必须 422，而不是比较时抛 TypeError。"""
    created = _create_source(client)
    response = client.post(f"/api/v1/sources/{created['id']}/sync", json={
        "since": "2026-11-23T00:00:00+08:00",
        "until": "2026-11-22T00:00:00",
    })

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
