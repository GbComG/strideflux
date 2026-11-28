"""T10 Load / Status 只读 API 的正向/空/缺失/参数/冲突测试。"""

from __future__ import annotations

from datetime import date

from tests.test_t10_vendor_metrics import _point, _source, _status, _trend
from app.services import training_metrics


def _seed_trend(db, source, user_id: int = 1):
    return training_metrics.persist_training_load_trend(
        user_id, db, _trend([_point("2026-11-19"), _point("2026-11-20")]),
        data_source_id=source.id,
    )


def test_load_api_ok(client, db, seeded_user):
    source = _source(db)
    _seed_trend(db, source)
    db.commit()
    response = client.get(
        "/api/v1/training-metrics/load?start_date=2026-11-19&end_date=2026-11-20"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ok"
    assert len(body["days"]) == 2
    assert body["days"][0]["acute_load"] == 433.0
    assert body["days"][0]["units"]["acute_load"] is None
    assert body["days"][0]["units"]["acwr_percent"] == "pct"
    assert body["source_type"] == "garmin_mcp"
    assert "raw_ref" not in body["days"][0]


def test_load_api_empty_is_not_zero(client, db, seeded_user):
    _source(db)
    db.commit()
    response = client.get(
        "/api/v1/training-metrics/load?start_date=2026-11-19&end_date=2026-11-20"
    )
    assert response.status_code == 200
    assert response.json()["status"] == "empty"
    assert response.json()["days"] == []


def test_load_api_partial_reports_missing(client, db, seeded_user):
    source = _source(db)
    training_metrics.persist_training_load_trend(
        1, db, _trend([_point("2026-11-19", ctl=None, acwr=None)]),
        data_source_id=source.id,
    )
    db.commit()
    response = client.get(
        "/api/v1/training-metrics/load?start_date=2026-11-19&end_date=2026-11-19"
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "insufficient_data"
    assert body["days"][0]["chronic_load"] is None
    assert "garmin.training_load.chronic" in body["days"][0]["missing_fields"]


def test_load_api_rejects_reversed_and_over_90_days(client, seeded_user):
    reversed = client.get(
        "/api/v1/training-metrics/load?start_date=2026-11-20&end_date=2026-11-19"
    )
    assert reversed.status_code == 422
    assert reversed.json()["code"] == "VALIDATION_ERROR"

    too_wide = client.get(
        "/api/v1/training-metrics/load?start_date=2026-01-01&end_date=2026-04-02"
    )
    assert too_wide.status_code == 422
    assert too_wide.json()["code"] == "VALIDATION_ERROR"


def test_load_api_multiple_garmin_sources_conflict(client, db, seeded_user):
    _source(db)
    _source(db, name="Garmin 第二源")
    db.commit()
    response = client.get(
        "/api/v1/training-metrics/load?start_date=2026-11-19&end_date=2026-11-20"
    )
    assert response.status_code == 409
    assert response.json()["code"] == "CONFLICT"
    assert response.json()["detail"]["reason"] == "data_source_ambiguity"


def test_status_api_reads_trend_fields(client, db, seeded_user):
    source = _source(db)
    _seed_trend(db, source)
    db.commit()
    response = client.get("/api/v1/training-metrics/status?date=2026-11-20")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["value"]["raw_status_code"] == 4
    assert body["value"]["raw_status_name"] == "MAINTAINING_6"
    assert body["value"]["feedback"] == "MAINTAINING_6"


def test_status_api_empty(client, db, seeded_user):
    _source(db)
    db.commit()
    response = client.get("/api/v1/training-metrics/status?date=2026-11-20")
    assert response.status_code == 200
    assert response.json()["status"] == "empty"
    assert response.json()["value"] is None


def test_status_api_partial(client, db, seeded_user):
    source = _source(db)
    training_metrics.persist_training_status(
        1, db, _status(training_status_feedback=None), data_source_id=source.id
    )
    db.commit()
    response = client.get("/api/v1/training-metrics/status?date=2026-11-20")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "insufficient_data"
    assert "raw_status_name" in body["value"]["missing_fields"]


def test_load_api_90_day_boundary_is_allowed(client, seeded_user):
    response = client.get(
        "/api/v1/training-metrics/load?start_date=2026-01-01&end_date=2026-03-31"
    )
    assert response.status_code == 200
    assert response.json()["status"] == "empty"


def test_load_api_user_isolation(client, db, seeded_user, second_user):
    source = _source(db, user_id=2)
    _seed_trend(db, source, user_id=2)
    db.commit()
    response = client.get(
        "/api/v1/training-metrics/load?start_date=2026-11-19&end_date=2026-11-20"
    )
    assert response.status_code == 200
    assert response.json()["status"] == "empty"
    assert response.json()["days"] == []


def test_status_api_requires_date(client, seeded_user):
    response = client.get("/api/v1/training-metrics/status")
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
