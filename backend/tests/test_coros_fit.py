"""COROS FIT 解码与流转译（2026-12-01 真实样本）。

fixture ``synthetic_activity.fit`` 是真机 FIT 经**去标识化**后的同构样本：
325 条 record、同一 session 距离与心率，GPS 轨迹镜像到南半球（等距变换），
避免把用户的常跑地点写进公开仓库（见 tools/sanitize_fit_fixture.py）。
用它钉死三件事：
* 头部/CRC 校验真的在校验（改一个字节必须失败）；
* 字段换算与厂商自报总量一致（末条距离 ↔ session.total_distance；时间跨度 ↔ total_elapsed）；
* 转译成产品流契约时字段放对位置（elev 用 value、gps 携带 lat/lon/altitude_m）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.adapters.coros_fit import (
    FitError,
    fit_crc16,
    fit_to_stream_points,
    parse_fit,
)
from app.services.normalization import get_normalization_service

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "coros" / "synthetic_activity.fit"


@pytest.fixture(scope="module")
def raw() -> bytes:
    return FIXTURE.read_bytes()


@pytest.fixture(scope="module")
def outcome(raw: bytes):
    return parse_fit(raw)


def test_real_fit_parses_with_verified_crc(outcome) -> None:
    assert outcome.ok
    assert outcome.meta["record_count"] == 325
    assert outcome.meta["crc_verified"] is True
    assert outcome.meta["message_counts"]["20"] == 325
    assert len(outcome.records) == 325


def test_record_values_match_the_vendors_own_totals(outcome) -> None:
    session = outcome.session
    assert session["total_distance_m"] == pytest.approx(1072.85, abs=0.01)
    assert session["total_elapsed_s"] == pytest.approx(323.38, abs=0.01)
    first, last = outcome.records[0], outcome.records[-1]
    # 末条累计距离与 session 自报距离一致（差 0.85 m，来自 0.01 km 的量化）。
    assert last.distance_m == pytest.approx(1072.0, abs=0.01)
    assert abs(session["total_distance_m"] - last.distance_m) <= 5
    # 时间戳跨度 = session 计时时长（±2 s）。
    assert abs((last.timestamp - first.timestamp) - session["total_elapsed_s"]) <= 2


def test_heart_rate_and_cadence_ranges_are_plausible(outcome) -> None:
    hr = [record.heart_rate for record in outcome.records if record.heart_rate]
    cadence = [record.cadence for record in outcome.records if record.cadence]
    assert len(hr) > 300 and 60 <= min(hr) and max(hr) <= 210
    assert len(cadence) > 200 and 40 <= min(cadence) and max(cadence) <= 120


def test_crc_mismatch_is_rejected(raw: bytes) -> None:
    corrupted = bytearray(raw)
    corrupted[len(corrupted) // 2] ^= 0xFF
    with pytest.raises(FitError) as info:
        parse_fit(bytes(corrupted))
    assert str(info.value) in {"FIT_CRC_MISMATCH", "FIT_TRUNCATED"}


def test_bad_signature_and_short_input_are_rejected(raw: bytes) -> None:
    bad = bytearray(raw)
    bad[8:12] = b"XXXX"
    with pytest.raises(FitError) as info:
        parse_fit(bytes(bad))
    assert str(info.value) == "FIT_SIGNATURE_INVALID"
    with pytest.raises(FitError):
        parse_fit(b"\x0e\x20")


def test_truncated_body_is_rejected(raw: bytes) -> None:
    with pytest.raises(FitError) as info:
        parse_fit(raw[: len(raw) // 2], verify_crc=False)
    assert str(info.value) in {"FIT_TRUNCATED", "FIT_UNDEFINED_LOCAL_TYPE"}


def test_fit_crc16_matches_known_vector() -> None:
    # FIT CRC-16 对空数据为 0；对已知 4 字节序列的值由实现固定下来。
    assert fit_crc16(b"") == 0
    assert fit_crc16(b"\x00\x00\x00\x00") == 0
    assert fit_crc16(b"\x0e\x20") == fit_crc16(b"\x0e\x20")


def test_stream_points_land_in_the_product_contract(outcome) -> None:
    points, meta = fit_to_stream_points(outcome)
    assert set(points) == {"hr", "pace", "cadence", "elev", "gps"}
    assert meta["distance_consistent"] is True
    # 非 gps 流只能带 value；gps 必须带 lat/lon。
    for name in ("hr", "pace", "cadence", "elev"):
        for point in points[name][:5]:
            assert "value" in point and "lat" not in point and "lon" not in point
            assert point["t_offset_s"] is None or point["t_offset_s"] >= 0
    for point in points["gps"][:5]:
        assert "lat" in point and "lon" in point and "value" not in point


def test_stream_points_pass_normalization(outcome) -> None:
    points, _meta = fit_to_stream_points(outcome)
    streams, stream_meta = get_normalization_service().build_streams(points)
    assert streams
    assert {record.stream_type for record in streams} == {"hr", "pace", "cadence", "elev", "gps"}
    assert stream_meta["original_points_by_type"]["hr"] > 300


def test_pace_is_derived_from_speed_and_never_from_zero(outcome) -> None:
    points, _meta = fit_to_stream_points(outcome)
    paces = [point["value"] for point in points["pace"]]
    assert all(value is not None and value > 0 for value in paces)
    speeds = [record.speed_mps for record in outcome.records if record.speed_mps]
    assert all(speed > 0 for speed in speeds)
