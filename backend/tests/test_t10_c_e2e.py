"""T10-C：Sources 手动同步入口的 Fake 端到端验收（无真实 MCP / 无正式库）。"""

from __future__ import annotations

from datetime import date, datetime

import app.api.v1.sources as sources_api
from app.adapters.garmin import GarminMCPAdapter
from app.adapters.garmin_mcp_client import make_http
from app.models.user import UserProfile
from app.services import sync as sync_module
from tests.test_garmin_adapter import ENDPOINT, TZ, FakeGarminTransport, _activity
from tests.test_t10_sync_service import FakeT10Transport, _trend_payload


def _create(client) -> dict:
    response = client.post("/api/v1/sources", json={
        "source_type": "garmin_mcp",
        "name": "Garmin",
        "implementation": "Taxuspt/garmin_mcp",
        "config": {"endpoint": ENDPOINT, "tz_offset_min": TZ},
    })
    assert response.status_code == 201, response.text
    return response.json()


def _patch_adapter(monkeypatch, trend: FakeT10Transport) -> None:
    monkeypatch.setattr(
        sources_api, "build_adapter",
        lambda ds: GarminMCPAdapter(
            endpoint=ENDPOINT,
            http=make_http(ENDPOINT, raw=FakeGarminTransport([[_activity(1)]])),
            t10_http=make_http(ENDPOINT, raw=trend),
            tz_offset_min=TZ,
            t10_enabled=True,
        ),
    )


def _set_timezone(db, tz: str = "Asia/Shanghai") -> None:
    profile = db.query(UserProfile).filter(UserProfile.user_id == 1).one_or_none()
    if profile is None:
        profile = UserProfile(user_id=1)
        db.add(profile)
    profile.timezone = tz
    db.commit()


def test_manual_sync_from_api_returns_activity_and_training_result(
    client, seeded_user, db, monkeypatch,
):
    # Match the Fake transport's fixed Shanghai business day regardless of the host clock.
    monkeypatch.setattr(sync_module, "_utcnow", lambda: datetime(2026, 11, 23, 8, 0))
    created = _create(client)
    _set_timezone(db)
    _patch_adapter(monkeypatch, FakeT10Transport(_trend_payload()))

    response = client.post(f"/api/v1/sources/{created['id']}/sync", json={})

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["created"] == 1
    metrics = body["training_metrics"]
    assert metrics["status"] == "succeeded"
    assert metrics["window_days"] == 28
    window_start = date.fromisoformat(metrics["start_date"])
    window_end = date.fromisoformat(metrics["end_date"])
    assert (window_end - window_start).days == 27

    load = client.get("/api/v1/training-metrics/load", params={
        "start_date": "2026-10-27", "end_date": "2026-11-23",
    }).json()
    assert load["status"] == "ok"
    assert load["days"][0]["acute_load"] == 433
    assert load["days"][0]["chronic_load"] == 584

    status = client.get("/api/v1/training-metrics/status",
                        params={"date": "2026-11-23"}).json()
    assert status["status"] == "ok"
    assert status["value"]["raw_status_name"] == "MAINTAINING_6"

    jobs = client.get(f"/api/v1/sources/{created['id']}/sync-jobs").json()
    assert jobs["items"][0]["training_metrics"]["status"] == "succeeded"


def test_manual_sync_is_partial_when_training_fetch_fails(
    client, seeded_user, db, monkeypatch,
):
    created = _create(client)
    _set_timezone(db)
    _patch_adapter(monkeypatch, FakeT10Transport(_trend_payload(), status=500))

    response = client.post(f"/api/v1/sources/{created['id']}/sync", json={})

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "partial"
    assert body["created"] == 1
    assert body["training_metrics"]["status"] == "failed"
    assert body["training_metrics"]["error_code"] == "HTTP_500"


def test_manual_sync_default_window_uses_profile_timezone(
    client, seeded_user, db, monkeypatch,
):
    created = _create(client)
    _set_timezone(db, "Asia/Shanghai")
    _patch_adapter(monkeypatch, FakeT10Transport(_trend_payload()))
    # UTC 11/23 16:30 已是上海 11/24 00:30，窗口必须按本地业务日结束。
    monkeypatch.setattr(sync_module, "_utcnow", lambda: datetime(2026, 11, 23, 16, 30))

    body = client.post(f"/api/v1/sources/{created['id']}/sync", json={}).json()

    assert body["training_metrics"]["end_date"] == "2026-11-24"
    assert body["training_metrics"]["start_date"] == "2026-10-28"


def test_invalid_profile_timezone_fails_training_only_not_activity(
    client, seeded_user, db, monkeypatch,
):
    created = _create(client)
    _set_timezone(db, "Mars/Olympus")
    _patch_adapter(monkeypatch, FakeT10Transport(_trend_payload()))

    response = client.post(f"/api/v1/sources/{created['id']}/sync", json={})

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "partial"
    assert body["created"] == 1
    assert body["training_metrics"]["status"] == "failed"
    assert "时区" in body["training_metrics"]["error_message"]


def test_manual_sync_with_explicit_since_still_uses_supported_window(
    client, seeded_user, db, monkeypatch,
):
    created = _create(client)
    _set_timezone(db)
    _patch_adapter(monkeypatch, FakeT10Transport(_trend_payload()))

    response = client.post(f"/api/v1/sources/{created['id']}/sync", json={
        "since": "2026-10-01T00:00:00", "until": "2026-11-23T23:59:59",
    })

    assert response.status_code == 202, response.text
    body = response.json()
    metrics = body["training_metrics"]
    assert metrics["end_date"] == "2026-11-23"
    assert metrics["start_date"] == "2026-10-27"
    assert (datetime.fromisoformat(metrics["end_date"])
            - datetime.fromisoformat(metrics["start_date"])).days == 27
    assert metrics["window_days"] == 28
