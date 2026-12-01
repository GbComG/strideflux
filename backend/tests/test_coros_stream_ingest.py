"""COROS 运动流接入（配额感知、幂等、fail-closed）。

真实约束：FIT 下载计入厂商每日配额，因此不能挂在每次同步里无脑抓。
本模块只做"按上限抓一批缺流的活动"，并且：
* 已有任何流数据的活动直接跳过（重跑不重复消耗配额）；
* FIT 与库里活动距离差超过容差 → 拒绝写入（防止把别的活动挂错）；
* 单条失败只记账，不中断整批。

用产品自带的 `db` fixture（迁移好的 SQLite），不自己 create_all——
模型里有 MySQL 方言的 DDL，直接建表会失败。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from app.models import Activity, ActivitySource, ActivityStream, DataSource
from app.services.coros_stream_ingest import (
    DISTANCE_TOLERANCE_M,
    RUNNING_SPORTS,
    cadence_multiplier_for,
    ingest_streams,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "coros" / "synthetic_activity.fit"
REAL_DISTANCE_M = 1072.85


def _seed(db, user_id: int, *, distance_m: float = REAL_DISTANCE_M, count: int = 2) -> list[int]:
    if db.get(DataSource, 2) is None:
        db.add(DataSource(id=2, user_id=user_id, source_type="coros_mcp", name="COROS",
                          config_json={}))
        db.flush()
    ids = []
    for index in range(count):
        activity = Activity(user_id=user_id, activity_type="running",
                            started_at=datetime(2026, 11, index + 1, 8, 0, 0),
                            tz_offset_min=480, duration_s=323, distance_m=int(distance_m))
        db.add(activity)
        db.flush()
        db.add(ActivitySource(user_id=user_id, activity_id=activity.id, data_source_id=2,
                              source_type="coros_mcp",
                              source_record_id=f"48062618660769003{index}:103",
                              started_at=datetime(2026, 11, index + 1, 8, 0, 0)))
        ids.append(activity.id)
    db.commit()
    return ids


def test_ingests_streams_for_activities_without_any(db, seeded_user) -> None:
    ids = _seed(db, seeded_user.id)
    result = ingest_streams(db, seeded_user.id, limit=2,
                            fetch=lambda label, sport: FIXTURE.read_bytes())
    assert result.attempted == 2
    assert result.written == 2
    assert result.failures == []
    rows = db.query(ActivityStream).filter(ActivityStream.activity_id.in_(ids)).all()
    assert rows
    assert {row.stream_type for row in rows} == {"hr", "pace", "cadence", "elev", "gps"}


def test_second_run_skips_already_ingested_and_spends_nothing(db, seeded_user) -> None:
    _seed(db, seeded_user.id)
    first = ingest_streams(db, seeded_user.id, limit=5,
                           fetch=lambda label, sport: FIXTURE.read_bytes())
    assert first.written == 2
    calls: list[str] = []

    def counting_fetch(label: str, sport: int) -> bytes:
        calls.append(label)
        return FIXTURE.read_bytes()

    second = ingest_streams(db, seeded_user.id, limit=5, fetch=counting_fetch)
    assert second.attempted == 0
    assert second.written == 0
    assert calls == []  # 没有重复消耗配额


def test_limit_is_respected(db, seeded_user) -> None:
    _seed(db, seeded_user.id, count=3)
    result = ingest_streams(db, seeded_user.id, limit=1,
                            fetch=lambda label, sport: FIXTURE.read_bytes())
    assert result.attempted == 1
    assert result.written == 1


def test_distance_mismatch_is_rejected_without_writing(db, seeded_user) -> None:
    ids = _seed(db, seeded_user.id, distance_m=5000.0)
    result = ingest_streams(db, seeded_user.id, limit=1,
                            fetch=lambda label, sport: FIXTURE.read_bytes())
    assert result.written == 0
    assert result.failures and "FIT_DISTANCE_MISMATCH" in result.failures[0]["error"]
    assert db.query(ActivityStream).filter(ActivityStream.activity_id.in_(ids)).count() == 0


def test_corrupt_fit_is_recorded_not_raised(db, seeded_user) -> None:
    _seed(db, seeded_user.id)
    result = ingest_streams(db, seeded_user.id, limit=1,
                            fetch=lambda label, sport: b"not a fit file" * 4)
    assert result.written == 0
    assert result.failures[0]["kind"] == "fit"


def test_transport_error_does_not_abort_the_batch(db, seeded_user) -> None:
    _seed(db, seeded_user.id, count=2)
    seen: list[str] = []

    def flaky(label: str, sport: int) -> bytes:
        seen.append(label)
        if len(seen) == 1:
            raise OSError("proxy reset")
        return FIXTURE.read_bytes()

    result = ingest_streams(db, seeded_user.id, limit=2, fetch=flaky)
    assert result.attempted == 2
    assert result.written >= 1
    assert any(item["kind"] == "transport" for item in result.failures)


def test_tolerance_boundary_is_60_metres() -> None:
    assert DISTANCE_TOLERANCE_M == 60.0


def test_running_cadence_is_doubled_cycling_is_not() -> None:
    """FIT 的 cadence 对跑步是单腿步频：实测 87.9 → 详情卡 176 spm（≈2×）。"""
    assert RUNNING_SPORTS == {100, 101, 102, 103}
    for sport in (100, 101, 102, 103):
        assert cadence_multiplier_for(sport) == 2.0
    for sport in (200, 201, 300, 402):
        assert cadence_multiplier_for(sport) == 1.0


def test_ingested_cadence_matches_the_detail_card(db, seeded_user) -> None:
    _seed(db, seeded_user.id, count=1)
    result = ingest_streams(db, seeded_user.id, limit=1,
                            fetch=lambda label, sport: FIXTURE.read_bytes())
    assert result.written == 1
    assert result.items[0]["cadence_multiplier"] == 2.0
    rows = db.query(ActivityStream).filter(ActivityStream.stream_type == "cadence").all()
    assert rows
    mean = sum(float(row.value) for row in rows) / len(rows)
    # 原始 FIT 单腿步频约 86–88，翻倍后应落在 172–176（与详情卡的 176 spm 一致）
    assert 170.0 <= mean <= 180.0


def test_quota_signal_stops_the_batch_immediately(db, seeded_user) -> None:
    """配额触顶时不能把剩余活动全刷成失败，必须立刻停下留给下次。"""
    from app.adapters.base import AdapterError

    _seed(db, seeded_user.id, count=4)
    calls: list[str] = []

    def quota_fetch(label: str, sport: int) -> bytes:
        calls.append(label)
        raise AdapterError("FIT 下载次数已达今日上限", code="COROS_FIT_HTTP_429")

    result = ingest_streams(db, seeded_user.id, limit=4, fetch=quota_fetch)
    assert result.stopped_by_quota is True
    assert result.stop_reason and "429" in result.stop_reason
    assert len(calls) == 1          # 第一次触顶就停，不再继续打
    assert result.attempted == 1
    assert result.written == 0


def test_non_quota_transport_error_keeps_going(db, seeded_user) -> None:
    from app.adapters.base import AdapterError

    _seed(db, seeded_user.id, count=3)
    calls: list[str] = []

    def mixed(label: str, sport: int) -> bytes:
        calls.append(label)
        if len(calls) == 1:
            raise AdapterError("连接被重置", code="COROS_PROXY_UNAVAILABLE")
        return FIXTURE.read_bytes()

    result = ingest_streams(db, seeded_user.id, limit=3, fetch=mixed)
    assert result.stopped_by_quota is False
    assert result.attempted == 3
    assert result.written == 2


VENDOR_QUOTA_TEXT = ("You have reached the daily limit of 50 activity FIT files. "
                     "Please try again later.")


def _quota_envelope() -> bytes:
    import json
    return json.dumps({"jsonrpc": "2.0", "id": 3, "result": {
        "content": [{"type": "text", "text": VENDOR_QUOTA_TEXT}], "isError": True}}).encode()


def test_vendor_quota_text_is_classified_not_swallowed() -> None:
    """厂商配额拒绝是 HTTP 200 + isError:true + 纯文本。

    早前实现把它压成含义不明的 "Invalid COROS FIT envelope"，
    于是 `_looks_like_quota` 认不出来，批次继续按条重刷，把剩余活动全记成失败。
    """
    from app.adapters.coros_mcp_client import _fit_error_text
    from app.adapters.base import AdapterError

    body = __import__("json").loads(_quota_envelope())
    assert _fit_error_text(body["result"]) == VENDOR_QUOTA_TEXT

    # 直接验证分类逻辑：厂商文本 → 配额码
    from app.adapters import coros_mcp_client as client
    original = client._open_readonly_tool
    client._open_readonly_tool = lambda token, tool, *, production: (
        lambda arguments: (body, client.HttpMeta(status=200)))
    try:
        with pytest.raises(AdapterError) as exc:
            client.call_activity_fit_file("fake-token", "480626186607690033", 103)
    finally:
        client._open_readonly_tool = original
    assert exc.value.code == "COROS_FIT_QUOTA_EXHAUSTED"
    assert "daily limit" in str(exc.value)


def test_checkpoint_records_each_activity_and_pauses_on_quota(db, seeded_user) -> None:
    """每条活动单独落盘；配额暂停写入到期时间，下一次运行不再请求。"""
    from app.adapters.base import AdapterError
    from app.models import SyncJob
    from app.services.coros_stream_ingest import open_fit_job

    _seed(db, seeded_user.id, count=2)
    job = open_fit_job(db, seeded_user.id)
    db.commit()

    calls: list[str] = []

    def quota_fetch(label: str, sport: int) -> bytes:
        calls.append(label)
        raise AdapterError(f"COROS FIT 下载配额已用尽：{VENDOR_QUOTA_TEXT}",
                           code="COROS_FIT_QUOTA_EXHAUSTED")

    first = ingest_streams(db, seeded_user.id, limit=2, fetch=quota_fetch, job=job)
    assert first.stopped_by_quota is True
    assert len(calls) == 1

    state = db.get(SyncJob, job.id).checkpoint
    assert state["phase"] == "fit_streams"
    assert state["quota_paused_until"]
    assert "daily limit" in state["quota_message"]
    statuses = [item["status"] for item in state["items"].values()]
    assert statuses == ["quota_paused"]

    # 冷却未到期：直接返回暂停，不再产生任何请求
    again = ingest_streams(db, seeded_user.id, limit=2, fetch=quota_fetch, job=job)
    assert again.attempted == 0
    assert again.stopped_by_quota is True
    assert len(calls) == 1


def test_checkpoint_skips_persisted_items_on_resume(db, seeded_user) -> None:
    """续跑不会重下已入库的活动：检查点里的 persisted 直接跳过。"""
    from app.services.coros_stream_ingest import open_fit_job

    _seed(db, seeded_user.id, count=2)
    job = open_fit_job(db, seeded_user.id)
    db.commit()
    first = ingest_streams(db, seeded_user.id, limit=1,
                           fetch=lambda label, sport: FIXTURE.read_bytes(), job=job)
    assert first.written == 1
    persisted_key = first.items[0]["source_record_id"]
    assert job.checkpoint["items"][persisted_key]["status"] == "persisted"
    assert job.checkpoint["items"][persisted_key]["fit_sha256"]

    calls: list[str] = []

    def counting_fetch(label: str, sport: int) -> bytes:
        calls.append(label)
        return FIXTURE.read_bytes()

    # 把已入库活动的流删掉，模拟"库里没有但检查点是 persisted"的异常现场
    db.query(ActivityStream).delete()
    db.commit()
    second = ingest_streams(db, seeded_user.id, limit=5, fetch=counting_fetch, job=job)
    assert second.skipped_has_streams == 1
    assert second.attempted <= 1          # 已 persisted 的那条没有再下载


def test_open_fit_job_finds_checkpoint_behind_many_unfinished_jobs(db, seeded_user) -> None:
    """检查点不能被"更晚的一堆 partial 任务"挡住（2026-12-01 正式库实测）。

    正式库长期运行后 unfinished 任务会积累到几十上百条；按 limit(10) 查找时
    FIT 任务被挤出窗口，于是每次运行都新建任务、丢掉配额冷却与逐条状态。
    """
    from app.models import SyncJob
    from app.services.coros_stream_ingest import FIT_PHASE, open_fit_job

    if db.get(DataSource, 2) is None:
        db.add(DataSource(id=2, user_id=seeded_user.id, source_type="coros_mcp", name="COROS",
                          config_json={}))
        db.flush()
    fit = open_fit_job(db, seeded_user.id)
    fit.checkpoint = {**(fit.checkpoint or {}), "quota_paused_until": "2999-01-01T00:00:00+08:00"}
    db.commit()
    # 造 40 条更晚产生的 unfinished 任务
    for _ in range(40):
        db.add(SyncJob(user_id=seeded_user.id, data_source_id=2, trigger_type="manual",
                       status="partial", checkpoint={"phase": "persist"}))
    db.commit()
    again = open_fit_job(db, seeded_user.id)
    assert again.id == fit.id
    assert again.checkpoint[FIT_PHASE if FIT_PHASE in again.checkpoint else "phase"] == FIT_PHASE
    assert again.checkpoint["quota_paused_until"] == "2999-01-01T00:00:00+08:00"
