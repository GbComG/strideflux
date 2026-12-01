"""训练资产文件层测试：路径安全、版本化、原子写、索引、回收站。"""

from __future__ import annotations

import json
from datetime import date

import pytest

from app.services.training_assets import AssetError, TrainingAssets, render_plan_markdown


def _session(day, kind, distance=None, intensity=None):
    data = {"day": day, "kind": kind, "hr_cap": 165}
    if distance is not None:
        data["distance_km"] = distance
    if intensity is not None:
        data["intensity"] = intensity
    return data


def valid_plan() -> dict:
    """满足 R9 全部规则的单周计划（周一休 / 周二质量 / 周五小量 / 周日长距离）。"""
    return {"week_type": "build", "weeks": [{"sessions": [
        _session("mon", "rest"),
        _session("tue", "quality", 6.4, "threshold"),
        _session("wed", "easy", 8.3, "easy"),
        _session("fri", "quality", 3.0, "steady"),
        _session("sat", "easy", 7.3, "easy"),
        _session("sun", "long", 12.0, "steady"),
    ]}]}


@pytest.fixture()
def assets(tmp_path):
    return TrainingAssets(tmp_path / "training")


def test_each_revision_creates_new_version_and_keeps_history(assets):
    first = assets.save_plan_version("p1", {"weeks": [{"week": 1, "sessions": []}]},
                                     reason="初版草案", diff_summary="-")
    second = assets.save_plan_version("p1", {"weeks": [{"week": 1, "sessions": [{"day": 2}]}]},
                                      reason="加大周二强度", diff_summary="第1周周二：轻松跑→节奏跑")

    assert (first.version, second.version) == (1, 2)
    assert first.path_json.exists() and second.path_json.exists()
    assert assets.read_plan("p1", 1)["reason"] == "初版草案"          # 旧版全文保留
    assert assets.read_plan("p1")["version"] == 2                    # 默认读最新
    index = json.loads((assets.plan_dir("p1") / "INDEX.json").read_text(encoding="utf-8"))
    assert index["latest"] == 2 and len(index["versions"]) == 2
    assert index["versions"][0]["confirmed_by_user"] is False


def test_markdown_is_generated_next_to_json(assets):
    saved = assets.save_plan_version("p2", {"weeks": []}, reason="r")
    text = saved.path_md.read_text(encoding="utf-8")
    assert "# 训练计划 p2 · v1" in text
    assert "用户已确认：否（草稿）" in text
    assert render_plan_markdown(saved.payload).startswith("# 训练计划 p2")


def test_path_traversal_and_bad_ids_rejected(assets):
    with pytest.raises(AssetError):
        assets.plan_dir("../escape")
    with pytest.raises(AssetError):
        assets.plan_dir("C:/windows")
    with pytest.raises(AssetError):
        assets._safe("plans/../../etc/passwd")
    with pytest.raises(AssetError):
        assets.save_plan_version("bad id!", {"a": 1}, reason="x")


def test_log_append_is_monthly_and_accumulates(assets):
    assets.append_log("周二 8×400m", day=date(2026, 11, 24))
    assets.append_log("周日 16km", day=date(2026, 11, 29))
    text = assets.read_log("2026-11")
    assert "8×400m" in text and "16km" in text
    assert text.count("## 2026-11-") == 2
    with pytest.raises(AssetError):
        assets.read_log("2026-13")


def test_review_and_body_metrics(assets):
    path = assets.save_review("weekly", "2026-W47", "# 周复盘\n\n- 跑量 43.34 km", {"volume_km": 43.34})
    assert path.exists()
    assert (path.parent / "2026-W47.json").exists()

    metrics = assets.save_body_metrics({"hr_max": 195, "hr_rest": 45})
    saved = json.loads(metrics.read_text(encoding="utf-8"))
    assert saved["hr_max"] == 195 and "updated_at" in saved
    merged = json.loads(assets.save_body_metrics({"hr_max": 196}).read_text(encoding="utf-8"))
    assert merged["hr_max"] == 196 and merged["hr_rest"] == 45     # 合并而不是覆盖

    with pytest.raises(AssetError):
        assets.save_review("hourly", "x", "y")


def test_delete_requires_confirm_and_moves_to_trash(assets):
    saved = assets.save_plan_version("p3", {"weeks": []}, reason="r")
    with pytest.raises(AssetError):
        assets.delete("plans/p3/v1.json")
    trashed = assets.delete("plans/p3/v1.json", confirm=True)
    assert trashed.exists() and trashed.parent.name == ".trash"
    assert not saved.path_json.exists()


def test_snapshot_lists_assets(assets):
    assets.save_plan_version("p4", {"weeks": []}, reason="r")
    assets.append_log("训练", day=date(2026, 11, 1))
    assets.save_review("cycle", "c1", "# 周期复盘")
    view = assets.snapshot()
    assert view["plans"][0]["plan_id"] == "p4"
    assert "2026-11.md" in view["logs"]
    assert view["reviews"]["cycle"] == ["c1"]
    assert view["body_metrics"] is False


def test_asset_tools_are_scoped_and_drafts_cannot_self_confirm(tmp_path):
    from app.core.context import UserContext
    from app.tools.registry import AGENT_READ_TOOLS, ToolRegistry
    from app.tools.training_asset_tools import DRAFT_SCOPE, READ_SCOPE, register_training_asset_tools

    registry = ToolRegistry(allowed_tools=AGENT_READ_TOOLS)
    register_training_asset_tools(registry, root=tmp_path / "training")
    listed = {tool["name"]: tool["permission_scope"] for tool in registry.list_tools()}

    assert listed["training_asset_index"] == READ_SCOPE
    assert listed["plan_read"] == READ_SCOPE
    assert listed["log_read"] == READ_SCOPE
    assert listed["log_append"] == DRAFT_SCOPE
    assert listed["plan_save_draft"] == DRAFT_SCOPE

    assert listed["plan_check"] == READ_SCOPE
    ctx = UserContext(user_id=1)

    # 未过 R9 自检的计划不能落盘
    rejected = registry.execute("plan_save_draft", ctx, plan_id="p0",
                                payload={"weeks": [{"sessions": [{"day": "mon", "kind": "easy",
                                                                  "distance_km": 5}]}]},
                                reason="故意违规")
    assert rejected.ok, rejected.error_code
    assert rejected.data["saved"] is False
    assert rejected.data["error_code"] == "PLAN_CHECK_FAILED"
    assert rejected.data["failed_checks"]

    draft = registry.execute("plan_save_draft", ctx, plan_id="p1",
                             payload=valid_plan(), reason="初版草案")
    assert draft.ok, draft.error_code
    assert draft.data["confirmed_by_user"] is False
    saved = json.loads((tmp_path / "training" / "plans" / "p1" / "v1.json").read_text(encoding="utf-8"))
    assert saved["confirmed_by_user"] is False          # 工具层不允许自我确认
    assert saved["reason"] == "初版草案"

    appended = registry.execute("log_append", ctx, text="周日 16km 长距离", day="2026-11-29")
    assert appended.ok
    log = (tmp_path / "training" / "logs" / "2026-11.md").read_text(encoding="utf-8")
    assert "周日 16km" in log
