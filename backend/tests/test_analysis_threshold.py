"""乳酸阈值（LTHR）相关分析与数据边界测试。

覆盖：缺少/越界 LTHR、用户录入来源、逐采样 measured、均心 approximate、
采样覆盖不足回退、缺心率不可计算、LTHR 高于 HRmax 警告、过滤规则、
阈值配速/设备估计/实验室数据的固定不可用状态。
"""

from datetime import datetime, timedelta

from app.models.activity import Activity, ActivityStream
from app.repository import users as users_repo

AS_OF = "2026-11-22T12:00:00+08:00"


def _profile(db, *, lthr=170, hr_max=190, hr_rest=50, model="lthr"):
    users_repo.upsert_profile(
        1,
        db,
        {"hr_lthr": lthr, "hr_max": hr_max, "hr_rest": hr_rest, "hr_zone_model": model},
    )
    db.commit()


def _activity(
    db,
    *,
    started_at=datetime(2026, 11, 20, 8, 0),
    duration=3600,
    avg_hr=160,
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


def _hr_stream(db, activity, *, bpm=160, start=0, end=None, step=10):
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
    response = client.get(
        "/api/v1/analysis/threshold",
        params={"range": "90d", "as_of": AS_OF, **params},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_missing_lthr_is_explicitly_unavailable(client, db, seeded_user):
    _activity(db, avg_hr=160)
    db.commit()

    body = _get(client)
    assert body["lthr"]["available"] is False
    assert body["lthr"]["reason"] == "LTHR_NOT_CONFIGURED"
    assert body["lthr"]["is_lab_measured"] is False
    assert body["lthr"]["is_device_estimate"] is False
    assert body["bands"] == []
    assert body["summary"]["activity_count"] == 1
    assert body["summary"]["uncomputable_count"] == 1
    assert body["summary"]["confidence"] == "unknown"
    assert body["threshold_pace"]["available"] is False
    assert body["threshold_pace"]["reason"] == "THRESHOLD_PACE_NOT_STORED"
    assert body["device_estimate"]["available"] is False
    assert body["device_estimate"]["reason"] == "NO_VENDOR_LTHR_METRIC"
    assert body["lab_measurement"]["available"] is False
    assert body["lab_measurement"]["reason"] == "NO_LAB_DATA"


def test_configured_lthr_is_user_reported_not_lab(client, db, seeded_user):
    _profile(db, lthr=170)
    db.commit()

    body = _get(client)
    assert body["lthr"]["available"] is True
    assert body["lthr"]["bpm"] == 170
    assert body["lthr"]["source"] == "user_profile_manual"
    assert body["lthr"]["precision"] == "user_reported"
    assert body["lthr"]["is_lab_measured"] is False
    assert body["lthr"]["is_device_estimate"] is False
    assert "不是实验室测定" in body["lthr"]["note"]
    assert [band["id"] for band in body["bands"]] == ["lt_80", "80_90", "90_100", "ge_100"]
    assert body["bands"][2]["lower_bpm"] == 153  # 90% of 170


def test_stream_exposure_is_measured_and_separated(client, db, seeded_user):
    _profile(db, lthr=170)
    activity = _activity(db, duration=3600, avg_hr=160)
    _hr_stream(db, activity, bpm=160)  # 160/170 = 94.1% → 90–100%
    db.commit()

    body = _get(client)
    assert body["summary"]["measured_count"] == 1
    assert body["summary"]["approximate_count"] == 0
    assert body["summary"]["uncomputable_count"] == 0
    assert body["summary"]["measured_time_share"] == 1.0
    assert body["summary"]["measured_time_at_or_above_lthr_s"] == 3600.0
    assert body["summary"]["approximate_time_at_or_above_lthr_s"] == 0.0
    assert body["exposure"]["measured"]["seconds_by_band"]["90_100"] == 3600.0
    assert body["exposure"]["measured"]["total_seconds"] == 3600.0
    assert body["exposure"]["approximate"]["total_seconds"] == 0.0
    item = body["activities"][0]
    assert item["precision"] == "measured"
    assert item["max_band"] == "90_100"
    assert item["stream_coverage"] == 1.0


def test_avg_hr_is_approximate_and_never_measured(client, db, seeded_user):
    _profile(db, lthr=170)
    _activity(db, duration=3600, avg_hr=176)  # ≥100%
    db.commit()

    body = _get(client)
    assert body["summary"]["measured_count"] == 0
    assert body["summary"]["approximate_count"] == 1
    assert body["summary"]["measured_time_share"] == 0.0
    assert body["exposure"]["measured"]["total_seconds"] == 0.0
    assert body["exposure"]["approximate"]["seconds_by_band"]["ge_100"] == 3600.0
    assert body["summary"]["approximate_time_at_or_above_lthr_s"] == 3600.0
    item = body["activities"][0]
    assert item["precision"] == "approximate"
    assert item["max_band"] == "ge_100"
    assert "AVG_HR_APPROXIMATION" in item["reason_codes"]


def test_low_coverage_falls_back_with_reasons(client, db, seeded_user):
    _profile(db, lthr=170)
    activity = _activity(db, duration=3600, avg_hr=160)
    _hr_stream(db, activity, bpm=160, start=0, end=600)
    db.commit()

    body = _get(client)
    item = body["activities"][0]
    assert item["precision"] == "approximate"
    assert item["stream_coverage"] < 0.8
    assert "STREAM_COVERAGE_LOW" in item["reason_codes"]
    assert "AVG_HR_APPROXIMATION" in item["reason_codes"]
    assert body["summary"]["measured_count"] == 0


def test_missing_heart_rate_is_uncomputable(client, db, seeded_user):
    _profile(db, lthr=170)
    _activity(db, duration=3600, avg_hr=None)
    db.commit()

    body = _get(client)
    item = body["activities"][0]
    assert item["precision"] is None
    assert item["time_at_or_above_lthr_s"] == 0
    assert "MISSING_HEART_RATE" in item["reason_codes"]
    assert body["summary"]["uncomputable_count"] == 1
    assert body["summary"]["confidence"] == "unknown"


def test_lthr_above_hr_max_warns_but_is_not_relabelled(client, db, seeded_user):
    _profile(db, lthr=180, hr_max=160)
    db.commit()

    body = _get(client)
    assert body["lthr"]["available"] is True
    assert body["lthr"]["bpm"] == 180
    assert "LTHR_ABOVE_HR_MAX" in body["lthr"]["warnings"]
    assert body["lthr"]["is_lab_measured"] is False


def test_out_of_range_lthr_is_unavailable(client, db, seeded_user):
    _profile(db, lthr=0)
    db.commit()

    body = _get(client)
    assert body["lthr"]["available"] is False
    assert body["lthr"]["reason"] == "LTHR_OUT_OF_RANGE"
    assert body["lthr"]["bpm"] is None


def test_confidence_uses_measured_time_share(client, db, seeded_user):
    _profile(db, lthr=170)
    for index in range(3):
        activity = _activity(
            db, started_at=datetime(2026, 11, 18) + timedelta(days=index), duration=3600, avg_hr=160
        )
        _hr_stream(db, activity, bpm=160)
    _activity(db, started_at=datetime(2026, 11, 21, 8, 0), duration=600, avg_hr=160)
    db.commit()

    body = _get(client)
    assert body["summary"]["measured_count"] == 3
    assert body["summary"]["approximate_count"] == 1
    assert body["summary"]["measured_time_share"] > 0.9
    assert body["summary"]["confidence"] == "high"


def test_exclusions_simulated_soft_deleted_other_user_non_running(
    client, db, seeded_user, second_user
):
    _profile(db, lthr=170)
    _activity(db, simulated=True)
    _activity(db, deleted=True)
    _activity(db, user_id=second_user.id)
    _activity(db, kind="cycling")
    _activity(db, started_at=datetime(2026, 11, 19, 8, 0))
    db.commit()

    body = _get(client)
    assert body["summary"]["activity_count"] == 1
    assert body["activities"][0]["activity_type"] == "running"
    assert body["includes_simulated"] is False


def test_range_validation(client, db, seeded_user):
    _profile(db, lthr=170)
    bad = client.get(
        "/api/v1/analysis/threshold", params={"range": "bogus", "as_of": AS_OF}
    )
    assert bad.status_code == 422, bad.text
    body = _get(client)
    assert body["summary"]["activity_count"] == 0
    assert body["exposure"]["combined"]["total_seconds"] == 0.0
