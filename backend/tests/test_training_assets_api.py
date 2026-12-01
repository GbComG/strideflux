"""训练资产 API 与「确认生效」语义测试。"""

from __future__ import annotations

import json

import pytest

from app.services.training_assets import TrainingAssets


def test_confirm_creates_new_version_and_keeps_draft(tmp_path):
    assets = TrainingAssets(tmp_path / "training")
    draft = assets.save_plan_version("p1", {"weeks": [{"week": 1}]}, reason="模型草案")
    confirmed = assets.confirm_plan("p1", draft.version, effective_from="2026-12-01")

    assert confirmed.version == draft.version + 1
    assert confirmed.payload["confirmed_by_user"] is True
    assert confirmed.payload["effective_from"] == "2026-12-01"
    # 旧草稿原样保留，历史可追溯
    old = json.loads(draft.path_json.read_text(encoding="utf-8"))
    assert old["confirmed_by_user"] is False
    assert old["reason"] == "模型草案"


def test_confirm_requires_effective_date(tmp_path):
    assets = TrainingAssets(tmp_path / "training")
    assets.save_plan_version("p2", {"weeks": []}, reason="draft")
    with pytest.raises(Exception):
        assets.confirm_plan("p2", 1, effective_from="")


@pytest.fixture()
def training_root(tmp_path, monkeypatch):
    import app.api.v1.training_assets as router_module

    monkeypatch.setattr(router_module, "resolve_data_root", lambda: tmp_path)
    assets = TrainingAssets(tmp_path / "training")
    assets.save_plan_version("p9", {"weeks": [{"week": 1, "sessions": []}]}, reason="模型草案")
    assets.append_log("周日 16km", day=__import__("datetime").date(2026, 11, 29))
    return tmp_path


def test_asset_endpoints(client, seeded_user, training_root):
    snapshot = client.get("/api/v1/training/assets")
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()["plans"][0]["plan_id"] == "p9"

    plan = client.get("/api/v1/training/plans/p9")
    assert plan.status_code == 200
    assert plan.json()["confirmed_by_user"] is False

    log = client.get("/api/v1/training/logs/2026-11")
    assert log.status_code == 200 and "16km" in log.json()["markdown"]

    missing = client.get("/api/v1/training/plans/nope")
    assert missing.status_code == 404


def test_confirm_endpoint_marks_confirmed(client, seeded_user, training_root):
    response = client.post("/api/v1/training/plans/p9/confirm",
                           json={"version": 1, "effective_from": "2026-12-01"})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["confirmed_by_user"] is True
    assert body["version"] == 2

    latest = client.get("/api/v1/training/plans/p9").json()
    assert latest["version"] == 2
    assert latest["confirmed_by_user"] is True and latest["effective_from"] == "2026-12-01"


def test_confirm_endpoint_rejects_unknown_version(client, seeded_user, training_root):
    response = client.post("/api/v1/training/plans/p9/confirm",
                           json={"version": 9, "effective_from": "2026-12-01"})
    assert response.status_code in (404, 422)
