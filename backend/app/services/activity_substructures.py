"""Lap / Streams 子结构持久化（P1-T08）。

职责边界：
- 只负责把 T06 已标准化的 ``LapRecord`` / ``StreamRecord`` 写入既有 ORM 表；
- 不创建第二套模型，不修改 ORM / 迁移 / schema；
- 不 commit：调用方（同步或手动导入）用 SAVEPOINT 包住本条记录，
  ``upsert_normalized`` 与子结构替换必须同生共死；
- ``None`` 与 ``[]`` 语义严格区分：``None`` = 本次未提供（保留旧数据），
  ``[]`` = 本次明确提供空数据（清空）。

替换策略：先校验 → 删除该活动旧行 → 批量插入新行。校验在删除之前完成，
因此非法输入不会先毁掉旧数据；插入失败时由外层 SAVEPOINT 回滚删除与插入。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from sqlalchemy import delete, insert
from sqlalchemy.orm import Session

from app.models.activity import Activity, ActivityLap, ActivityStream
from app.services.normalization import (
    MAX_STREAM_POINTS,
    STREAM_TYPES,
    LapRecord,
    NormalizationError,
    StreamRecord,
)


@dataclass(slots=True)
class SubstructureWriteResult:
    """一次子结构写入的计数，供调用方记录与测试断言。"""

    laps_written: int = 0
    streams_written: int = 0
    laps_cleared: bool = False
    streams_cleared: bool = False


def _finite(value: float | None, field_name: str) -> None:
    if value is not None and not math.isfinite(float(value)):
        raise NormalizationError(f"{field_name} 必须为有限数值", field_name=field_name)


def _validate_laps(laps: list[LapRecord]) -> None:
    if not isinstance(laps, list):
        raise NormalizationError("laps 必须是 LapRecord 列表", field_name="laps")
    expected = list(range(1, len(laps) + 1))
    actual = []
    for position, lap in enumerate(laps, start=1):
        if not isinstance(lap, LapRecord):
            raise NormalizationError(f"第 {position} 个 lap 类型非法", field_name="laps")
        actual.append(int(lap.lap_index))
        _finite(lap.distance_m, "distance_m")
        _finite(lap.avg_pace_s_per_km, "avg_pace_s_per_km")
        _finite(lap.elevation_gain_m, "elevation_gain_m")
        if lap.distance_m < 0 or lap.duration_s < 0:
            raise NormalizationError("lap 的距离 / 时长不能为负", field_name="laps")
    if actual != expected:
        raise NormalizationError(
            "lap_index 必须从 1 开始连续递增，且不得重复", field_name="lap_index"
        )
    if len(laps) > 32767:
        raise NormalizationError("lap 数量超过 SMALLINT 上限", field_name="laps")


def _validate_streams(streams: list[StreamRecord]) -> None:
    if not isinstance(streams, list):
        raise NormalizationError("streams 必须是 StreamRecord 列表", field_name="streams")
    # E：单活动总量硬上限，超限拒绝而不是静默截断。
    if len(streams) > MAX_STREAM_POINTS:
        raise NormalizationError(
            f"单活动 streams 点数 {len(streams)} 超过上限 {MAX_STREAM_POINTS}",
            field_name="streams",
        )
    seen: set[tuple[str, int]] = set()
    for position, point in enumerate(streams):
        if not isinstance(point, StreamRecord):
            raise NormalizationError(f"第 {position} 个 stream 类型非法", field_name="streams")
        if point.stream_type not in STREAM_TYPES:
            raise NormalizationError(
                f"不支持的 stream_type: {point.stream_type!r}", field_name="stream_type"
            )
        key = (point.stream_type, int(point.sample_index))
        if key in seen:
            raise NormalizationError(
                f"重复的 stream 采样点: {point.stream_type}#{point.sample_index}",
                field_name="sample_index",
            )
        seen.add(key)
        _finite(point.value, "value")
        _finite(point.lat, "lat")
        _finite(point.lon, "lon")
        _finite(point.altitude_m, "altitude_m")
        if point.stream_type == "gps":
            if point.lat is None or point.lon is None or point.value is not None:
                raise NormalizationError("gps 采样点必须提供 lat/lon 且不得携带 value", field_name="gps")
        else:
            if point.value is None:
                raise NormalizationError(f"{point.stream_type} 采样点必须提供 value", field_name="value")
            if point.lat is not None or point.lon is not None or point.altitude_m is not None:
                raise NormalizationError(
                    f"{point.stream_type} 采样点不应携带地理坐标字段", field_name="lat"
                )


def _lap_rows(activity_id: int, laps: list[LapRecord]) -> list[dict]:
    return [
        {
            "activity_id": activity_id,
            "lap_index": int(lap.lap_index),
            "distance_m": float(lap.distance_m),
            "duration_s": int(lap.duration_s),
            "avg_pace_s_per_km": None if lap.avg_pace_s_per_km is None else float(lap.avg_pace_s_per_km),
            "avg_hr": None if lap.avg_hr is None else int(lap.avg_hr),
            "max_hr": None if lap.max_hr is None else int(lap.max_hr),
            "elevation_gain_m": (
                None if lap.elevation_gain_m is None else float(lap.elevation_gain_m)
            ),
        }
        for lap in laps
    ]


def _stream_rows(activity_id: int, streams: list[StreamRecord]) -> list[dict]:
    return [
        {
            "activity_id": activity_id,
            "stream_type": point.stream_type,
            "sample_index": int(point.sample_index),
            "t_offset_s": None if point.t_offset_s is None else int(point.t_offset_s),
            "value": None if point.value is None else float(point.value),
            "lat": None if point.lat is None else float(point.lat),
            "lon": None if point.lon is None else float(point.lon),
            "altitude_m": None if point.altitude_m is None else float(point.altitude_m),
        }
        for point in streams
    ]


def _bulk_insert(db: Session, model: type, rows: list[dict]) -> None:
    """一次 executemany 批量插入，避免逐条 ORM add / commit（T08 性能要求）。"""
    if rows:
        db.execute(insert(model), rows)


def _delete_rows(db: Session, model: type, activity_id: int) -> None:
    db.execute(
        delete(model).where(model.activity_id == activity_id),
        execution_options={"synchronize_session": False},
    )


def persist_substructures(
    db: Session,
    activity: Activity | None,
    laps: list[LapRecord] | None,
    streams: list[StreamRecord] | None,
) -> SubstructureWriteResult:
    """把本次提供的 Lap / Streams 确定性替换进数据库。

    - ``laps is None``：不动 ``activity_laps``；``[]``：清空；
    - ``streams is None``：不动 ``activity_streams``；``[]``：清空；
    - 不 commit、不关闭 Session；异常由调用方 SAVEPOINT 回滚。
    """
    result = SubstructureWriteResult()
    if laps is None and streams is None:
        return result
    if activity is None or activity.id is None:
        raise ValueError("persist_substructures 需要已落库的 activity")

    # 先校验再删除：非法输入必须保证旧数据仍完整。
    if laps is not None:
        _validate_laps(laps)
    if streams is not None:
        _validate_streams(streams)

    if laps is not None:
        _delete_rows(db, ActivityLap, activity.id)
        _bulk_insert(db, ActivityLap, _lap_rows(activity.id, laps))
        result.laps_written = len(laps)
        result.laps_cleared = len(laps) == 0

    if streams is not None:
        _delete_rows(db, ActivityStream, activity.id)
        _bulk_insert(db, ActivityStream, _stream_rows(activity.id, streams))
        result.streams_written = len(streams)
        result.streams_cleared = len(streams) == 0

    db.flush()
    return result


__all__ = ["SubstructureWriteResult", "persist_substructures"]
