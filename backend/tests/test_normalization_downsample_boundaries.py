"""T06-FIX-01：降采样饱和边界回归（双入口、首尾保留、上限与确定性）。"""

from __future__ import annotations

import math

import pytest

from app.services.normalization import (
    MAX_STREAM_POINTS,
    NormalizationService,
    StreamRecord,
    downsample_streams,
)

# 名称 -> 各类型原始点数
CASES = [
    ("gps-400k", {"gps": 400_000}),
    ("gps-600k", {"gps": 600_000}),
    ("gps-800k", {"gps": 800_000}),
    ("gps200k-hr200k", {"gps": 200_000, "hr": 200_000}),
    ("gps399999-hr1", {"gps": 399_999, "hr": 1}),
    ("gps250k-hr150k", {"gps": 250_000, "hr": 150_000}),
]


def _records(stream_type: str, size: int) -> list[StreamRecord]:
    if stream_type == "gps":
        return [
            StreamRecord(stream_type="gps", sample_index=index,
                         lat=30.0 + index / 1e7, lon=104.0)
            for index in range(size)
        ]
    return [
        StreamRecord(stream_type=stream_type, sample_index=index,
                     value=100.0 + (index % 60))
        for index in range(size)
    ]


def _raw(stream_type: str, size: int) -> list[dict]:
    if stream_type == "gps":
        return [{"lat": 30.0 + index / 1e7, "lon": 104.0} for index in range(size)]
    return [{"value": 100.0 + (index % 60)} for index in range(size)]


def _assert_contract(kept, meta, specs: dict[str, int]) -> None:
    total = sum(specs.values())
    assert len(kept) == MAX_STREAM_POINTS
    assert meta["original_points"] == total
    assert meta["original_points_by_type"] == specs
    assert meta["sample_stride"] == max(1, math.ceil(total / MAX_STREAM_POINTS))

    by_type: dict[str, list[int]] = {}
    for point in kept:
        by_type.setdefault(point.stream_type, []).append(point.sample_index)

    assert set(by_type) == set(specs)
    for stream_type, size in specs.items():
        indices = by_type[stream_type]
        assert indices[0] == 0, f"{stream_type} 丢失首点"
        assert indices[-1] == size - 1, f"{stream_type} 丢失末点"
        assert indices == sorted(indices)
        assert len(set(indices)) == len(indices)
        assert all(0 <= index <= size - 1 for index in indices)


@pytest.mark.parametrize("name,specs", CASES, ids=[case[0] for case in CASES])
def test_downsample_streams_keeps_all_endpoints(name, specs):
    streams: list[StreamRecord] = []
    for stream_type, size in specs.items():
        streams.extend(_records(stream_type, size))

    kept, meta = downsample_streams(streams)
    _assert_contract(kept, meta, specs)

    again, meta_again = downsample_streams(streams)
    assert meta_again == meta
    assert [(p.stream_type, p.sample_index) for p in again] == [
        (p.stream_type, p.sample_index) for p in kept
    ]


@pytest.mark.parametrize("name,specs", CASES, ids=[case[0] for case in CASES])
def test_build_streams_entry_keeps_all_endpoints(name, specs):
    service = NormalizationService()
    raw = {stream_type: _raw(stream_type, size) for stream_type, size in specs.items()}

    streams, meta = service.build_streams(raw)
    _assert_contract(streams, meta, specs)
    signature = [(p.stream_type, p.sample_index) for p in streams]
    del streams

    streams_again, meta_again = service.build_streams(raw)
    assert meta_again == meta
    assert [(p.stream_type, p.sample_index) for p in streams_again] == signature


def test_400k_boundary_previously_lost_tail_now_keeps_it():
    """回归锚点：旧实现 400k 会删掉末尾 399_999，这里必须保留。"""
    kept, meta = downsample_streams(_records("gps", 400_000))
    assert len(kept) == MAX_STREAM_POINTS
    assert kept[0].sample_index == 0
    assert kept[-1].sample_index == 399_999
    assert meta["original_points"] == 400_000
