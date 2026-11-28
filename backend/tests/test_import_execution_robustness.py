"""P2-T3 导入执行 · C-5 健壮性回归（本轮新增）。

背景（独立 E2E 复核 §10.3 / §13 P3-5）：``sync_repo.add_sync_event`` 按 ``user_id`` 重查
任务行校验归属；在 journal-OFF / 陈旧空闲读事务等可见性抖动下，刚提交的任务行可能读不到，
被误判为越权并抛内置 ``PermissionError``，经全局兜底处理器变成 HTTP 500。

本轮在 ``import_execution.py`` 内做低风险修复（一次有界重试 + 明确故障语义），
不修改全局异常映射、不改仓储代码。本文件只验证该修复的行为边界。
"""

from __future__ import annotations

import json

import pytest

from app.models.source import SyncJob
from app.repository import sync as sync_repo
from app.services import import_execution
from app.services.import_execution import ImportExecutor, JobVisibilityError

IMPORT_URL = "/api/v1/data/import"

CSV = (
    "开始时间,类型,距离,时长,平均心率\n"
    "2026-11-10 07:30:00,跑步,5.0,30:00,148\n"
    "2026-11-11 07:30:00,跑步,6.0,36:00,150\n"
).encode("utf-8")
MAPPING = {"units": {"distance": "km"}}


def post(client, dry_run: bool = False):
    data = {"dry_run": "true" if dry_run else "false",
            "mapping": json.dumps(MAPPING, ensure_ascii=False)}
    return client.post(
        IMPORT_URL, files={"file": ("run.csv", CSV, "application/octet-stream")}, data=data,
    )


def test_transient_permission_error_is_retried_and_import_succeeds(client, db, seeded_user,
                                                                  monkeypatch):
    """可见性抖动（首次重查未命中）应被重试吸收，导入仍成功且审计事件不丢。"""
    real = sync_repo.add_sync_event
    calls = {"n": 0}

    def flaky(user_id, db_, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError("simulated stale snapshot")
        return real(user_id, db_, **kwargs)

    monkeypatch.setattr(import_execution.sync_repo, "add_sync_event", flaky)

    response = post(client)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["created"] == 2

    # connect + insert 两条事件各写一次（重试不产生重复事件）
    events = db.query(sync_repo.SyncEvent).all()
    assert len(events) == 2
    assert [e.event_type for e in events] == ["connect", "insert"]


@pytest.mark.parametrize("event_type", ["connect", "insert"])
def test_persistent_permission_error_on_missing_job_raises_visibility_error(
        db, seeded_user, event_type):
    """任务行确实不存在时上报可见性故障，而不是伪装成“越权”。"""
    executor = ImportExecutor()
    with pytest.raises(JobVisibilityError) as excinfo:
        executor._event(seeded_user.id, db, 999_999, event_type, "probe")
    assert "999999" in str(excinfo.value)


def test_permission_error_on_foreign_job_is_not_swallowed(db, seeded_user, second_user):
    """任务行可见但属于他人：必须保留原始 PermissionError 语义，不得被降级。"""
    source = sync_repo.create_data_source(
        second_user.id, db, source_type="manual", name="他人来源",
        status="connected", is_enabled=1, config_json={},
    )
    other = SyncJob(
        user_id=second_user.id, data_source_id=source.id,
        trigger_type="manual_import", status="running",
    )
    db.add(other)
    db.commit()

    executor = ImportExecutor()
    with pytest.raises(PermissionError):
        executor._event(seeded_user.id, db, other.id, "connect", "probe")


def test_mark_job_failed_transitions_running_job(db, seeded_user):
    """收尾助手只把 running 任务置为失败终态，不覆盖已终态任务。"""
    source = sync_repo.create_data_source(
        seeded_user.id, db, source_type="manual", name="手动导入",
        status="connected", is_enabled=1, config_json={},
    )
    job = SyncJob(
        user_id=seeded_user.id, data_source_id=source.id,
        trigger_type="manual_import", status="running",
    )
    db.add(job)
    db.commit()

    ImportExecutor._mark_job_failed(seeded_user.id, db, job.id, code="EVENT_WRITE_FAILED")
    db.refresh(job)
    assert job.status == "failed"
    assert job.error_code == "EVENT_WRITE_FAILED"

    ImportExecutor._mark_job_failed(seeded_user.id, db, job.id, code="EVENT_WRITE_FAILED")
    db.refresh(job)
    assert job.status == "failed"  # 幂等：不重复改写终态
