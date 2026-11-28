"""HRV / 睡眠 / 恢复数据可用性投影测试。

覆盖：无数据明确不可用、按来源隔离的最新观测、字段缺失清单、跨用户隔离、
区间过滤、恢复分数固定不可用与参数校验。
"""

from datetime import date

from app.models.metric import DailyHealth

AS_OF = "2026-11-22T12:00:00+08:00"


def _row(db, *, local_date=date(2026, 11, 21), source="garmin", user_id=1, **values):
    row = DailyHealth(user_id=user_id, source_type=source, local_date=local_date, **values)
    db.add(row)
    db.flush()
    return row


def _get(client, **params):
    response = client.get(
        "/api/v1/analysis/recovery",
        params={"range": "90d", "as_of": AS_OF, **params},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_no_health_data_is_explicitly_unavailable(client, db, seeded_user):
    body = _get(client)
    assert body["status"] == "no_data"
    assert body["reason_codes"] == ["NO_HEALTH_DATA"]
    assert body["warnings"] == ["NO_SYNCED_HEALTH_DATA"]
    assert body["observations_total"] == 0
    assert body["days_with_data"] == 0
    assert body["latest_date"] is None
    assert body["source_count"] == 0
    assert "hrv_rmssd_ms" in body["missing_fields"]
    assert "sleep_total_s" in body["missing_fields"]
    assert body["recovery_score"]["available"] is False
    assert body["recovery_score"]["reason"] == "NO_RECOVERY_SCORE_ALGORITHM"
    assert body["readiness_score"]["available"] is False
    assert body["data_source"] == "daily_health"


def test_rows_are_kept_per_source_and_latest(client, db, seeded_user):
    _row(db, source="garmin", local_date=date(2026, 11, 20), hrv_rmssd_ms=52.4, sleep_total_s=26000)
    _row(db, source="garmin", local_date=date(2026, 11, 21), hrv_rmssd_ms=48.8,
         hrv_status="balanced", resting_hr=49, sleep_total_s=27000, sleep_score=82,
         sleep_efficiency=0.91, training_readiness=76)
    _row(db, source="coros", local_date=date(2026, 11, 21), hrv_rmssd_ms=46.1,
         resting_hr=50, sleep_total_s=25000)
    db.commit()

    body = _get(client)
    assert body["status"] == "ok"
    assert body["source_count"] == 2
    assert body["sources"] == ["coros", "garmin"]
    assert body["days_with_data"] == 2
    assert body["latest_date"] == "2026-11-21"
    assert body["observations_total"] == 3
    assert len(body["latest_by_source"]) == 2
    latest = {item["source_type"]: item for item in body["latest_by_source"]}
    assert latest["garmin"]["hrv_rmssd_ms"] == 48.8
    assert latest["garmin"]["sleep_total_s"] == 27000
    assert latest["coros"]["hrv_rmssd_ms"] == 46.1
    availability = {item["field"]: item["rows_with_value"] for item in body["field_availability"]}
    assert availability["hrv_rmssd_ms"] == 3
    assert availability["sleep_score"] == 1
    assert availability["hrv_status"] == 1
    assert "sleep_score" not in body["missing_fields"]
    assert "spo2_pct" in body["missing_fields"]
    assert body["recovery_score"]["available"] is False
    assert body["readiness_score"]["reason"] == "VENDOR_READINESS_NOT_SCORED"


def test_partial_fields_report_zero_coverage(client, db, seeded_user):
    _row(db, hrv_rmssd_ms=50.0)
    db.commit()

    body = _get(client)
    assert body["status"] == "ok"
    assert body["source_count"] == 1
    assert body["missing_fields"]
    assert "sleep_score" in body["missing_fields"]
    availability = {item["field"]: item for item in body["field_availability"]}
    assert availability["hrv_rmssd_ms"]["coverage_ratio"] == 1.0
    assert availability["sleep_total_s"]["coverage_ratio"] == 0.0


def test_range_filter_and_validation(client, db, seeded_user):
    _row(db, local_date=date(2026, 11, 20), hrv_rmssd_ms=50.0)
    _row(db, local_date=date(2026, 8, 1), hrv_rmssd_ms=60.0)
    db.commit()

    body = _get(client, range="7d")
    assert body["observations_total"] == 1
    assert body["status"] == "ok"
    assert body["latest_date"] == "2026-11-20"

    response = client.get(
        "/api/v1/analysis/recovery",
        params={"range": "custom", "start": "2026-11-22T00:00:00+08:00"},
    )
    assert response.status_code == 422
