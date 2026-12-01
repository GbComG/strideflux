"""训练规则引擎：每条规则可独立断言，阈值与证据必须显式。"""
from __future__ import annotations

from datetime import datetime

import pytest

from app.models.activity import Activity
from app.services import training_rules as rules


def summary(count=0, distance=0.0, **kwargs):
    base = {"activity_count": count, "total_distance_m": distance,
            "status": "complete", "hr_coverage": 1.0, "partial_period": False}
    base.update(kwargs)
    return base


def ctx(current=None, previous=None, longest=0.0, trend=()):
    return {"current": current or summary(), "previous": previous or summary(),
            "longest_distance_m": longest, "trend": list(trend)}


def by_id(finding):
    return finding.rule_id if finding else None


def test_insufficient_data_wins_and_says_nothing_else():
    out = rules._rule_insufficient(ctx(current=summary(count=2)))
    assert by_id(out) == "INSUFFICIENT_DATA"
    assert out.severity == "info" and out.confidence == "low"
    assert out.evidence["threshold"] == rules.MIN_ACTIVITIES_FOR_TREND


def test_volume_jump_needs_baseline_and_threshold():
    assert rules._rule_volume_jump(ctx(summary(8, 40000), summary(6, 20000))) is not None
    # 基期为 0 不给百分比，也不触发
    assert rules._rule_volume_jump(ctx(summary(8, 40000), summary(0, 0))) is None
    # 增幅未达阈值
    assert rules._rule_volume_jump(ctx(summary(8, 20000), summary(6, 19000))) is None


def test_volume_jump_wording_is_not_injury_claim():
    finding = rules._rule_volume_jump(ctx(summary(8, 40000), summary(6, 20000)))
    text = finding.recommendation
    assert "不是伤病判断" in text
    assert "%" in text


def test_volume_drop_flags_partial_period():
    finding = rules._rule_volume_drop(
        ctx(summary(3, 10000, partial_period=True), summary(5, 30000)))
    assert by_id(finding) == "WEEKLY_VOLUME_DROP"
    assert finding.evidence["current_partial"] is True
    assert "数据没同步完整" in finding.recommendation


def test_long_run_share_rule():
    assert rules._rule_long_run_share(ctx(summary(5, 40000), longest=6000.0)) is not None
    assert rules._rule_long_run_share(ctx(summary(5, 40000), longest=16000.0)) is None


def test_distance_trend_rule_ignores_insufficient_bands():
    trend = [
        {"distance_category": "5k_10k", "label": "5–10 km", "status": "insufficient_data",
         "trend": {"percent": None}, "sample": {"latest": 1, "previous": 0}},
        {"distance_category": "10k_half", "label": "10 km–半马", "status": "ok",
         "trend": {"percent": -5.0}, "sample": {"latest": 3, "previous": 3}},
    ]
    finding = rules._rule_distance_trend(ctx(trend=trend))
    assert by_id(finding) == "DISTANCE_TREND_SLOWER"
    assert finding.evidence["bands"][0]["distance_category"] == "10k_half"


def test_rules_are_versioned_and_declare_inputs():
    assert rules.RULESET_VERSION
    for rule in rules.RULES:
        meta = rule.as_dict()
        assert meta["rule_id"] and meta["rule_version"] == rules.RULESET_VERSION
        assert meta["data_requirements"]


def test_evaluate_rules_end_to_end(db, seeded_user):
    """真实库：两周各 3 次，本周明显加量 → 应命中加量规则；快照可追溯。"""
    rows = [
        ("2026-11-16 01:00:00", 8000.0), ("2026-11-18 01:00:00", 8000.0),
        ("2026-11-21 01:00:00", 8000.0),
        ("2026-11-23 01:00:00", 15000.0), ("2026-11-25 01:00:00", 15000.0),
        ("2026-11-27 01:00:00", 15000.0), ("2026-11-28 01:00:00", 15000.0),
    ]
    for started, distance in rows:
        db.add(Activity(user_id=seeded_user.id, activity_type="running",
                        started_at=datetime.fromisoformat(started), tz_offset_min=480,
                        distance_m=distance, duration_s=distance / 3,
                        moving_duration_s=distance / 3, avg_pace_s_per_km=300.0, avg_hr=150))
    db.commit()

    out = rules.evaluate_rules(
        seeded_user.id, db,
        start="2026-11-23T00:00:00+08:00", end="2026-11-29T23:59:59+08:00",
        previous_start="2026-11-16T00:00:00+08:00", previous_end="2026-11-22T23:59:59+08:00",
        months=2,
    )
    ids = [finding["rule_id"] for finding in out["findings"]]
    assert "WEEKLY_VOLUME_JUMP" in ids
    assert "INSUFFICIENT_DATA" not in ids        # 本周 4 次，达到下限
    assert out["inputs"]["total_distance_m"] == pytest.approx(60000.0)
    assert out["ruleset_version"] == rules.RULESET_VERSION
    for finding in out["findings"]:
        assert finding["rule_version"] == rules.RULESET_VERSION
        assert finding["evidence"]
