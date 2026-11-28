"""COROS 单条真实活动离线闭环：样本映射、双圈分组、入库与 API 回读。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from app.adapters.base import PageResult
from app.adapters.coros import CorosMCPAdapter, NormalizeOutcome
from app.adapters.coros_contract import FieldMap, LapFieldMap, UnitPolicy
from app.models.activity import Activity, ActivityLap, ActivitySource
from app.repository import sync as sync_repo
from app.services.sync import SyncRequest, SyncService

FIXTURE = Path(__file__).parent / "fixtures" / "coros_480563699665371841.json"

#: 本轮由负责人提供的真实活动摘要键；单位来自该样本与 COROS 工具约定。
SAMPLE_FIELD_MAP = FieldMap(
    sport_type="sportType",
    label_id="labelId",
    started_at="startTimestamp",
    duration="workoutTime",
    distance="distance",
    avg_hr="avgHeartRate",
    max_hr="maxHeartRate",
    avg_pace="avgPace",
    sport_name="sportTypeName",
    avg_cadence="avgCadence",
    avg_power="avgPower",
    avg_stride="avgStrideLength",
    training_load="trainingLoad",
    status="VERIFIED",
    evidence="负责人提供：2026-09-24 Track Run，labelId=480563699665371841",
)

SAMPLE_UNIT_POLICY = UnitPolicy(
    distance_unit="km",
    duration_unit="s",
    timestamp_unit="s",
    tz_offset_min=480,
    avg_hr_trusted=True,
    status="VERIFIED",
    evidence="负责人提供的摘要：4.00 km / 14:27 / 3:37 per km / 169 bpm / 182 spm / 275 W / 1.52 m",
)

SAMPLE_LAP_MAP = LapFieldMap(
    distance="distance",
    duration="duration",
    cumulative_time="cumulativeTime",
    avg_pace="avgPace",
    avg_power="avgPower",
    avg_hr="avgHeartRate",
    max_hr="maxHeartRate",
    avg_cadence="avgCadence",
    ground_contact_time="groundContactTime",
    avg_stride="avgStrideLength",
    vertical_oscillation="verticalOscillation",
)


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class SampleAdapter(CorosMCPAdapter):
    """只提供本轮单个离线样本，不触发任何真实 MCP 调用。"""

    def __init__(self, *, summary: dict | None = None, lap_groups: dict | None = None) -> None:
        super().__init__(
            field_map=SAMPLE_FIELD_MAP,
            policy=SAMPLE_UNIT_POLICY,
            lap_field_map=SAMPLE_LAP_MAP,
        )
        data = _fixture()
        self.summary = dict(summary or data["summary"])
        self.lap_groups = dict(lap_groups if lap_groups is not None else data["lapGroups"])

    def fetch_page(self, cfg, cursor, since, until):  # noqa: ANN001
        return PageResult(
            records=[dict(self.summary)],
            next_cursor=None,
            has_more=False,
            server_meta={"truncated": False, "limit": 200},
        )

    def normalize_records(self, records):  # noqa: ANN001
        normalized = [
            self.normalize_activity(raw, lap_groups=self.lap_groups)
            for raw in records
        ]
        return NormalizeOutcome(ok=True, records=normalized)

    def enrich_activities(self, records):  # noqa: ANN001
        return {}


@pytest.fixture()
def data_source(db, seeded_user):
    return sync_repo.create_data_source(
        seeded_user.id, db, source_type="coros_mcp", name="COROS", is_enabled=1, status="connected"
    )


def _sync(db, user_id, data_source, adapter: SampleAdapter) -> object:
    return SyncService().run_sync(
        user_id,
        db,
        SyncRequest(
            data_source_id=data_source.id,
            trigger_type="manual",
            since=datetime(2026, 9, 23, tzinfo=UTC),
            until=datetime(2026, 9, 25, tzinfo=UTC),
            include_training_metrics=False,
        ),
        adapter=adapter,
    )


def test_real_sample_summary_normalization_units_and_metrics() -> None:
    adapter = SampleAdapter()
    record = adapter.normalize_activity(adapter.summary, lap_groups=adapter.lap_groups)

    assert record.source_record_id == "480563699665371841:103"
    assert record.activity_type == "running"
    assert record.started_at == datetime(2026, 9, 23, 16, 0)
    assert record.tz_offset_min == 480
    assert record.duration_s == 867
    assert record.distance_m == 4000.0
    assert record.avg_pace_s_per_km == 217.0
    assert record.avg_hr == 169
    assert record.max_hr is None
    assert record.title == "Track Run"
    assert record.avg_cadence_spm == 182
    assert record.avg_power_w == 275.0
    assert record.avg_stride_m == 1.52
    assert record.training_load == 83.0
    assert record.source_payload["summary"]["labelId"] == "480563699665371841"


def test_two_lap_groups_stay_separate_and_do_not_become_fourteen() -> None:
    adapter = SampleAdapter()
    record = adapter.normalize_activity(adapter.summary, lap_groups=adapter.lap_groups)

    assert record.lap_group_primary == "1000m"
    assert record.lap_groups is not None
    assert set(record.lap_groups) == {"1000m", "400m"}
    assert len(record.lap_groups["1000m"]) == 4
    assert len(record.lap_groups["400m"]) == 10
    assert len(record.laps or []) == 4
    assert all(lap.distance_m == 1000 for lap in record.lap_groups["1000m"])
    assert all(lap.distance_m == 400 for lap in record.lap_groups["400m"])
    assert sum(lap.duration_s for lap in record.lap_groups["1000m"]) == 867
    assert sum(lap.duration_s for lap in record.lap_groups["400m"]) == 867
    # 主分组只允许是 4 个 1km；10 个 400m 仍是独立分组，不在通用 laps 中串成 14 圈。
    assert sum(lap.duration_s for lap in record.laps or []) == 867

    one_km = record.lap_groups["1000m"][1]
    assert one_km.avg_pace_s_per_km == 217
    assert one_km.avg_hr == 169
    assert record.lap_group_extras["1000m"][1]["avg_power_w"] == 275
    assert record.lap_group_extras["1000m"][1]["avg_cadence_spm"] == 182
    assert record.lap_group_extras["1000m"][1]["ground_contact_time_ms"] == 218
    assert record.lap_group_extras["1000m"][1]["avg_stride_m"] == 1.52
    assert record.lap_group_extras["1000m"][1]["vertical_oscillation_mm"] == 65


def test_missing_and_zero_values_are_not_measurements() -> None:
    data = _fixture()
    summary = dict(data["summary"])
    summary["avgCadence"] = 0
    summary.pop("avgPower")
    summary["avgStrideLength"] = None
    summary["trainingLoad"] = 0
    summary["avgHeartRate"] = 0
    adapter = SampleAdapter(summary=summary, lap_groups={"1000m": data["lapGroups"]["1000m"]})
    record = adapter.normalize_activity(summary, lap_groups={"1000m": data["lapGroups"]["1000m"]})

    assert record.avg_cadence_spm is None
    assert record.avg_power_w is None
    assert record.avg_stride_m is None
    assert record.training_load is None
    assert record.avg_hr is None
    assert "avg_cadence=0 视为未知，不当作有效测量" in record.warnings
    assert "avg_hr=0 视为未知，不当作有效测量" in record.warnings
    assert "avg_power" not in (record.raw_extras.get("coros_metrics") or {})

    # 圈数据缺失只丢该类分组，摘要仍完整标准化。
    assert record.duration_s == 867 and record.distance_m == 4000
    assert record.laps is not None and len(record.laps) == 4


def test_lap_group_with_zero_values_keeps_unknown_fields_null() -> None:
    data = _fixture()
    groups = {"400m": [dict(data["lapGroups"]["400m"][0])]}
    groups["400m"][0]["avgPower"] = 0
    groups["400m"][0].pop("avgHeartRate")
    groups["400m"][0]["verticalOscillation"] = 0
    adapter = SampleAdapter()
    record = adapter.normalize_activity(adapter.summary, lap_groups=groups)

    lap = record.lap_groups["400m"][0]
    extra = record.lap_group_extras["400m"][0]
    assert lap.avg_hr is None
    assert extra.get("avg_power_w") is None
    assert extra.get("vertical_oscillation_mm") is None


def test_full_sample_sync_persists_and_repeat_is_idempotent(db, seeded_user, data_source) -> None:
    adapter = SampleAdapter()
    outcome = _sync(db, seeded_user.id, data_source, adapter)
    assert outcome.status == "succeeded"
    assert (outcome.created, outcome.skipped_duplicate) == (1, 0)

    db.expire_all()
    activity = db.execute(select(Activity)).scalar_one()
    source = db.execute(select(ActivitySource)).scalar_one()
    laps = db.execute(select(ActivityLap)).scalars().all()
    assert activity.distance_m == 4000 and activity.duration_s == 867
    assert activity.avg_hr == 169 and activity.avg_pace_s_per_km == 217
    assert activity.raw_extras["coros_metrics"] == {
        "avg_cadence_spm": 182,
        "avg_power_w": 275.0,
        "avg_stride_m": 1.52,
        "training_load": 83.0,
    }
    assert activity.raw_extras["lap_group_counts"] == {"1000m": 4, "400m": 10}
    assert len(activity.raw_extras["coros_lap_groups"]["400m"]) == 10
    assert source.source_record_id == "480563699665371841:103"
    assert source.raw_payload["summary"]["labelId"] == "480563699665371841"
    assert len(source.raw_payload["lapGroups"]["1000m"]) == 4
    assert len(source.raw_payload["lapGroups"]["400m"]) == 10
    assert len(source.raw_payload["_runnerdata"]["normalized_payload_hash"]) == 64
    assert len(laps) == 4       # 通用表只放主分组，400m 独立保存在来源专属 JSON
    assert all(lap.distance_m == 1000 for lap in laps)

    again = _sync(db, seeded_user.id, data_source, SampleAdapter())
    assert again.status == "succeeded"
    assert (again.created, again.updated, again.skipped_duplicate) == (0, 0, 1)
    db.expire_all()
    assert len(db.execute(select(Activity)).scalars().all()) == 1
    assert len(db.execute(select(ActivitySource)).scalars().all()) == 1


def test_missing_secondary_lap_group_keeps_full_activity_summary(db, seeded_user, data_source) -> None:
    data = _fixture()
    adapter = SampleAdapter(lap_groups={"1000m": data["lapGroups"]["1000m"]})
    outcome = _sync(db, seeded_user.id, data_source, adapter)
    assert outcome.status == "succeeded"
    assert outcome.created == 1

    db.expire_all()
    activity = db.execute(select(Activity)).scalar_one()
    laps = db.execute(select(ActivityLap)).scalars().all()
    assert activity.distance_m == 4000 and activity.duration_s == 867
    assert len(laps) == 4
    assert activity.raw_extras["lap_group_counts"] == {"1000m": 4}
    assert "400m" not in activity.raw_extras["coros_lap_groups"]


def test_api_returns_summary_and_two_lap_groups(client, db, seeded_user, data_source) -> None:
    _sync(db, seeded_user.id, data_source, SampleAdapter())
    db.expire_all()
    activity_id = db.execute(select(Activity.id)).scalar_one()

    detail = client.get(f"/api/v1/activities/{activity_id}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["distance_m"] == 4000
    assert body["duration_s"] == 867
    assert body["avg_pace_s_per_km"] == 217
    assert body["avg_hr"] == 169
    assert body["avg_cadence_spm"] == 182
    assert body["avg_power_w"] == 275.0
    assert body["avg_stride_m"] == 1.52
    assert body["training_load"] == 83.0
    assert body["training_load_source"] == "coros_mcp"
    assert body["sources"] == ["coros_mcp"]

    laps = client.get(f"/api/v1/activities/{activity_id}/laps")
    assert laps.status_code == 200, laps.text
    payload = laps.json()
    assert len(payload["items"]) == 4
    assert payload["primary_group"] == "1000m"
    assert payload["groups"]["1000m"]["lap_count"] == 4
    assert payload["groups"]["400m"]["lap_count"] == 10
    assert payload["groups"]["400m"]["items"][0]["distance_m"] == 400
    assert payload["groups"]["400m"]["items"][0]["avg_power_w"] == 255
    assert payload["groups"]["400m"]["items"][0]["avg_cadence_spm"] == 180
