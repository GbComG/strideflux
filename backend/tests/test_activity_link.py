"""P1-T11 / A-23鈥揂-27 with only synthetic activities and isolated databases."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core.context import UserContext, get_user_context
from app.models.activity import Activity, ActivitySource
from app.models.metric import VendorMetric
from app.models.source import SyncEvent
from app.repository import sync as sync_repo
from app.repository.vendor_metrics import VendorMetricInput, upsert_vendor_metric
from app.services import training_metrics
from app.services.activity_substructures import persist_substructures
from app.services.normalization import LapRecord, StreamRecord
from app.services.sync import SyncRequest, SyncService
from app.tools.registry import get_tool_registry
from tests.test_phase1_arbitration import _FakeAdapter, _rec
from tests.test_t10_vendor_metrics import _status

CANDIDATES = "/api/v1/activities/link-candidates"
HISTORY = "/api/v1/activities/link-history"


def _sync(db, owner, source, rec):
    return SyncService().run_sync(
        owner.id, db, SyncRequest(data_source_id=source.id, trigger_type="manual"),
        adapter=_FakeAdapter([rec]),
    )


def _source(db, owner, source_type):
    source = sync_repo.create_data_source(
        owner.id, db, source_type=source_type, name=source_type, is_enabled=1,
        status="connected" if source_type == "coros_mcp" else "configured",
    )
    db.commit()
    return source


def _records(db, owner, *, second_kwargs=None, extra=False):
    garmin = _source(db, owner, "garmin_mcp")
    coros = _source(db, owner, "coros_mcp")
    a = _rec("garmin_mcp", "g1", distance=10000, duration=3600, title="Garmin")
    b = _rec("coros_mcp", "c1", distance=10050, duration=3620, title="COROS")
    b = replace(b, started_at=a.started_at + timedelta(seconds=30), **(second_kwargs or {}))
    for source, record in ((garmin, a), (coros, b)):
        assert _sync(db, owner, source, record).created == 1
    if extra:
        assert _sync(db, owner, coros, replace(b, source_record_id="c2")).created == 1
    return garmin, coros, a, b


def _action(client, pair, action, rev=0, primary=None):
    payload = {"duplicate_id": pair["duplicate"]["activity_id"], "action": action, "expected_revision": rev}
    if primary:
        payload["primary_source_id"] = primary
    target = pair["target"]["activity_id"]
    return client.post(f"/api/v1/activities/{target}/link-decisions", json=payload)


def _summary(client):
    response = client.get("/api/v1/analysis/summary", params={
        "range": "custom", "start": "2026-11-01T00:00:00Z", "end": "2026-11-02T00:00:00Z",
        "as_of": "2026-11-03T00:00:00Z",
    })
    assert response.status_code == 200, response.text
    body = response.json()
    return body["activity_count"], body["total_distance_m"]


def _count(db, model):
    return db.scalar(select(func.count()).select_from(model))


def _audit_count(db):
    return db.scalar(select(func.count()).select_from(SyncEvent).where(SyncEvent.event_type == "activity_link"))


def _laps(dist):
    return [LapRecord(lap_index=1, distance_m=dist, duration_s=300)]


def test_manual_strong_link_switch_unlink_restore_and_resync(client, db, seeded_user):
    garmin, coros, a, b = _records(db, seeded_user)
    training_metrics.persist_training_status(seeded_user.id, db, _status())
    assert upsert_vendor_metric(seeded_user.id, db, VendorMetricInput(
        source_type="coros_mcp", metric_code="fixture.load", granularity="daily",
        local_date=a.started_at.date(), value_num=54, data_source_id=coros.id,
    )).kind == "created"
    source_rows = db.scalars(select(ActivitySource).order_by(ActivitySource.id)).all()
    for index, src in enumerate(source_rows, 1):
        src.raw_payload = {"original_fixture": src.source_type}
        child = db.get(Activity, src.activity_id)
        gps = [StreamRecord(stream_type="gps", sample_index=1, lat=30 + index, lon=120)]
        persist_substructures(db, child, _laps(100 * index), gps)
    db.commit()
    source_ids = [src.id for src in source_rows]
    metric_rows = db.execute(select(VendorMetric.source_type, VendorMetric.idem_key, VendorMetric.value_num)
                             .order_by(VendorMetric.id)).all()
    assert {row.source_type for row in metric_rows} == {"garmin_mcp", "coros_mcp"}
    metric_count = len(metric_rows)
    db.rollback()

    assert _summary(client) == (2, 20050)
    got = client.get(CANDIDATES).json()["items"]
    assert len(got) == 1
    pair = got[0]
    assert pair["confidence"] == 1
    assert pair["evidence"]["start_delta_s"] == 30
    proof = get_tool_registry().execute("activities_query", UserContext(seeded_user.id), {})
    assert proof.ok and proof.data["meta"]["possible_duplicate"] is True

    main_id = pair["target"]["activity_id"]
    duplicate_id = pair["duplicate"]["activity_id"]
    response = _action(client, pair, "confirm")
    assert response.status_code == 200, response.text
    link = response.json()
    assert link["state"] == "linked" and link["actor_user_id"] == seeded_user.id
    assert _action(client, pair, "confirm").json()["revision"] == link["revision"]
    assert _summary(client) == (1, 10000)
    assert client.get(f"/api/v1/activities/{duplicate_id}").status_code == 404
    db.rollback()
    assert _count(db, ActivitySource) == 2
    assert _count(db, VendorMetric) == metric_count
    assert _audit_count(db) == 1
    activity_count = _count(db, Activity)

    # Unchanged external keys hit the existing source links. Neither rerun prompts a new decision.
    assert _sync(db, seeded_user, garmin, a).skipped_duplicate == 1
    assert _sync(db, seeded_user, coros, b).skipped_duplicate == 1
    assert _count(db, Activity) == activity_count
    assert _audit_count(db) == 1

    edited = db.get(Activity, main_id)
    edited.avg_hr = 161
    edited.is_manual_edited = 1
    edited.manual_override_fields = ["avg_hr"]
    db.commit()

    # Update non-primary fields and substructures and confirm the visible projection stays Garmin.
    b = replace(b, distance_m=10080, avg_hr=155, laps=_laps(250))
    assert _sync(db, seeded_user, coros, b).updated == 1
    assert _summary(client) == (1, 10000)
    assert client.get(f"/api/v1/activities/{main_id}/laps").json()["items"][0]["distance_m"] == 100

    assert client.get(f"/api/v1/activities/{main_id}/streams").json()["points"][0]["lat"] == 31

    switched = _action(client, pair, "switch_primary", link["revision"], source_ids[1])
    assert switched.status_code == 200, switched.text
    after_switch = switched.json()
    assert after_switch["primary_source_id"] == source_ids[1]
    main = client.get(f"/api/v1/activities/{main_id}").json()
    assert main["distance_m"] == 10080 and main["avg_hr"] == 161
    assert client.get(f"/api/v1/activities/{main_id}/laps").json()["items"][0]["distance_m"] == 250
    assert client.get(f"/api/v1/activities/{main_id}/streams").json()["points"][0]["lat"] == 32
    assert _summary(client) == (1, 10080)

    unlinked = _action(client, pair, "unlink", after_switch["revision"])
    assert unlinked.status_code == 200, unlinked.text
    assert unlinked.json()["state"] == "unlinked"
    assert _summary(client) == (2, 20080)
    assert client.get(f"/api/v1/activities/{duplicate_id}/laps").json()["items"][0]["distance_m"] == 250
    assert client.get(f"/api/v1/activities/{main_id}/laps").json()["items"][0]["distance_m"] == 100
    assert client.get(f"/api/v1/activities/{main_id}/streams").json()["points"][0]["lat"] == 31
    assert client.get(f"/api/v1/activities/{duplicate_id}/streams").json()["points"][0]["lat"] == 32
    restored = _action(client, pair, "restore", unlinked.json()["revision"])
    assert restored.status_code == 200, restored.text
    assert _summary(client) == (1, 10000)
    db.rollback()
    assert _count(db, Activity) == activity_count
    assert _count(db, VendorMetric) == metric_count
    assert db.execute(select(VendorMetric.source_type, VendorMetric.idem_key, VendorMetric.value_num)
                      .order_by(VendorMetric.id)).all() == metric_rows
    assert _audit_count(db) == 4
    source_rows = db.scalars(select(ActivitySource).order_by(ActivitySource.id)).all()
    assert [source.id for source in source_rows] == source_ids
    assert [source.raw_payload for source in source_rows] == [
        {"original_fixture": "garmin_mcp"}, {"original_fixture": "coros_mcp"},
    ]
    assert sum(source.is_primary for source in source_rows) == 1
    history = client.get(HISTORY, params={"all_events": True}).json()["items"]
    assert [item["action"] for item in history] == ["restore", "unlink", "switch_primary", "confirm"]


@pytest.mark.parametrize("variant", ["other_time", "other_distance", "other_type", "other_duration"])
def test_matching_rejects_unrelated_runs_same_day(client, db, seeded_user, variant):
    kwargs = {
        "other_time": {},
        "other_distance": {"distance_m": 6000},
        "other_type": {"activity_type": "trail_running"},
        "other_duration": {"duration_s": 1500},
    }[variant]
    garmin, coros, a, b = _records(db, seeded_user, second_kwargs=kwargs)
    if variant == "other_time":
        assert _sync(db, seeded_user, coros, replace(b, started_at=a.started_at + timedelta(hours=3))).updated == 1
    assert client.get(CANDIDATES).json()["items"] == []
    assert _summary(client)[0] == 2


def test_ambiguous_conflict_rejection_and_user_isolation(client, db, seeded_user, second_user):
    _records(db, seeded_user, extra=True)
    pairs = client.get(CANDIDATES).json()["items"]
    assert len(pairs) == 2 and all(pair["ambiguous"] for pair in pairs)
    first, remaining = pairs
    rejected = _action(client, first, "reject")
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["state"] == "rejected" and _summary(client)[0] == 3
    assert _action(client, first, "reject").json()["revision"] == rejected.json()["revision"]
    assert _action(client, first, "confirm").status_code == 409
    target_id = remaining["target"]["activity_id"]
    original = client.app.dependency_overrides.copy()
    client.app.dependency_overrides[get_user_context] = lambda: UserContext(second_user.id)
    try:
        assert client.get(CANDIDATES).json()["items"] == []
        assert client.get(HISTORY).json()["items"] == []
        assert _action(client, remaining, "confirm").status_code == 404
        assert client.get(f"/api/v1/activities/{target_id}").status_code == 404
    finally:
        client.app.dependency_overrides.clear()
        client.app.dependency_overrides.update(original)
    assert _action(client, remaining, "confirm").status_code == 200
    assert _summary(client)[0] == 2


def test_conflicting_confirmation_is_rejected_after_first_link(client, db, seeded_user):
    _records(db, seeded_user, extra=True)
    one, two = client.get(CANDIDATES).json()["items"]
    assert _action(client, one, "confirm").status_code == 200
    assert _action(client, two, "confirm").status_code == 409
    assert client.get(CANDIDATES).json()["items"] == []
    db.rollback()
    assert _audit_count(db) == 1


def test_partial_fingerprint_can_be_reviewed_with_gps(client, db, seeded_user):
    _, coros, a, b = _records(db, seeded_user, second_kwargs={"distance_m": 10800})
    gps = [StreamRecord(stream_type="gps", sample_index=1, lat=31.1, lon=121.1)]
    assert _sync(db, seeded_user, coros, replace(b, started_at=a.started_at + timedelta(minutes=40), streams=gps)).updated == 1
    garmin = db.scalar(select(ActivitySource).where(ActivitySource.source_type == "garmin_mcp"))
    persist_substructures(db, db.get(Activity, garmin.activity_id), None, gps)
    db.commit()
    pair, = client.get(CANDIDATES).json()["items"]
    assert 0.5 <= pair["confidence"] <= 0.9 and pair["ambiguous"]
    assert pair["evidence"]["gps_start_delta_m"] == 0
    assert _action(client, pair, "confirm").status_code == 200


def test_simultaneous_same_confirmation_creates_one_audit(client, db, seeded_user):
    _records(db, seeded_user)
    pair, = client.get(CANDIDATES).json()["items"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(_action, client, pair, "confirm") for _ in range(2)]
        results = [future.result(timeout=15) for future in pending]
    assert [response.status_code for response in results] == [200, 200]
    assert results[0].json()["revision"] == results[1].json()["revision"]
    assert _audit_count(db) == 1
    assert _summary(client) == (1, 10000)
