"""T06：LapRecord / StreamRecord 标准化单测（纯内存，不触库）。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.services.normalization import (
    MAX_STREAM_POINTS,
    STREAM_TYPES,
    LapRecord,
    NormalizationError,
    NormalizationService,
    NormalizedRecord,
    RawRecord,
    StreamRecord,
    downsample_streams,
)
from app.services.sync_persist import source_payload_hash

BASE_ROW = {
    "date": "2026-11-01 07:30:00",
    "type": "跑步",
    "distance": "10.0",
    "duration": "50:00",
    "平均配速": "5:00",
    "平均心率": "150",
}


def _record(service: NormalizationService, **kwargs):
    return service.normalize(
        RawRecord(source_type="manual", source_record_id="t06", payload=BASE_ROW), **kwargs
    )


def _gps_point(index: int, *, with_offset: bool = True) -> dict:
    point = {"lat": 30.5 + index / 1e6, "lon": 104.0 + index / 1e6, "altitude_m": 500.0 + index / 100.0}
    if with_offset:
        point["t_offset_s"] = index
    return point


# ---------------------------------------------------------------------------
# 兼容性
# ---------------------------------------------------------------------------


def test_existing_record_unchanged_without_substructures():
    service = NormalizationService()
    record = _record(service)
    assert record.laps is None and record.streams is None
    assert record.distance_m == 10000.0
    assert record.duration_s == 3000
    assert record.avg_pace_s_per_km == 300.0
    assert "streams_meta" not in record.raw_extras


def test_legacy_constructor_keeps_new_fields_optional():
    """旧调用方按位置/关键字构造（不传 laps/streams）必须继续可用。"""
    record = NormalizedRecord(
        source_type="manual",
        source_record_id="x",
        activity_type="running",
        started_at=datetime(2026, 11, 1, tzinfo=UTC),
        tz_offset_min=0,
        duration_s=1,
        distance_m=1.0,
    )
    assert record.laps is None and record.streams is None


# ---------------------------------------------------------------------------
# Lap
# ---------------------------------------------------------------------------


def test_single_lap_index_starts_at_one():
    service = NormalizationService()
    record = _record(service, raw_laps=[{"distance_m": 1000, "duration_s": 300}])
    assert len(record.laps) == 1
    assert record.laps[0].lap_index == 1
    assert record.laps[0].avg_hr is None and record.laps[0].elevation_gain_m is None


def test_multiple_laps_index_is_continuous_from_one():
    service = NormalizationService()
    raw = [
        {"distance_m": 1000, "duration_s": 300, "avg_pace_s_per_km": 300, "avg_hr": 150, "max_hr": 160},
        {"distance_m": 1200, "duration_s": 340, "elevation_gain_m": 12.5},
        {"distance_m": 800, "duration_s": 240},
    ]
    record = _record(service, raw_laps=raw)
    assert [lap.lap_index for lap in record.laps] == [1, 2, 3]
    assert record.laps[1].elevation_gain_m == 12.5
    assert record.laps[2].avg_pace_s_per_km is None


def test_source_supplied_lap_index_is_ignored():
    service = NormalizationService()
    record = _record(
        service,
        raw_laps=[{"lap_index": 9, "distance_m": 500, "duration_s": 120}],
    )
    assert record.laps[0].lap_index == 1


def test_lap_requires_distance_and_duration():
    service = NormalizationService()
    with pytest.raises(NormalizationError) as exc:
        service.build_laps([{"duration_s": 120}])
    assert exc.value.field_name == "distance_m"
    with pytest.raises(NormalizationError) as exc2:
        service.build_laps([{"distance_m": 500}])
    assert exc2.value.field_name == "duration_s"


def test_lap_model_keeps_all_orm_columns():
    lap = LapRecord(
        lap_index=1,
        distance_m=1000.0,
        duration_s=300,
        avg_pace_s_per_km=300.0,
        avg_hr=150,
        max_hr=165,
        elevation_gain_m=8.0,
    )
    assert {f for f in lap.__dataclass_fields__} == {
        "lap_index",
        "distance_m",
        "duration_s",
        "avg_pace_s_per_km",
        "avg_hr",
        "max_hr",
        "elevation_gain_m",
    }


# ---------------------------------------------------------------------------
# Stream
# ---------------------------------------------------------------------------


def test_all_five_stream_types_accepted():
    service = NormalizationService()
    raw_streams = {
        "gps": [_gps_point(0), _gps_point(1)],
        "pace": [{"value": 300.0, "t_offset_s": 0}, {"value": 301.0, "t_offset_s": 1}],
        "hr": [{"value": 150}, {"value": 151}],
        "elev": [{"value": 500.0}, {"value": 501.0}],
        "cadence": [{"value": 178}, {"value": 179}],
    }
    record = _record(service, raw_streams=raw_streams)
    assert {p.stream_type for p in record.streams} == set(STREAM_TYPES)
    assert len(record.streams) == 10
    # 固定按类型顺序输出
    assert [p.stream_type for p in record.streams[:2]] == ["gps", "gps"]


def test_unknown_stream_type_rejected():
    service = NormalizationService()
    with pytest.raises(NormalizationError) as exc:
        service.build_streams({"power": [{"value": 250}]})
    assert exc.value.field_name == "stream_type"
    assert "power" in str(exc.value)


def test_gps_requires_coordinates_and_forbids_value():
    service = NormalizationService()
    with pytest.raises(NormalizationError):
        service.build_streams({"gps": [{"lat": 30.5}, {"lat": 30.6, "lon": 104.0}]})
    with pytest.raises(NormalizationError) as exc:
        service.build_streams({"gps": [{"lat": 30.5, "lon": 104.0, "value": 1.0}]})
    assert exc.value.field_name == "value"


def test_non_gps_requires_value_and_forbids_geo_fields():
    service = NormalizationService()
    with pytest.raises(NormalizationError):
        service.build_streams({"hr": [{"t_offset_s": 0}]})
    with pytest.raises(NormalizationError):
        service.build_streams({"hr": [{"value": 150, "lat": 30.5}]})


def test_sample_index_starts_at_zero_per_type():
    service = NormalizationService()
    record = _record(
        service,
        raw_streams={
            "hr": [{"value": 140 + i} for i in range(3)],
            "pace": [{"value": 300 + i} for i in range(4)],
        },
    )
    hr = [p.sample_index for p in record.streams if p.stream_type == "hr"]
    pace = [p.sample_index for p in record.streams if p.stream_type == "pace"]
    assert hr == [0, 1, 2]
    assert pace == [0, 1, 2, 3]


def test_missing_t_offset_is_not_fabricated():
    service = NormalizationService()
    record = _record(service, raw_streams={"hr": [{"value": 150}, {"value": 151, "t_offset_s": 5}]})
    assert record.streams[0].t_offset_s is None
    assert record.streams[1].t_offset_s == 5


# ---------------------------------------------------------------------------
# None vs []
# ---------------------------------------------------------------------------


def test_none_and_empty_list_are_distinguishable():
    service = NormalizationService()
    absent = _record(service)
    empty_laps = _record(service, raw_laps=[])
    empty_streams = _record(service, raw_streams={})

    assert absent.laps is None and absent.streams is None
    assert empty_laps.laps == [] and empty_laps.streams is None
    assert empty_streams.streams == [] and empty_streams.laps is None
    assert empty_streams.raw_extras["streams_meta"] == {
        "original_points": 0,
        "original_points_by_type": {},
        "sample_stride": 1,
    }


# ---------------------------------------------------------------------------
# 上限与降采样
# ---------------------------------------------------------------------------


def test_200k_points_are_kept_as_is():
    service = NormalizationService()
    points = [_gps_point(i, with_offset=False) for i in range(MAX_STREAM_POINTS)]
    streams, meta = service.build_streams({"gps": points})
    assert len(streams) == MAX_STREAM_POINTS
    assert meta["sample_stride"] == 1
    assert meta["original_points"] == MAX_STREAM_POINTS
    assert meta["original_points_by_type"] == {"gps": MAX_STREAM_POINTS}


def test_250k_points_downsampled_under_limit():
    service = NormalizationService()
    points = [_gps_point(i, with_offset=False) for i in range(250_000)]
    streams, meta = service.build_streams({"gps": points})
    # 新算法：端点先锁定，其余按内部点数比例分配，恰好用满 200k 预算。
    assert len(streams) == MAX_STREAM_POINTS
    assert meta["sample_stride"] == 2
    assert meta["original_points"] == 250_000
    assert meta["original_points_by_type"] == {"gps": 250_000}
    # 首尾都保留
    assert streams[0].sample_index == 0
    assert streams[-1].sample_index == 249_999
    # 只做筛选，不改原始序号；下标严格递增且不重复
    indices = [s.sample_index for s in streams]
    assert indices == sorted(indices)
    assert len(set(indices)) == len(indices)
    assert all(0 <= index <= 249_999 for index in indices)


def test_downsampling_is_deterministic():
    service = NormalizationService()
    points = [_gps_point(i, with_offset=False) for i in range(250_000)]
    first, meta_a = service.build_streams({"gps": list(points)})
    second, meta_b = service.build_streams({"gps": list(points)})
    assert meta_a == meta_b
    assert [(p.stream_type, p.sample_index, p.lat, p.lon) for p in first] == [
        (p.stream_type, p.sample_index, p.lat, p.lon) for p in second
    ]


def test_multi_type_total_is_capped_by_single_stride():
    service = NormalizationService()
    raw = {
        "hr": [{"value": 100 + (i % 60)} for i in range(120_000)],
        "pace": [{"value": 300.0 + (i % 50)} for i in range(120_000)],
        "gps": [_gps_point(i, with_offset=False) for i in range(20_000)],
    }
    streams, meta = service.build_streams(raw)
    assert len(streams) <= MAX_STREAM_POINTS
    assert meta["sample_stride"] == 2  # ceil(260000 / 200000)
    assert meta["original_points"] == 260_000
    assert meta["original_points_by_type"] == {"hr": 120_000, "pace": 120_000, "gps": 20_000}
    assert meta["original_points_by_type"] and sum(meta["original_points_by_type"].values()) == 260_000


def test_stream_limit_override_is_respected():
    points = [StreamRecord(stream_type="hr", sample_index=i, value=150.0) for i in range(10)]
    kept, meta = downsample_streams(points, limit=5)
    assert len(kept) <= 5
    assert meta["sample_stride"] == 2


# ---------------------------------------------------------------------------
# source_payload_hash 隔离
# ---------------------------------------------------------------------------


def test_source_payload_hash_ignores_substructures():
    service = NormalizationService()
    plain = _record(service)
    with_subs = _record(
        service,
        raw_laps=[{"distance_m": 1000, "duration_s": 300}, {"distance_m": 1000, "duration_s": 290}],
        raw_streams={"hr": [{"value": 150}, {"value": 152}], "gps": [_gps_point(0)]},
    )
    lots_of_streams = _record(
        service,
        raw_streams={"hr": [{"value": 100 + (i % 60)} for i in range(250_000)]},
    )

    assert source_payload_hash(plain) == source_payload_hash(with_subs)
    assert source_payload_hash(plain) == source_payload_hash(lots_of_streams)
    # 摘要本身相同，子结构不同
    assert plain.laps is None and len(with_subs.laps) == 2
    assert with_subs.raw_extras["streams_meta"]["original_points"] == 3
