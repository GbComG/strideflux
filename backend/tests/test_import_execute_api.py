"""P2-T3 导入执行集成测试（隔离 SQLite，真实 HTTP + 真实测试库）。

覆盖：全流程入库与读取端一致性、幂等、部分失败、单行失败隔离与重跑、
dry_run 零写入、用户隔离、手动编辑保护、JSON / 中文表头。
测试数据全部为内存构造的合成 CSV/JSON，不引用任何用户真实数据。
"""

from __future__ import annotations

import json

import pytest

from app.models.activity import Activity, ActivitySource
from app.models.source import ImportedFile, SyncJob
from app.services import import_execution
from app.services.import_service import get_import_service

IMPORT_URL = "/api/v1/data/import"
SUMMARY_URL = "/api/v1/analysis/summary"
VOLUME_URL = "/api/v1/analysis/volume"

CUSTOM_RANGE = {
    "range": "custom",
    "start": "2026-11-10T00:00:00+08:00",
    "end": "2026-11-13T00:00:00+08:00",
    "as_of": "2026-11-12T12:00:00+08:00",
}


def _csv(rows: list[list[str]], header: list[str]) -> bytes:
    lines = [",".join(header)] + [",".join(row) for row in rows]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _legal_rows() -> list[list[str]]:
    return [
        ["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"],
        ["2026-11-11 07:30:00", "跑步", "6.0", "36:00", "150"],
        ["2026-11-12 07:30:00", "跑步", "7.0", "42:00", "152"],
    ]


LEGAL_HEADER = ["开始时间", "类型", "距离", "时长", "平均心率"]
LEGAL_CSV = _csv(_legal_rows(), LEGAL_HEADER)
KM_MAPPING = {"units": {"distance": "km"}}


def post_import(client, content: bytes, *, filename: str = "run.csv", mapping=None,
                format_hint: str | None = None, dry_run: bool = False):
    data: dict[str, str] = {}
    if mapping is not None:
        data["mapping"] = json.dumps(mapping, ensure_ascii=False)
    if format_hint is not None:
        data["format"] = format_hint
    data["dry_run"] = "true" if dry_run else "false"
    files = {"file": (filename, content, "application/octet-stream")}
    return client.post(IMPORT_URL, files=files, data=data)


def _count(db, model) -> int:
    return db.query(model).count()


# --------------------------------------------------------------------------- 1. 全流程


def test_full_flow_csv_persists_and_reads_back_consistently(client, db, seeded_user):
    response = post_import(client, LEGAL_CSV, mapping=KM_MAPPING)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["total"] == 3
    assert body["created"] == 3
    assert body["merged"] == 0
    assert body["skipped"] == 0
    assert body["failed"] == 0
    assert body["errors"] == []

    # 库内计数
    assert _count(db, Activity) == 3
    assert _count(db, ActivitySource) == 3
    assert _count(db, SyncJob) == 1
    assert _count(db, ImportedFile) == 1

    # 原始载荷追溯留存（原始层 ↔ 标准层可追溯）
    sources = db.query(ActivitySource).all()
    assert len(sources) == 3
    for source in sources:
        assert source.raw_payload is not None
        assert "距离" in source.raw_payload
        assert source.source_type == "manual"

    # 任务详情可查（契约 GET /data/import/{task}）
    task = client.get(f"/api/v1/data/import/{body['sync_job_id']}").json()
    assert task["status"] == "succeeded"
    assert task["fetched"] == 3
    assert task["created"] == 3
    assert task["trigger_type"] == "manual_import"

    # 列表可见
    listed = client.get("/api/v1/activities", params={"page_size": 50}).json()
    assert listed["total"] == 3
    items = listed["items"]
    assert len(items) == 3
    distances = sorted(item["distance_m"] for item in items)
    assert distances == [5000.0, 6000.0, 7000.0]
    assert all(item["sources"] == ["manual"] for item in items)

    # 详情字段正确
    detail = client.get(f"/api/v1/activities/{items[0]['id']}").json()
    assert detail["activity_type"] == "running"
    assert detail["duration_s"] in (1800, 2160, 2520)
    assert detail["avg_hr"] in (148, 150, 152)

    # 统计与库内记录一致（接口断言，不只断言内部对象）
    summary = client.get(SUMMARY_URL, params=CUSTOM_RANGE).json()
    assert summary["activity_count"] == 3
    assert summary["total_distance_m"] == 18000.0
    assert summary["total_duration_s"] == 1800 + 2160 + 2520

    volume = client.get(VOLUME_URL, params={**CUSTOM_RANGE, "group_by": "day"}).json()
    assert volume["sample_size"] == 3
    assert sum(bucket["activity_count"] for bucket in volume["buckets"]) == 3


# --------------------------------------------------------------------------- 2. 幂等


def test_repeated_import_is_idempotent(client, db, seeded_user):
    first = post_import(client, LEGAL_CSV, mapping=KM_MAPPING).json()
    assert first["created"] == 3
    assert _count(db, Activity) == 3
    assert _count(db, ActivitySource) == 3

    second = post_import(client, LEGAL_CSV, mapping=KM_MAPPING).json()
    assert second["status"] == "succeeded"
    assert second["created"] == 0
    assert second["merged"] == 0
    assert second["skipped"] == 3
    assert second["failed"] == 0
    assert _count(db, Activity) == 3
    assert _count(db, ActivitySource) == 3

    third = post_import(client, LEGAL_CSV, mapping=KM_MAPPING).json()
    assert third["created"] == 0
    assert third["skipped"] == 3
    assert _count(db, Activity) == 3
    assert _count(db, ActivitySource) == 3


# --------------------------------------------------------------------------- 3. 部分失败


def test_partial_failure_tracks_row_numbers_and_keeps_valid_rows(client, db, seeded_user):
    rows = [
        ["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"],
        ["2026-11-11 07:30:00", "跑步", "6.0", "abc", "150"],   # 时长无法解析 → error
        ["2026-11-12 07:30:00", "跑步", "7.0", "42:00", "152"],
    ]
    content = _csv(rows, LEGAL_HEADER)

    response = post_import(client, content, mapping=KM_MAPPING)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "partial"
    assert body["total"] == 3
    assert body["created"] == 2
    assert body["failed"] == 0
    assert body["skipped"] == 1

    bad = [err for err in body["errors"] if err["row"] == 2]
    assert bad, body["errors"]
    assert "时长" in bad[0]["message"] or "duration" in bad[0]["message"].lower()

    # 合法行仍入库，error 行不入库
    assert _count(db, Activity) == 2
    assert _count(db, ActivitySource) == 2
    distances = sorted(a.distance_m for a in db.query(Activity).all())
    assert distances == [5000.0, 7000.0]

    job = db.query(SyncJob).one()
    assert job.status == "partial"
    assert job.skipped_invalid == 1
    assert job.failed_records == 0


def test_error_row_missing_required_field_is_not_persisted(client, db, seeded_user):
    rows = [
        ["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"],
        ["", "跑步", "6.0", "36:00", "150"],  # 缺开始时间 → error
    ]
    content = _csv(rows, LEGAL_HEADER)
    body = post_import(client, content, mapping=KM_MAPPING).json()
    assert body["status"] == "partial"
    assert body["created"] == 1
    assert body["skipped"] == 1
    assert any(err["row"] == 2 for err in body["errors"])
    assert _count(db, Activity) == 1


# --------------------------------------------------------------------------- 4. 事务隔离与重跑


def test_single_persist_failure_isolated_and_rerun_keeps_idempotent(client, db, seeded_user, monkeypatch):
    real_upsert = import_execution.upsert_normalized
    calls = {"n": 0}

    def flaky_upsert(db, *, user_id, data_source_id, source_type, record):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("injected persist failure")
        return real_upsert(db, user_id=user_id, data_source_id=data_source_id,
                           source_type=source_type, record=record)

    monkeypatch.setattr(import_execution, "upsert_normalized", flaky_upsert)
    first = post_import(client, LEGAL_CSV, mapping=KM_MAPPING).json()
    assert first["status"] == "partial"
    assert first["created"] == 2
    assert first["failed"] == 1
    assert _count(db, Activity) == 2
    # End the first observation transaction. MySQL's repeatable-read snapshot
    # otherwise predates the independent second HTTP request.
    db.rollback()

    # 恢复真实落库后重跑：失败行补齐，已存在行走重复，不产生第二条
    monkeypatch.setattr(import_execution, "upsert_normalized", real_upsert)
    second = post_import(client, LEGAL_CSV, mapping=KM_MAPPING).json()
    assert second["created"] == 1
    assert second["skipped"] == 2
    assert second["failed"] == 0
    assert client.get("/api/v1/activities").json()["total"] == 3
    assert _count(db, Activity) == 3
    assert _count(db, ActivitySource) == 3


# --------------------------------------------------------------------------- 5. dry_run


def test_dry_run_writes_nothing(client, db, seeded_user):
    before = (
        _count(db, Activity), _count(db, ActivitySource),
        _count(db, SyncJob), _count(db, ImportedFile),
    )
    response = post_import(client, LEGAL_CSV, mapping=KM_MAPPING, dry_run=True)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "dry_run"
    assert body["sync_job_id"] == 0
    assert body["total"] == 3
    assert body["created"] == 3
    assert body["failed"] == 0

    after = (
        _count(db, Activity), _count(db, ActivitySource),
        _count(db, SyncJob), _count(db, ImportedFile),
    )
    assert before == after


# --------------------------------------------------------------------------- 6. 用户隔离


def test_import_isolated_per_user(client, db, seeded_user, second_user):
    result = get_import_service().execute(
        second_user.id, db,
        data=LEGAL_CSV, filename="iso.csv", format_hint="csv",
        mapping_raw=json.dumps(KM_MAPPING, ensure_ascii=False), dry_run=False,
    )
    assert result.created == 3

    # 第二用户库内可见
    assert db.query(Activity).filter(Activity.user_id == second_user.id).count() == 3
    # 默认用户（user 1）不可见
    assert db.query(Activity).filter(Activity.user_id == seeded_user.id).count() == 0

    listed = client.get("/api/v1/activities", params={"page_size": 50}).json()
    assert listed["total"] == 0
    summary = client.get(SUMMARY_URL, params=CUSTOM_RANGE).json()
    assert summary["activity_count"] == 0


# --------------------------------------------------------------------------- 7. 手动编辑保护


SINGLE_ROW_CSV = _csv(
    [["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"]], LEGAL_HEADER,
)


def test_manual_edited_record_is_not_overwritten(client, db, seeded_user):
    post_import(client, SINGLE_ROW_CSV, mapping=KM_MAPPING)
    activity = db.query(Activity).one()
    source = db.query(ActivitySource).filter_by(activity_id=activity.id).one()

    # 用户手动改写距离并标记已编辑；来源指纹人为置旧，模拟“来源数据已变化”
    activity.distance_m = 9999.0
    activity.is_manual_edited = 1
    source.payload_hash = "0" * 64
    db.commit()

    body = post_import(client, SINGLE_ROW_CSV, mapping=KM_MAPPING).json()
    # 命中既有来源，走更新分支，但不得覆盖手动编辑字段
    assert body["created"] == 0
    assert _count(db, Activity) == 1

    db.refresh(activity)
    assert activity.distance_m == 9999.0
    assert activity.is_manual_edited == 1


# --------------------------------------------------------------------------- 8. JSON / 中文表头


def test_json_import_with_chinese_keys(client, db, seeded_user):
    rows = [
        {"日期": "2026-11-10 07:30:00", "类型": "跑步", "距离": 5.0, "时长": "30:00", "平均心率": 148},
        {"日期": "2026-11-11 07:30:00", "类型": "跑步", "距离": 6.0, "时长": "36:00", "平均心率": 150},
    ]
    content = json.dumps(rows, ensure_ascii=False).encode("utf-8")
    response = post_import(client, content, filename="run.json", format_hint="json", mapping=KM_MAPPING)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["created"] == 2
    assert _count(db, Activity) == 2

    summary = client.get(SUMMARY_URL, params=CUSTOM_RANGE).json()
    assert summary["activity_count"] == 2
    assert summary["total_distance_m"] == 11000.0


# --------------------------------------------------------------------------- 9. 文件内重复行计数（P2-1）

# 行 1/2/6 合法；行 3/4 为行 1 的完全重复（文件内重复）；行 5 时长非法（invalid）。
DUP_ROWS = [
    ["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"],
    ["2026-11-11 07:30:00", "跑步", "6.0", "36:00", "150"],
    ["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"],
    ["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"],
    ["2026-11-12 07:30:00", "跑步", "6.0", "abc", "150"],
    ["2026-11-12 07:30:00", "跑步", "7.0", "42:00", "152"],
]
DUP_CSV = _csv(DUP_ROWS, LEGAL_HEADER)


def test_internal_duplicates_counted_in_total_skipped_and_persisted(client, db, seeded_user):
    response = post_import(client, DUP_CSV, mapping=KM_MAPPING)
    assert response.status_code == 202, response.text
    body = response.json()
    # total = 全部数据行（含文件内重复与 invalid）
    assert body["total"] == 6
    assert body["created"] == 3
    # 跳过 = 2 行文件内重复 + 1 行 invalid；不计 failed/errors
    assert body["skipped"] == 3
    assert body["failed"] == 0
    assert [err["row"] for err in body["errors"]] == [5]

    # 只建不重复的那几条
    assert _count(db, Activity) == 3
    assert _count(db, ActivitySource) == 3

    job = db.query(SyncJob).one()
    assert job.status == "partial"
    assert job.fetched == 6
    assert job.skipped_duplicate == 2  # 文件内重复落账到重复跳过
    assert job.skipped_invalid == 1
    assert job.failed_records == 0
    assert job.checkpoint["duplicates"] == {"internal": 2, "db": 0}

    imported = db.query(ImportedFile).one()
    assert imported.total_rows == 6
    assert imported.skipped_rows == 2
    assert imported.error_summary["duplicates"] == {"internal": 2, "db": 0}

    # dry_run 与实跑口径一致：total/内部重复/invalid 相同，且零持久写入
    mid = (_count(db, Activity), _count(db, ActivitySource),
           _count(db, SyncJob), _count(db, ImportedFile))
    dry = post_import(client, DUP_CSV, mapping=KM_MAPPING, dry_run=True).json()
    assert dry["status"] == "dry_run"
    assert dry["total"] == 6
    assert dry["created"] == 3
    assert dry["skipped"] == 3
    assert dry["failed"] == 0
    after = (_count(db, Activity), _count(db, ActivitySource),
             _count(db, SyncJob), _count(db, ImportedFile))
    assert mid == after


def test_second_import_separates_internal_and_db_duplicates(client, db, seeded_user):
    first = post_import(client, DUP_CSV, mapping=KM_MAPPING).json()
    assert first["created"] == 3
    assert first["skipped"] == 3  # 2 internal + 1 invalid

    second = post_import(client, DUP_CSV, mapping=KM_MAPPING).json()
    # 第二次：2 行文件内重复 + 3 行库内重复 + 1 行 invalid，合计跳过 6
    assert second["created"] == 0
    assert second["merged"] == 0
    assert second["skipped"] == 6
    assert second["failed"] == 0
    assert _count(db, Activity) == 3
    assert _count(db, ActivitySource) == 3

    job = db.query(SyncJob).order_by(SyncJob.id.desc()).first()
    assert job.skipped_duplicate == 5  # 2 internal + 3 db
    assert job.skipped_invalid == 1
    assert job.checkpoint["duplicates"] == {"internal": 2, "db": 3}

    imported = db.query(ImportedFile).order_by(ImportedFile.id.desc()).first()
    assert imported.skipped_rows == 5
    assert imported.error_summary["duplicates"] == {"internal": 2, "db": 3}


def test_csv_chinese_header_roundtrip(client, db, seeded_user):
    content = _csv(
        [["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"]],
        ["开始时间", "运动类型", "距离", "时长", "平均心率"],
    )
    body = post_import(client, content, mapping=KM_MAPPING).json()
    assert body["status"] == "succeeded"
    assert body["created"] == 1
    activity = db.query(Activity).one()
    assert activity.activity_type == "running"
    assert float(activity.distance_m) == 5000.0
