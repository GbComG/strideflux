"""训练负荷（Edwards 5 区 TRIMP）口径与端点测试。

覆盖：逐采样积分（measured）、平均心率近似（approximate）、采样覆盖不足回退、
无心率不可计算、缺少心率基线、周桶与 ACWR、周环比/四周期变化、排除规则与
参数校验。精确结果与近似结果必须使用不同的 method/precision 标记。
"""

from datetime import datetime, timedelta

from app.models.activity import Activity, ActivityStream
from app.repository import users as users_repo

AS_OF = "2026-11-22T12:00:00+08:00"


def _profile(db, *, hr_max=190, hr_rest=50, hr_lthr=None, model="percent_max"):
    users_repo.upsert_profile(
        1,
        db,
        {
            "hr_max": hr_max,
            "hr_rest": hr_rest,
            "hr_lthr": hr_lthr,
            "hr_zone_model": model,
        },
    )
    db.commit()


def _activity(
    db,
    *,
    started_at=datetime(2026, 11, 20, 8, 0),
    duration=3600,
    avg_hr=155,
    user_id=1,
    kind="running",
    simulated=False,
    deleted=False,
):
    activity = Activity(
        user_id=user_id,
        activity_type=kind,
        distance_m=8000,
        duration_s=duration,
        started_at=started_at,
        avg_hr=avg_hr,
        is_simulated=simulated,
        deleted_at=started_at if deleted else None,
    )
    db.add(activity)
    db.flush()
    return activity


def _hr_stream(db, activity, *, bpm=155, start=0, end=None, step=10):
    end = activity.duration_s if end is None else end
    for offset in range(start, end + 1, step):
        db.add(
            ActivityStream(
                activity_id=activity.id,
                stream_type="hr",
                sample_index=offset // step,
                t_offset_s=offset,
                value=bpm,
            )
        )
    db.flush()


def _get(client, **params):
    query = {"range": "90d", "as_of": AS_OF, **params}
    response = client.get("/api/v1/analysis/training-load", params=query)
    assert response.status_code == 200, response.text
    return response.json()


def test_stream_integration_is_measured(client, db, seeded_user):
    _profile(db)
    activity = _activity(db, duration=3600, avg_hr=155)
    _hr_stream(db, activity, bpm=155)
    db.commit()

    body = _get(client)
    assert body["algorithm_version"] == "load-v1"
    assert body["load_model"]["id"] == "edwards_trimp_v1"
    assert body["load_model"]["units"] == "AU"
    # 旧值 percent_max 按 HRR 解释：hr_max=190、hr_rest=50 → 155 bpm 落在 Z3（148–162）
    assert body["zone_model"] == "karvonen"

    item = body["activities"][0]
    assert item["method"] == "stream_zone_trimp"
    assert item["precision"] == "measured"
    assert item["hr_source"] == "stream"
    assert item["load_au"] == 180.0  # 60 min × Z3 权重 3
    assert item["stream_coverage"] == 1.0
    assert item["max_zone"] == "Z3"

    assert body["summary"]["stream_measured_count"] == 1
    assert body["summary"]["avg_estimate_count"] == 0
    assert body["summary"]["total_load_au"] == 180.0
    assert body["summary"]["load_complete"] is True


def test_avg_hr_is_approximate_and_never_measured(client, db, seeded_user):
    _profile(db)
    _activity(db, duration=3600, avg_hr=155)
    db.commit()

    body = _get(client)
    item = body["activities"][0]
    assert item["method"] == "avg_hr_zone_trimp"
    assert item["precision"] == "approximate"
    assert item["hr_source"] == "avg_hr"
    assert item["stream_coverage"] is None
    assert item["load_au"] == 180.0
    assert "AVG_HR_APPROXIMATION" in item["reason_codes"]
    assert body["summary"]["stream_measured_count"] == 0
    assert body["summary"]["avg_estimate_count"] == 1


def test_low_stream_coverage_falls_back_with_reason(client, db, seeded_user):
    _profile(db)
    activity = _activity(db, duration=3600, avg_hr=155)
    _hr_stream(db, activity, bpm=155, start=0, end=600)
    db.commit()

    body = _get(client)
    item = body["activities"][0]
    assert item["method"] == "avg_hr_zone_trimp"
    assert item["precision"] == "approximate"
    assert item["stream_coverage"] < 0.8
    assert "STREAM_COVERAGE_LOW" in item["reason_codes"]
    assert "AVG_HR_APPROXIMATION" in item["reason_codes"]


def test_stream_gap_is_not_bridged(client, db, seeded_user):
    _profile(db)
    activity = _activity(db, duration=3600, avg_hr=155)
    # 0–600 连续，600 之后出现 300 s 空洞，再补到 3600；空洞不得线性填补。
    _hr_stream(db, activity, bpm=150, start=0, end=600)
    _hr_stream(db, activity, bpm=150, start=900, end=3600)
    db.commit()

    body = _get(client)
    item = body["activities"][0]
    assert item["method"] == "stream_zone_trimp"
    assert item["precision"] == "measured"
    assert item["stream_coverage"] < 1
    # 3300 s 有效积分 × Z3（150 bpm）权重 3 = 165 AU；300 s 空洞不得线性填补成 180。
    assert item["load_au"] == 165.0


def test_invalid_hr_samples_do_not_count_as_coverage(client, db, seeded_user):
    _profile(db)
    activity = _activity(db, duration=3600, avg_hr=155)
    # 前 1200 s 有效 155 bpm，其余采样为 0（无效）：覆盖率只算有效信号。
    _hr_stream(db, activity, bpm=155, start=0, end=1200)
    _hr_stream(db, activity, bpm=0, start=1260, end=3600)
    db.commit()

    body = _get(client)
    item = body["activities"][0]
    # 前 1200 s 有效 155 bpm，下一样本（1260 s）为 0，最后一段有效区间算到 1260 s。
    assert item["stream_coverage"] == 0.35
    assert item["method"] == "avg_hr_zone_trimp"
    assert item["precision"] == "approximate"
    assert "STREAM_COVERAGE_LOW" in item["reason_codes"]
    assert item["load_au"] == 180.0


def test_missing_heart_rate_is_uncomputable_not_zero(client, db, seeded_user):
    _profile(db)
    _activity(db, duration=3600, avg_hr=None)
    db.commit()

    body = _get(client)
    item = body["activities"][0]
    assert item["load_au"] is None
    assert item["method"] is None
    assert item["precision"] is None
    assert "MISSING_HEART_RATE" in item["reason_codes"]
    assert body["summary"]["uncomputable_count"] == 1
    assert body["summary"]["total_load_au"] is None
    assert body["summary"]["load_complete"] is False
    assert body["weeks"][-1]["load_au"] is None


def test_missing_hr_baseline_makes_everything_uncomputable(client, db, seeded_user):
    _activity(db, duration=3600, avg_hr=155)
    db.commit()

    body = _get(client)
    assert body["summary"]["profile_ready"] is False
    assert body["summary"]["missing_reason"]
    assert body["summary"]["computable_count"] == 0
    assert body["summary"]["total_load_au"] is None
    assert body["activities"][0]["load_au"] is None
    assert "HR_BASELINE_MISSING" in body["activities"][0]["reason_codes"]


def test_week_buckets_and_acwr(client, db, seeded_user):
    _profile(db)
    # 8 个完整 ISO 周，每周一次 60 min Z3；最后完整周 2026-11-02 起。
    for week in range(8):
        monday = datetime(2026, 9, 14) + timedelta(weeks=week)
        activity = _activity(db, started_at=monday, duration=3600, avg_hr=155)
        _hr_stream(db, activity, bpm=155)
    db.commit()

    body = _get(client)
    week = next(
        item for item in body["weeks"] if item["week_start_local"] == "2026-11-02"
    )
    assert week["load_au"] == 180.0
    assert week["activity_count"] == 1
    assert week["measured_count"] == 1
    assert week["acute_7d_load_au"] == 180.0
    assert week["chronic_28d_load_au"] == 720.0
    assert week["chronic_weekly_avg_au"] == 180.0
    assert week["acwr"] == 1.0
    assert week["acwr_status"] == "within_reference"
    assert week["chronic_complete"] is True

    # 历史不足 28 天的早期周不得给出 ACWR。
    early = next(
        item for item in body["weeks"] if item["week_start_local"] == "2026-09-14"
    )
    assert early["acwr"] is None
    assert "INSUFFICIENT_HISTORY" in early["reason_codes"]


def test_change_metrics_use_complete_weeks(client, db, seeded_user):
    _profile(db)
    # 9 个完整周，负荷每周 +10%（时长 600..840 min 过大，用 60→66 min 等步进）。
    for week in range(9):
        monday = datetime(2026, 9, 14) + timedelta(weeks=week)
        duration = 3600 + week * 360
        activity = _activity(db, started_at=monday, duration=duration, avg_hr=155)
        _hr_stream(db, activity, bpm=155)
    db.commit()

    body = _get(client)
    assert body["change"]["reference_week_start_local"] is not None
    assert body["change"]["week_over_week_pct"] is not None
    assert body["change"]["four_week_block_pct"] is not None


def test_week_with_only_uncomputable_activity_is_null_not_zero(client, db, seeded_user):
    _profile(db)
    _activity(db, started_at=datetime(2026, 11, 16, 8, 0), duration=3600, avg_hr=None)
    db.commit()

    body = _get(client)
    week = next(
        item for item in body["weeks"] if item["week_start_local"] == "2026-11-16"
    )
    assert week["activity_count"] == 1
    assert week["uncomputable_count"] == 1
    assert week["load_au"] is None
    assert "PARTIAL_LOAD_COVERAGE" in week["reason_codes"]

    # 完全没有活动的周是真实的 0，不是缺失。
    empty = next(
        item for item in body["weeks"] if item["week_start_local"] == "2026-11-09"
    )
    assert empty["activity_count"] == 0
    assert empty["load_au"] == 0.0


def test_exclusions_simulated_soft_deleted_other_user_non_running(
    client, db, seeded_user, second_user
):
    _profile(db)
    _activity(db, simulated=True)
    _activity(db, deleted=True)
    _activity(db, user_id=second_user.id)
    _activity(db, kind="cycling")
    _activity(db, started_at=datetime(2026, 11, 19, 8, 0))
    db.commit()

    body = _get(client)
    assert body["summary"]["activity_count"] == 1
    assert body["activities"][0]["activity_type"] == "running"
    assert body["activities"][0]["load_au"] == 180.0
    assert body["includes_simulated"] is False


def test_range_validation_and_empty_database(client, db, seeded_user):
    _profile(db)
    bad = client.get(
        "/api/v1/analysis/training-load", params={"range": "bogus", "as_of": AS_OF}
    )
    assert bad.status_code == 422, bad.text

    body = _get(client)
    assert body["summary"]["activity_count"] == 0
    assert body["summary"]["total_load_au"] == 0.0
    assert body["weeks"]
    assert body["activities"] == []
