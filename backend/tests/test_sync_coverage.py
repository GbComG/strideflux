"""同步覆盖语义：截断（没取全）绝不能推进水位。

背景（2026-11-30 审计，证据 `sync_jobs#31`）：Garmin MCP 契约里 `R4_MAX_ACTIVITIES=10`
是硬上限。窗口内活动超过 10 条时取数被截断，旧实现把它当成"详情小瑕疵"，
水位照推 → 被截断的活动再也不会被取回，属于**静默丢数据**。
"""
from __future__ import annotations

import pytest

from app.repository import sync as sync_repo
from app.services.sync import SyncService


@pytest.fixture()
def source(db, seeded_user):
    return sync_repo.create_data_source(
        seeded_user.id, db, source_type="garmin_mcp", name="Garmin MCP", is_enabled=1,
    )


@pytest.fixture()
def job(db, seeded_user, source):
    job = sync_repo.create_sync_job(
        seeded_user.id, db, data_source_id=source.id, trigger_type="manual",
    )
    job.requested_until = None
    job.checkpoint = {"window": {"mode": "auto", "until": "2026-11-30T02:19:24"}}
    db.flush()
    return job


def _stats(**overrides):
    base = {"created": 0, "updated": 0, "duplicate": 10, "skipped_invalid": 0,
            "failed_records": 0, "dedup_payload": 0, "truncated": False}
    base.update(overrides)
    return base


def test_truncated_sync_marks_stage_and_skips_watermark(job):
    SyncService._record_stage_checkpoint(None, job, status="partial", stats=_stats(truncated=True))
    checkpoint = job.checkpoint
    assert checkpoint["stages"]["activities"] == "truncated"
    assert checkpoint["coverage"]["truncated"] is True
    assert checkpoint["coverage"]["complete"] is False
    # 关键：不写水位
    assert "watermark" not in checkpoint


def test_complete_activities_with_detail_failure_still_advances(job):
    """详情/圈次失败不代表活动本体缺失：水位仍应推进，靠 details_pending 重试补详情。"""
    SyncService._record_stage_checkpoint(
        None, job, status="partial", stats=_stats(failed_records=2))
    assert job.checkpoint["stages"]["activities"] == "partial"
    assert job.checkpoint.get("details_pending") is True
    assert "watermark" not in job.checkpoint


def test_clean_dedup_only_sync_advances_watermark(job):
    SyncService._record_stage_checkpoint(None, job, status="partial", stats=_stats())
    assert job.checkpoint["stages"]["activities"] == "complete"
    assert job.checkpoint["coverage"]["complete"] is True
    assert job.checkpoint["watermark"].startswith("2026-11-30T02:19:24")


def test_watermark_uses_window_end_not_creation_time(db, seeded_user):
    """补历史会创建"很旧的窗口"：水位必须按窗口右端取最大，不能按创建时间。

    实测反例：补录 2024-12 / 2025-09 之后，按 created_at 取值把水位退回 2026-04，
    日常增量就会每天重跑 7 个月。
    """
    from datetime import datetime

    src = sync_repo.create_data_source(
        seeded_user.id, db, source_type="coros_mcp", name="C", is_enabled=1)
    old_window = sync_repo.create_sync_job(seeded_user.id, db, data_source_id=src.id,
                                           trigger_type="manual")
    old_window.requested_until = datetime(2024, 12, 31, 23, 59, 59)
    old_window.status = "succeeded"
    db.flush()
    fresh_window = sync_repo.create_sync_job(seeded_user.id, db, data_source_id=src.id,
                                             trigger_type="manual")
    fresh_window.requested_until = datetime(2026, 9, 30, 23, 59, 59)
    fresh_window.status = "partial"
    fresh_window.checkpoint = {"stages": {"activities": "complete"},
                               "coverage": {"truncated": False, "complete": True}}
    db.flush()
    # 最后一个创建的是"旧窗口"（补录场景）
    backfill = sync_repo.create_sync_job(seeded_user.id, db, data_source_id=src.id,
                                         trigger_type="manual")
    backfill.requested_until = datetime(2025, 9, 30, 23, 59, 59)
    backfill.status = "succeeded"
    db.flush()
    assert sync_repo.last_success_until(seeded_user.id, db, src.id) == datetime(2026, 9, 30, 23, 59, 59)


def test_detail_failure_alone_does_not_block_the_summary_watermark(job):
    """任务书 §三：详情/圈次失败不能阻止摘要水位推进，否则每天都会重跑整段窗口。

    现实证据：2026-12-01 正式库连续 6 个整月任务都停在 partial，原因全是
    OWNER_APPROVAL_REQUIRED（详情审批未通过），摘要其实每次都取全了。
    """
    SyncService._record_stage_checkpoint(
        None, job, status="partial", stats=_stats(enrichment_failed=True))
    checkpoint = job.checkpoint
    assert checkpoint["stages"]["activities"] == "complete"
    assert checkpoint["stages"]["details"] == "pending"
    assert checkpoint["coverage"]["details_pending"] is True
    assert checkpoint["watermark"].startswith("2026-11-30T02:19:24")
    assert checkpoint.get("details_pending") is True


def test_vendor_content_rejects_do_not_block_the_watermark(job):
    """厂商内容不可用（无距离/运动码未收录/边界日）不阻塞水位。

    否则日常增量每天都会重跑整段窗口：这些记录重试一万次也还是这样。
    """
    from app.services.sync import VENDOR_CONTENT_REASONS

    assert {"DISTANCE_UNAVAILABLE", "SPORT_CODE_UNKNOWN",
            "ACTIVITY_OUT_OF_WINDOW"} <= VENDOR_CONTENT_REASONS
    SyncService._record_stage_checkpoint(
        None, job, status="partial",
        stats=_stats(skipped_invalid=3, blocking_rejected=0, content_rejected=3))
    checkpoint = job.checkpoint
    assert checkpoint["stages"]["activities"] == "complete"
    assert checkpoint["coverage"]["complete"] is True
    assert checkpoint["coverage"]["content_rejected"] == 3
    assert checkpoint["watermark"].startswith("2026-11-30T02:19:24")


def test_our_side_rejects_still_block_the_watermark(job):
    """我方解析/契约层拒绝说明数据还有救，绝不能推进水位。"""
    SyncService._record_stage_checkpoint(
        None, job, status="partial",
        stats=_stats(skipped_invalid=1, blocking_rejected=1, content_rejected=0))
    assert job.checkpoint["stages"]["activities"] == "partial"
    assert "watermark" not in job.checkpoint


def test_last_success_until_ignores_truncated_jobs(db, seeded_user):
    from datetime import datetime

    src = sync_repo.create_data_source(
        seeded_user.id, db, source_type="garmin_mcp", name="G", is_enabled=1)
    truncated = sync_repo.create_sync_job(seeded_user.id, db, data_source_id=src.id,
                                          trigger_type="manual")
    truncated.requested_until = datetime(2026, 11, 30, 2, 0)
    truncated.status = "partial"
    truncated.checkpoint = {"stages": {"activities": "truncated"},
                            "coverage": {"truncated": True, "complete": False}}
    db.flush()
    assert sync_repo.last_success_until(seeded_user.id, db, src.id) is None

    older = sync_repo.create_sync_job(seeded_user.id, db, data_source_id=src.id,
                                      trigger_type="manual")
    older.requested_until = datetime(2026, 11, 20, 2, 0)
    older.status = "succeeded"
    db.flush()
    # 截断的任务被跳过，回落到更早那次成功
    assert sync_repo.last_success_until(seeded_user.id, db, src.id) == datetime(2026, 11, 20, 2, 0)


def test_coverage_start_moves_down_when_older_records_are_observed(seeded_user, db, tmp_path):
    """观测到更早的记录 → 覆盖起点下移；观测到更晚的 → 不动（重叠窗口本就取不到更早的）。"""
    from datetime import datetime

    from app.models import DataSource
    from app.services.sync import _record_coverage_start

    source = DataSource(user_id=seeded_user.id, source_type="coros_mcp", name="COROS",
                        config_json={"coverage_start": "2026-10-30T13:40:16"})
    db.add(source)
    db.commit()

    # 观测到 2026-10-30 之后的数据：不允许把起点往后挪
    _record_coverage_start(seeded_user.id, db, source, datetime(2026, 11, 20))
    db.refresh(source)
    assert source.config_json["coverage_start"].startswith("2026-10-30")

    # 观测到更早的数据：下移到真实起点
    _record_coverage_start(seeded_user.id, db, source, datetime(2024, 12, 10, 21, 59, 59))
    db.refresh(source)
    assert source.config_json["coverage_start"].startswith("2024-12-10")
