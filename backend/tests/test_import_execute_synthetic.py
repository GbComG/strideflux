"""P2-T3 导入执行 · 多样化合成数据走查（本轮 A2 新增）。

覆盖矩阵（全部为内存构造的合成数据，不代表真实用户数据验收）：
- 中 / 英文表头；CSV 与 JSON；
- 多种时间格式与显式 ISO 时区偏移；
- 缺失字段、空字符串、非法数值、部分合法部分非法；
- 距离单位（单元格后缀 / 映射参数 / 单位缺失）与英里换算；
- 文件内完全重复行、库内重复、多次重复导入与 dry_run；
- 可选字段缺失、未映射额外列、JSON 包裹对象与嵌套字段、异常 JSON 结构；
- 边界值（0 距离 / 0 时长 / 1999 年 / 未来时间）；
- 用户隔离与手动编辑保护（整条保护 + 字段级保护）。

纪律：本文件为本轮新增，不修改既有测试文件与断言；仅在隔离 SQLite 下运行。
"""

from __future__ import annotations

import json
import re

import pytest

from app.models.activity import Activity, ActivitySource
from app.models.source import ImportedFile, SyncJob
from app.services.import_service import get_import_service

IMPORT_URL = "/api/v1/data/import"

ZH_HEADER = ["开始时间", "类型", "距离", "时长", "平均心率"]
EN_HEADER = ["started_at", "activity_type", "distance", "duration", "avg_hr"]
KM = {"units": {"distance": "km"}}


def csv_bytes(header: list[str], rows: list[list[str]]) -> bytes:
    lines = [",".join(header)] + [",".join(str(c) for c in row) for row in rows]
    return ("\n".join(lines) + "\n").encode("utf-8")


def post(client, content: bytes, *, filename="run.csv", fmt=None, mapping=None, dry_run=False):
    data = {"dry_run": "true" if dry_run else "false"}
    if fmt:
        data["format"] = fmt
    if mapping is not None:
        data["mapping"] = json.dumps(mapping, ensure_ascii=False)
    return client.post(
        IMPORT_URL, files={"file": (filename, content, "application/octet-stream")}, data=data,
    )


def count(db, model) -> int:
    return db.query(model).count()


# --------------------------------------------------------------------------- 表头


def test_english_headers_csv_roundtrip(client, db, seeded_user):
    content = csv_bytes(
        EN_HEADER, [["2026-11-10 07:30:00", "running", "5.0", "30:00", "148"]],
    )
    body = post(client, content, mapping=KM).json()
    assert body["status"] == "succeeded", body
    assert body["created"] == 1
    activity = db.query(Activity).one()
    assert activity.activity_type == "running"
    assert float(activity.distance_m) == 5000.0
    assert activity.duration_s == 1800
    assert activity.avg_hr == 148
    # SQL stores naive UTC. The public JSON date-time must identify that instant.
    detail = client.get(f"/api/v1/activities/{activity.id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["started_at"] == activity.started_at.isoformat() + "Z"


# --------------------------------------------------------------------------- 时间


@pytest.mark.parametrize(
    ("raw_time", "expected_utc"),
    [
        ("2026-11-10T07:30:00Z", "2026-11-10 07:30:00"),          # 显式 UTC
        ("2026-11-10T07:30:00+09:00", "2026-11-09 22:30:00"),     # 显式 +09:00
    ],
)
def test_explicit_iso_offset_keeps_correct_utc(client, db, seeded_user, raw_time, expected_utc):
    content = csv_bytes(ZH_HEADER, [[raw_time, "跑步", "5.0", "30:00", "148"]])
    body = post(client, content, mapping=KM).json()
    assert body["created"] == 1, body
    assert str(db.query(Activity).one().started_at) == expected_utc


@pytest.mark.parametrize(
    ("raw_time", "expected_utc"),
    [
        ("2026-11-10 07:30:00", "2026-11-09 23:30:00"),   # 无时区 → 应用 480
        ("2026-11-10T07:30:00", "2026-11-09 23:30:00"),   # ISO 无时区
        ("2026/11/10 07:30:00", "2026-11-09 23:30:00"),   # 斜杠格式
    ],
)
def test_time_without_explicit_offset_applies_resolved_offset(client, db, seeded_user,
                                                              raw_time, expected_utc):
    content = csv_bytes(ZH_HEADER, [[raw_time, "跑步", "5.0", "30:00", "148"]])
    post(client, content, mapping=KM)
    activity = db.query(Activity).one()
    assert str(activity.started_at) == expected_utc
    assert activity.tz_offset_min == 480


def test_explicit_iso_offset_records_effective_offset(client, db, seeded_user):
    content = csv_bytes(
        ZH_HEADER, [["2026-11-10T07:30:00+09:00", "跑步", "5.0", "30:00", "148"]],
    )
    post(client, content, mapping=KM)
    assert db.query(Activity).one().tz_offset_min == 540


@pytest.mark.parametrize(
    ("raw_time", "expected_utc"),
    [
        ("2026-11-10T07:30:00Z", "2026-11-10 07:30:00"),
        ("2026-11-10T07:30:00+00:00", "2026-11-10 07:30:00"),
    ],
)
def test_explicit_utc_offset_records_zero(client, db, seeded_user, raw_time, expected_utc):
    """显式 UTC（Z / +00:00）必须落 tz_offset_min=0，不被档案/默认 480 覆盖。"""
    content = csv_bytes(ZH_HEADER, [[raw_time, "跑步", "5.0", "30:00", "148"]])
    body = post(client, content, mapping=KM).json()
    assert body["created"] == 1, body
    activity = db.query(Activity).one()
    assert str(activity.started_at) == expected_utc
    assert activity.tz_offset_min == 0


def test_explicit_offset_beats_row_tz_column(client, db, seeded_user):
    """优先级：记录内显式偏移 > 行内时区偏移列 > 调用方解析结果。"""
    header = ZH_HEADER + ["时区偏移"]
    content = csv_bytes(
        header, [["2026-11-10T07:30:00+09:00", "跑步", "5.0", "30:00", "148", "480"]],
    )
    body = post(client, content, mapping=KM).json()
    assert body["created"] == 1, body
    activity = db.query(Activity).one()
    assert str(activity.started_at) == "2026-11-09 22:30:00"
    assert activity.tz_offset_min == 540


def test_per_row_tz_offset_column_is_honoured(client, db, seeded_user):
    """行内「时区偏移」列优先于请求级偏移（列级偏移属来源别名，不被 mapping 覆盖）。"""
    header = ZH_HEADER + ["时区偏移"]
    content = csv_bytes(
        header,
        [
            ["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148", "540"],
            ["2026-11-11 07:30:00", "跑步", "6.0", "36:00", "150", "480"],
        ],
    )
    body = post(client, content, mapping=KM).json()
    assert body["created"] == 2, body
    offsets = {str(a.started_at): a.tz_offset_min for a in db.query(Activity).all()}
    # +09:00 → UTC 前一日 22:30；+08:00 → UTC 前一日 23:30
    assert offsets == {"2026-11-09 22:30:00": 540, "2026-11-10 23:30:00": 480}


def test_unparseable_time_blocks_only_that_row(client, db, seeded_user):
    content = csv_bytes(
        ZH_HEADER,
        [
            ["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"],
            ["昨天下午", "跑步", "6.0", "36:00", "150"],
        ],
    )
    body = post(client, content, mapping=KM).json()
    assert body["status"] == "partial", body
    assert body["created"] == 1
    assert [e["row"] for e in body["errors"]] == [2]
    assert count(db, Activity) == 1


# --------------------------------------------------------------------------- 单位


@pytest.mark.parametrize(
    ("distance", "expected_m"),
    [("5.0 km", 5000.0), ("5000 m", 5000.0), ("5.0 公里", 5000.0),
     ("5000 米", 5000.0), ("3.0 mi", 4828.03)],
)
def test_distance_unit_in_cell_is_respected(client, db, seeded_user, distance, expected_m):
    content = csv_bytes(ZH_HEADER, [["2026-11-10 07:30:00", "跑步", distance, "30:00", "148"]])
    body = post(client, content).json()  # 不传单位映射，仅靠单元格后缀
    assert body["created"] == 1, body
    assert float(db.query(Activity).one().distance_m) == expected_m


def test_bare_distance_without_unit_is_rejected_without_guessing(client, db, seeded_user):
    content = csv_bytes(
        ZH_HEADER,
        [
            ["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"],
            ["2026-11-11 07:30:00", "跑步", "5000", "36:00", "150"],
        ],
    )
    # 行 1 同样裸数字，整批都不该被静默按米入库
    body = post(client, content).json()
    assert body["status"] == "failed", body
    assert body["created"] == 0
    assert body["skipped"] == 2
    assert count(db, Activity) == 0


# --------------------------------------------------------------------------- 缺失 / 非法


def test_missing_and_invalid_values_are_localized_to_rows(client, db, seeded_user):
    rows = [
        ["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"],   # 合法
        ["", "跑步", "6.0", "36:00", "150"],                      # 缺开始时间
        ["2026-11-12 07:30:00", "跑步", "", "42:00", "152"],      # 空距离
        ["2026-11-13 07:30:00", "跑步", "abc", "48:00", "154"],   # 非法距离
        ["2026-11-14 07:30:00", "跑步", "9.0", "abc", "156"],     # 非法时长
    ]
    body = post(client, csv_bytes(ZH_HEADER, rows), mapping=KM).json()
    assert body["status"] == "partial", body
    assert body["total"] == 5
    assert body["created"] == 1
    assert body["skipped"] == 4
    assert body["failed"] == 0
    assert [e["row"] for e in body["errors"]] == [2, 3, 4, 5]
    assert count(db, Activity) == 1


def test_optional_fields_absent_keeps_none(client, db, seeded_user):
    content = csv_bytes(
        ["开始时间", "距离", "时长"],
        [["2026-11-10 07:30:00", "5.0", "30:00"]],
    )
    body = post(client, content, mapping=KM).json()
    assert body["created"] == 1, body
    activity = db.query(Activity).one()
    assert activity.avg_hr is None
    assert activity.max_hr is None
    assert activity.activity_type == "other"  # 未给类型 → 归一为 other，不猜测
    assert activity.avg_pace_s_per_km == 360.0  # 由距离 / 时长推导


# --------------------------------------------------------------------------- 额外字段


def test_unmapped_columns_are_kept_in_raw_extras(client, db, seeded_user):
    header = ZH_HEADER + ["赞助商", "天气"]
    content = csv_bytes(
        header, [["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148", "brand-x", "晴"]],
    )
    body = post(client, content, mapping=KM).json()
    assert body["created"] == 1, body
    activity = db.query(Activity).one()
    assert activity.raw_extras == {"赞助商": "brand-x", "天气": "晴"}


# --------------------------------------------------------------------------- JSON


def test_json_object_wrapper_with_nested_extra_field(client, db, seeded_user):
    """JSON 顶层对象包裹列表；行内嵌套对象作为未映射字段原样保留。"""
    payload = {"activities": [
        {"日期": "2026-11-10 07:30:00", "类型": "跑步", "距离": 5.0, "时长": "30:00",
         "平均心率": 148, "分段": {"lap1": 1200, "lap2": 1300}},
    ]}
    body = post(client, json.dumps(payload, ensure_ascii=False).encode(),
                filename="run.json", fmt="json", mapping=KM).json()
    assert body["created"] == 1, body
    activity = db.query(Activity).one()
    assert activity.raw_extras == {"分段": {"lap1": 1200, "lap2": 1300}}


@pytest.mark.parametrize(
    "payload_text",
    [
        '{"a": 1}',                     # 顶层对象无可识别列表
        '[1, 2, 3]',                    # 列表元素非对象
        '[{"a": 1}',                    # 非法 JSON
        '{"activities": [{"x":1}',      # 非法 JSON（嵌套）
    ],
)
def test_malformed_json_structure_rejected_without_writes(client, db, seeded_user, payload_text):
    response = post(client, payload_text.encode(), filename="bad.json", fmt="json", mapping=KM)
    assert response.status_code == 422, response.text
    assert count(db, Activity) == 0
    assert count(db, SyncJob) == 0
    assert count(db, ImportedFile) == 0


# --------------------------------------------------------------------------- 重复


def test_three_copies_in_file_counted_as_internal_duplicates(client, db, seeded_user):
    row = ["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"]
    content = csv_bytes(ZH_HEADER, [row, row, row])
    body = post(client, content, mapping=KM).json()
    assert body["total"] == 3
    assert body["created"] == 1
    assert body["skipped"] == 2
    assert body["failed"] == 0
    assert body["errors"] == []
    assert count(db, Activity) == 1

    job = db.query(SyncJob).one()
    assert job.checkpoint["duplicates"] == {"internal": 2, "db": 0}
    imported = db.query(ImportedFile).one()
    assert imported.total_rows == 3 and imported.skipped_rows == 2


def test_repeated_import_and_dry_run_counting_is_stable(client, db, seeded_user):
    content = csv_bytes(ZH_HEADER, [
        ["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"],
        ["2026-11-11 07:30:00", "跑步", "6.0", "36:00", "150"],
        ["2026-11-11 07:30:00", "跑步", "6.0", "36:00", "150"],  # 文件内重复
    ])
    first = post(client, content, mapping=KM).json()
    assert (first["created"], first["skipped"]) == (2, 1)

    for _ in range(2):
        again = post(client, content, mapping=KM).json()
        assert again["created"] == 0
        assert again["merged"] == 0
        assert again["skipped"] == 3  # 1 internal + 2 db
        assert count(db, Activity) == 2

    dry = post(client, content, mapping=KM, dry_run=True).json()
    assert dry["status"] == "dry_run"
    assert dry["created"] == 2
    assert dry["skipped"] == 1  # dry_run 不连库，db 重复不可判定
    # MySQL REPEATABLE READ 下本会话仍持有旧快照；结束事务后再数，才能看到 API 会话的提交。
    db.rollback()
    assert count(db, SyncJob) == 3


# --------------------------------------------------------------------------- 边界


def test_zero_distance_and_duration_warn_but_persist(client, db, seeded_user):
    content = csv_bytes(ZH_HEADER, [["2026-11-10 07:30:00", "跑步", "0", "00:00", "148"]])
    body = post(client, content, mapping=KM).json()
    assert body["created"] == 1, body
    assert body["failed"] == 0
    activity = db.query(Activity).one()
    assert float(activity.distance_m) == 0.0
    assert activity.duration_s == 0

    imported = db.query(ImportedFile).one()
    rule_ids = {w["rule_id"] for w in imported.error_summary["warnings"]}
    assert {"V-DIST-001", "V-DUR-001"} <= rule_ids


def test_out_of_range_dates_warn_but_persist(client, db, seeded_user):
    content = csv_bytes(ZH_HEADER, [
        ["1999-12-31 23:59:59", "跑步", "5.0", "30:00", "148"],
        ["2027-01-01 00:00:00", "跑步", "6.0", "36:00", "150"],
    ])
    body = post(client, content, mapping=KM).json()
    assert body["created"] == 2, body
    imported = db.query(ImportedFile).one()
    assert {w["rule_id"] for w in imported.error_summary["warnings"]} >= {"V-TIME-002"}


# --------------------------------------------------------------------------- 隔离 / 保护


def test_second_user_rows_invisible_to_default_user(client, db, seeded_user, second_user):
    content = csv_bytes(ZH_HEADER, [["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"]])
    result = get_import_service().execute(
        second_user.id, db, data=content, filename="iso.csv", format_hint="csv",
        mapping_raw=json.dumps(KM, ensure_ascii=False), dry_run=False,
    )
    assert result.created == 1
    assert db.query(Activity).filter(Activity.user_id == second_user.id).count() == 1
    assert db.query(Activity).filter(Activity.user_id == seeded_user.id).count() == 0
    assert client.get("/api/v1/activities", params={"page_size": 50}).json()["total"] == 0


def test_content_change_creates_new_record_under_content_hash_identity(client, db, seeded_user):
    """手工导入以内容指纹（record_hash）作为 source_record_id：来源内容一变即为新记录。

    这条固定当前语义，也是 C-4 审计的证据：`merged` 在手工导入链路中恒为 0，
    “更新分支 / 手动编辑保护”只在 source_record_id 稳定的来源（COROS / Garmin）才可能触发。
    """
    base = [["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"]]
    first = post(client, csv_bytes(ZH_HEADER, base), mapping=KM).json()
    assert first["created"] == 1 and first["merged"] == 0

    changed = [["2026-11-10 07:30:00", "跑步", "5.0", "31:00", "149"]]
    second = post(client, csv_bytes(ZH_HEADER, changed), mapping=KM).json()
    assert second["created"] == 1
    assert second["merged"] == 0
    assert second["skipped"] == 0
    assert count(db, Activity) == 2
    assert count(db, ActivitySource) == 2


def test_upsert_field_level_protection_when_identity_stable(db, seeded_user):
    """source_record_id 稳定时（未来自动同步来源），字段级手动覆盖才生效，且不改写被保护字段。"""
    from datetime import UTC, datetime

    from app.repository import sync as sync_repo
    from app.services.normalization import NormalizedRecord
    from app.services.sync_persist import upsert_normalized

    source = sync_repo.create_data_source(
        seeded_user.id, db, source_type="manual", name="稳定身份来源",
        status="connected", is_enabled=1, config_json={},
    )
    db.commit()

    record = NormalizedRecord(
        source_type="manual", source_record_id="stable-1", activity_type="running",
        started_at=datetime(2026, 11, 10, 7, 30, tzinfo=UTC), tz_offset_min=480,
        duration_s=1800, distance_m=5000.0, avg_hr=148, max_hr=None,
        avg_pace_s_per_km=360.0, title=None, note=None,
    )
    first = upsert_normalized(db, user_id=seeded_user.id, data_source_id=source.id,
                              source_type="manual", record=record)
    db.commit()
    assert first.kind == "created"

    activity = db.query(Activity).one()
    activity.is_manual_edited = 1
    activity.manual_override_fields = ["distance_m"]
    activity.distance_m = 9999.0
    db.commit()

    record.duration_s = 1860
    record.avg_hr = 149
    second = upsert_normalized(db, user_id=seeded_user.id, data_source_id=source.id,
                               source_type="manual", record=record)
    db.commit()
    assert second.kind == "updated"
    assert "distance_m" not in second.changed_fields      # 字段级保护
    assert {"duration_s", "avg_hr"} <= set(second.changed_fields)

    db.refresh(activity)
    assert float(activity.distance_m) == 9999.0
    assert activity.duration_s == 1860
    assert activity.avg_hr == 149


# ------------------------------------------------------- S1 / P3-1 提示与实际一致


def test_execute_info_offset_matches_persisted_offset(client, db, seeded_user):
    """执行链路持久化的 tz_offset_applied 提示必须与 Activity.tz_offset_min 一致。"""
    content = csv_bytes(ZH_HEADER, [
        ["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"],        # 无显式偏移 → 480
        ["2026-11-11T07:30:00+09:00", "跑步", "6.0", "36:00", "150"],  # 显式 +09:00 → 540
    ])
    body = post(client, content, mapping=KM).json()
    assert body["created"] == 2, body

    imported = db.query(ImportedFile).one()
    infos = [
        i for i in imported.error_summary["infos"]
        if i["rule_id"] == "V-CONV-001" and i["field"] == "started_at"
    ]
    assert len(infos) == 2, imported.error_summary
    offsets_by_row = {
        i["row"]: int(re.search(r"(\d+) 分钟", i["message"]).group(1)) for i in infos
    }
    assert offsets_by_row[1] == 480
    assert offsets_by_row[2] == 540

    activities = db.query(Activity).order_by(Activity.started_at).all()
    assert [a.tz_offset_min for a in activities] == [480, 540]


def test_explicit_utc_import_info_does_not_claim_default_offset(client, db, seeded_user):
    """Z / +00:00 的提示不得声称"480 分钟"。"""
    content = csv_bytes(ZH_HEADER, [["2026-11-10T07:30:00Z", "跑步", "5.0", "30:00", "148"]])
    body = post(client, content, mapping=KM).json()
    assert body["created"] == 1, body
    imported = db.query(ImportedFile).one()
    infos = [
        i for i in imported.error_summary["infos"]
        if i["rule_id"] == "V-CONV-001" and i["field"] == "started_at"
    ]
    assert len(infos) == 1
    assert "480" not in infos[0]["message"]
    assert "0 分钟" in infos[0]["message"]
    assert db.query(Activity).one().tz_offset_min == 0


# ---------------------------------------------------------- S1 跨日本地日期归属


def test_local_2330_import_stays_on_same_local_day(client, db, seeded_user):
    """Asia/Shanghai 用户导入本地 23:30：UTC 归前一日，但本地日期仍是当天。

    这是 C-6 的用户可观察后果：修复前 tz_offset_min=0，UTC 23:30 会被本地化成次日 07:30。
    """
    from app.repository import users as users_repo

    users_repo.upsert_profile(seeded_user.id, db, {"timezone": "Asia/Shanghai"})
    db.commit()

    content = csv_bytes(ZH_HEADER, [["2026-11-10 23:30:00", "跑步", "5.0", "30:00", "148"]])
    body = post(client, content, mapping=KM).json()
    assert body["created"] == 1, body

    activity = db.query(Activity).one()
    assert str(activity.started_at) == "2026-11-10 15:30:00"
    assert activity.tz_offset_min == 480

    params = {"range": "7d", "as_of": "2026-11-10T23:59:59+08:00"}
    summary = client.get("/api/v1/analysis/summary", params=params).json()
    assert summary["timezone"] == "Asia/Shanghai"
    assert summary["activity_count"] == 1
    assert summary["range_end_local"].startswith("2026-11-10")

    volume = client.get(
        "/api/v1/analysis/volume", params={**params, "group_by": "day"},
    ).json()
    labelled = [(b["bucket"], b["activity_count"]) for b in volume["buckets"] if b["activity_count"]]
    assert labelled == [("2026-11-10", 1)]


# ------------------------------------------------------------------- S1 / F-3 落库


F3_HEADER = ZH_HEADER + ["标题", "备注"]


def test_title_and_note_are_persisted_from_csv(client, db, seeded_user):
    content = csv_bytes(
        F3_HEADER, [["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148", "晨跑 10K", "状态不错"]],
    )
    body = post(client, content, mapping=KM).json()
    assert body["created"] == 1, body
    activity = db.query(Activity).one()
    assert activity.title == "晨跑 10K"
    assert activity.note == "状态不错"


def test_title_and_note_are_persisted_from_json(client, db, seeded_user):
    payload = [{"开始时间": "2026-11-10 07:30:00", "类型": "跑步", "距离": 5.0,
                "时长": "30:00", "平均心率": 148, "标题": "夜跑", "备注": "节奏课"}]
    body = post(client, json.dumps(payload, ensure_ascii=False).encode(),
                filename="run.json", fmt="json", mapping=KM).json()
    assert body["created"] == 1, body
    activity = db.query(Activity).one()
    assert activity.title == "夜跑"
    assert activity.note == "节奏课"


def test_blank_title_and_note_normalize_to_none(client, db, seeded_user):
    content = csv_bytes(
        F3_HEADER, [["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148", "   ", ""]],
    )
    body = post(client, content, mapping=KM).json()
    assert body["created"] == 1, body
    activity = db.query(Activity).one()
    assert activity.title is None
    assert activity.note is None


def test_title_does_not_change_identity_or_source_version(client, db, seeded_user):
    """标题/备注只是展示字段：核心内容相同即幂等，不新增 Activity、不改来源指纹。"""
    base = ["2026-11-10 07:30:00", "跑步", "5.0", "30:00", "148"]
    first = post(client, csv_bytes(F3_HEADER, [base + ["第一版标题", "第一版备注"]]), mapping=KM).json()
    assert first["created"] == 1, first

    source_hash = db.query(ActivitySource).one().payload_hash
    activity = db.query(Activity).one()
    original_title = activity.title

    second = post(
        client, csv_bytes(F3_HEADER, [base + ["改过的标题", "改过的备注"]]), mapping=KM,
    ).json()
    assert second["created"] == 0, second
    assert second["merged"] == 0
    assert second["skipped"] == 1
    assert count(db, Activity) == 1
    assert count(db, ActivitySource) == 1
    assert db.query(ActivitySource).one().payload_hash == source_hash
    db.refresh(activity)
    assert activity.title == original_title
