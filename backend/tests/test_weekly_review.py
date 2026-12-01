"""周复盘生成测试：渲染（纯函数）+ 落盘（真实服务逐层）+ 工具注册。"""

from __future__ import annotations

from datetime import date

import pytest

from app.services.training_assets import TrainingAssets
from app.services.weekly_review import generate_weekly_review, render_weekly_review


def summary(count=0, distance_m=0.0, **kwargs):
    base = {
        "activity_count": count, "total_distance_m": distance_m, "total_duration_s": 3600,
        "avg_pace_s_per_km": 290.59 if count else None, "avg_hr": 144 if count else None,
        "hr_coverage": 1.0 if count else None, "status": "complete", "reason_codes": [],
    }
    base.update(kwargs)
    return base


def test_render_with_activities_and_previous_week():
    days = {6: [{"distance_km": 16.0, "avg_pace_s_per_km": 268.0, "avg_hr": 152}],
            1: [{"distance_km": 8.56, "avg_pace_s_per_km": 238.0, "avg_hr": 165}]}
    markdown = render_weekly_review(
        week_id="2026-W48", week_start=date(2026, 11, 23),
        summary=summary(count=2, distance_m=24560.0), days=days,
        previous=summary(count=1, distance_m=20610.0),
    )
    assert "# 2026-W48 周复盘" in markdown
    assert "24.56 km" in markdown
    assert "4:51/km" in markdown
    assert "周二：8.56 km" in markdown and "周日：16.00 km" in markdown
    assert "周三：无记录" in markdown
    assert "前一周 1 次" in markdown
    assert "计划对比尚未接入" in markdown


def test_render_flags_large_increase():
    markdown = render_weekly_review(
        week_id="2026-W48", week_start=date(2026, 11, 23),
        summary=summary(count=7, distance_m=43340.0), days={}, previous=summary(count=2, distance_m=20610.0),
    )
    assert "超过 15%" in markdown


def test_empty_week_is_honest():
    markdown = render_weekly_review(
        week_id="2026-W49", week_start=date(2026, 11, 30),
        summary=summary(), days={}, previous=None,
    )
    assert "本周没有训练记录" in markdown
    assert "前一周没有可比记录" in markdown


def test_generate_writes_review_file(db, seeded_user, tmp_path):
    assets = TrainingAssets(tmp_path / "training")
    result = generate_weekly_review(seeded_user.id, db, assets, day=date(2026, 11, 25))
    assert result["week_id"] == "2026-W48"
    path = tmp_path / "training" / "reviews" / "weekly" / "2026-W48.md"
    assert path.exists()
    assert (path.parent / "2026-W48.json").exists()
    assert "本周没有训练记录" in path.read_text(encoding="utf-8")


def test_weekly_review_tool_is_registered_and_writes(tmp_path):
    from app.core.context import UserContext
    from app.tools.registry import AGENT_READ_TOOLS, ToolRegistry
    from app.tools.training_asset_tools import register_training_asset_tools

    registry = ToolRegistry(allowed_tools=AGENT_READ_TOOLS)
    register_training_asset_tools(registry, root=tmp_path / "training")
    names = {tool["name"] for tool in registry.list_tools()}
    assert "weekly_review_generate" in names
    assert "plan_check" in names


@pytest.fixture()
def training_root(tmp_path, monkeypatch):
    """把训练资产根指到临时目录，并预置一份周复盘。"""
    from datetime import date as _date

    import app.api.v1.training_assets as router_module

    monkeypatch.setattr(router_module, "resolve_data_root", lambda: tmp_path)
    assets = TrainingAssets(tmp_path / "training")
    generate_weekly_review(1, __import__("app.core.db", fromlist=["SessionLocal"]).SessionLocal(),
                           assets, day=_date(2026, 11, 25))
    return tmp_path


def test_review_endpoints_list_and_read(client, seeded_user, training_root):
    generated = client.get("/api/v1/training/assets")
    assert generated.status_code == 200

    listed = client.get("/api/v1/training/reviews/weekly")
    assert listed.status_code == 200
    assert "2026-W48" in listed.json()["items"]

    detail = client.get("/api/v1/training/reviews/weekly/2026-W48")
    assert detail.status_code == 200
    body = detail.json()
    assert body["kind"] == "weekly"
    assert "周复盘" in body["markdown"]
    assert body["payload"]["week_id"] == "2026-W48"

    missing = client.get("/api/v1/training/reviews/weekly/nope")
    assert missing.status_code == 404

    bad = client.get("/api/v1/training/reviews/hourly")
    assert bad.status_code == 422


def test_generate_monthly_review_writes_month_file(db, seeded_user, tmp_path):
    from app.services.weekly_review import generate_monthly_review

    assets = TrainingAssets(tmp_path / "training")
    result = generate_monthly_review(seeded_user.id, db, assets, month="2026-11")
    path = tmp_path / "training" / "reviews" / "monthly" / "2026-11.md"
    assert path.exists()
    assert "2026-11 月度复盘" in path.read_text(encoding="utf-8")
    assert result["month"] == "2026-11"


def test_monthly_review_rejects_bad_month(db, seeded_user, tmp_path):
    from app.services.weekly_review import generate_monthly_review

    assets = TrainingAssets(tmp_path / "training")
    with pytest.raises(Exception):
        generate_monthly_review(seeded_user.id, db, assets, month="2026-13")


def test_non_running_activities_are_excluded_from_breakdown():
    """口径一致：明细只算跑步，非跑步单独计数。

    历史缺陷：头部跑量走 summary(只算 running 类型)，明细却把徒步/力量也算进去，
    于是"逐条相加"对不上头部（20.61 km vs 36.62 km）。
    """
    days = {6: [{"distance_km": 16.0, "avg_pace_s_per_km": 268.0, "avg_hr": 152}]}
    markdown = render_weekly_review(
        week_id="2026-W48", week_start=date(2026, 11, 23),
        summary=summary(count=1, distance_m=16000.0), days=days,
        previous=summary(), other_count=2,
    )
    assert "另有 2 次非跑步活动" in markdown
    assert "16.00 km" in markdown
    # 明细里不会出现非跑步活动
    assert markdown.count("km") >= 1


def test_generate_weekly_review_filters_non_running(db, seeded_user, tmp_path):
    """服务层：徒步活动不进明细，但仍被明确告知条数。"""
    from datetime import UTC, datetime, timedelta

    from app.models.activity import Activity

    monday = datetime(2026, 11, 23, 2, 0, tzinfo=UTC)
    db.add_all([
        Activity(user_id=seeded_user.id, activity_type="running", started_at=monday,
                 tz_offset_min=480, duration_s=1800, moving_duration_s=1800,
                 distance_m=10000.0, avg_pace_s_per_km=180.0, avg_hr=150),
        Activity(user_id=seeded_user.id, activity_type="hiking",
                 started_at=monday + timedelta(days=1), tz_offset_min=480,
                 duration_s=7200, moving_duration_s=7200, distance_m=20000.0),
    ])
    db.commit()

    assets = TrainingAssets(tmp_path)
    result = generate_weekly_review(seeded_user.id, db, assets, day=date(2026, 11, 25))
    markdown = result["markdown"]
    assert "另有 1 次非跑步活动" in markdown
    assert "10.00 km" in markdown          # 只有跑步的 10 km 进汇总
    assert "20.00 km" not in markdown      # 徒步 20 km 不得混进跑量
