"""水位推进：活动数据完整时，下游阶段的 partial 不应阻塞增量。"""

from app.services.sync import SyncService
from app.services.sync_window import next_watermark


class _Job:
    def __init__(self) -> None:
        self.checkpoint = {"window": {"until": "2026-11-29T10:00:00"}}


def test_partial_with_complete_activities_advances():
    job = _Job()
    SyncService.__new__(SyncService)._record_stage_checkpoint(
        job, status="partial", stats={"failed_records": 0}
    )
    assert job.checkpoint["watermark"].startswith("2026-11-29T10:00:00")


def test_partial_with_failed_records_keeps_watermark():
    job = _Job()
    SyncService.__new__(SyncService)._record_stage_checkpoint(
        job, status="partial", stats={"failed_records": 2}
    )
    assert "watermark" not in job.checkpoint


def test_partial_with_enrichment_failure_advances_summary_watermark():
    """详情/圈次失败**不**阻塞摘要水位（2026-12-01 契约变更）。

    理由：摘要已经完全取到，缺的只是详情/圈次；旧契约把两者绑在一起，
    导致正式库连续 6 个整月任务都停在 partial（原因全是详情审批失败），
    日常增量于是每天重跑整段窗口。现在改为：摘要水位照常推进，
    详情用 ``stages.details=pending`` + ``details_pending`` 单独跟踪、单独补。
    """
    job = _Job()
    SyncService.__new__(SyncService)._record_stage_checkpoint(
        job, status="partial", stats={"failed_records": 0, "enrichment_failed": True}
    )
    assert job.checkpoint["watermark"].startswith("2026-11-29T10:00:00")
    assert job.checkpoint["stages"] == {"activities": "complete", "details": "pending"}
    assert job.checkpoint["coverage"]["details_pending"] is True
    assert job.checkpoint["details_pending"] is True


def test_failed_never_advances():
    assert next_watermark(until=None, status="failed") is None


def _job(db, user_id, source_id, *, status, until, stages):
    from datetime import datetime

    from app.models.source import SyncJob

    row = SyncJob(
        user_id=user_id, data_source_id=source_id, trigger_type="manual", status=status,
        requested_until=datetime.fromisoformat(until), fetched=0,
        checkpoint={"window": {"until": until}, "stages": stages},
    )
    db.add(row)
    db.commit()
    return row


def test_repo_treats_covered_partial_as_watermark(db, seeded_user):
    from datetime import datetime

    from app.models.source import DataSource
    from app.repository.sync import last_success_until

    source = DataSource(user_id=seeded_user.id, name="Garmin", source_type="garmin_mcp",
                        implementation="mcp", status="connected", is_enabled=1)
    db.add(source)
    db.commit()

    partial = _job(db, seeded_user.id, source.id, status="partial",
                   until="2026-11-29T10:00:00", stages={"activities": "complete",
                                                        "training_metrics": "partial"})
    assert last_success_until(seeded_user.id, db, source.id) == datetime(2026, 11, 29, 10, 0)

    _job(db, seeded_user.id, source.id, status="partial",
         until="2026-11-29T12:00:00", stages={"activities": "partial"})
    # 更新的那条活动阶段不完整 → 仍然沿用上一条已覆盖的水位
    assert last_success_until(seeded_user.id, db, source.id) == datetime(2026, 11, 29, 10, 0)
    del partial
