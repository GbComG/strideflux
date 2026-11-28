"""SyncService 骨架：任务创建、状态流转与日志落库。"""

from __future__ import annotations

import pytest

from app.core.errors import ConflictError, NotFoundError, ValidationAppError
from app.repository import sync as sync_repo
from app.services.sync import SyncRequest, SyncService


@pytest.fixture()
def data_source(db, seeded_user):
    return sync_repo.create_data_source(
        seeded_user.id, db, source_type="manual", name="本地手动导入", is_enabled=1, status="configured"
    )


def test_run_sync_creates_job_and_events(db, seeded_user, data_source):
    outcome = SyncService().run_sync(
        seeded_user.id, db, SyncRequest(data_source_id=data_source.id, trigger_type="manual")
    )

    assert outcome.job_id > 0
    # Phase 3：未传入适配器时不得伪造成功，任务必须落到 failed
    assert outcome.status == "failed"
    assert outcome.error_code == "ADAPTER_NOT_CONFIGURED"

    job = sync_repo.get_sync_job(seeded_user.id, db, outcome.job_id)
    assert job is not None
    assert job.status == "failed"
    assert job.started_at is not None and job.finished_at is not None
    assert job.duration_ms is not None
    assert job.trigger_type == "manual"

    events = sync_repo.list_sync_events(seeded_user.id, db, outcome.job_id)
    assert events is not None
    assert [e.event_type for e in events][0] == "connect"
    assert any(e.event_type == "error" for e in events)
    assert any(e.code == "ADAPTER_NOT_CONFIGURED" for e in events)


def test_trigger_type_is_validated(db, seeded_user, data_source):
    with pytest.raises(ValidationAppError):
        SyncService().run_sync(
            seeded_user.id, db, SyncRequest(data_source_id=data_source.id, trigger_type="cron")
        )


def test_unknown_data_source_raises_not_found(db, seeded_user):
    with pytest.raises(NotFoundError):
        SyncService().run_sync(seeded_user.id, db, SyncRequest(data_source_id=9999, trigger_type="manual"))


def test_other_users_data_source_is_invisible(db, seeded_user, second_user, data_source):
    with pytest.raises(NotFoundError):
        SyncService().run_sync(2, db, SyncRequest(data_source_id=data_source.id, trigger_type="manual"))


def test_running_job_blocks_second_sync(db, seeded_user, data_source):
    job = sync_repo.create_sync_job(seeded_user.id, db, data_source_id=data_source.id, trigger_type="manual")
    job.status = "running"
    db.commit()
    with pytest.raises(ConflictError):
        SyncService().run_sync(
            seeded_user.id, db, SyncRequest(data_source_id=data_source.id, trigger_type="manual")
        )


def test_sync_events_require_job_ownership(db, seeded_user, second_user, data_source):
    job = sync_repo.create_sync_job(seeded_user.id, db, data_source_id=data_source.id, trigger_type="manual")
    db.commit()
    with pytest.raises(PermissionError):
        sync_repo.add_sync_event(2, db, sync_job_id=job.id, event_type="connect", message="越权写日志")


def test_since_after_until_rejected(db, seeded_user, data_source):
    from datetime import UTC, datetime

    with pytest.raises(ValidationAppError):
        SyncService().run_sync(
            seeded_user.id,
            db,
            SyncRequest(
                data_source_id=data_source.id,
                trigger_type="manual",
                since=datetime(2026, 11, 2, tzinfo=UTC),
                until=datetime(2026, 11, 1, tzinfo=UTC),
            ),
        )
