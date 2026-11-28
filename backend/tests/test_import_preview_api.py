"""P2-T1 预览端点集成测试（I-01～I-14）：真实 HTTP + 真实测试库。"""

from __future__ import annotations

import json

import pytest

from app.core.config import get_settings
from app.models.activity import Activity, ActivitySource
from app.models.source import SyncJob
from app.repository import sync as sync_repo

PREVIEW_URL = "/api/v1/data/import/preview"


def build_csv(rows: int = 12, *, with_distance: bool = True, bad_duration_row: int | None = None) -> bytes:
    header = "开始时间,类型,距离,时长,平均心率" if with_distance else "开始时间,类型,时长,平均心率"
    lines = [header]
    for index in range(1, rows + 1):
        day = (index - 1) % 28 + 1
        duration = "abc" if bad_duration_row == index else "30:00"
        fields = [f"2026-11-{day:02d} 07:30:00", "跑步"]
        if with_distance:
            fields.append(f"5.{index % 10}")
        fields.extend([duration, "148"])
        lines.append(",".join(fields))
    return ("\n".join(lines) + "\n").encode("utf-8")


def post_preview(
    client,
    content: bytes,
    *,
    filename: str = "run.csv",
    mapping: dict | None = None,
    format_hint: str | None = None,
):
    data = {}
    if mapping is not None:
        data["mapping"] = json.dumps(mapping, ensure_ascii=False)
    if format_hint is not None:
        data["format"] = format_hint
    files = {"file": (filename, content, "application/octet-stream")}
    return client.post(PREVIEW_URL, files=files, data=data)


def test_i01_normal_csv_preview(client, seeded_user):
    response = post_preview(client, build_csv(12), mapping={"units": {"distance": "km"}})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["detected_format"] == "csv"
    assert body["encoding"] == "utf-8"
    assert body["total_rows"] == 12
    assert len(body["sample_rows"]) == 12
    assert body["mapping"] == {
        "started_at": "开始时间",
        "activity_type": "类型",
        "duration_s": "时长",
        "distance_m": "距离",
        "avg_hr": "平均心率",
    }
    assert any("距离按" in issue["message"] and issue["row"] == 0 for issue in body["issues"])


def test_i01b_outer_quoted_garmin_csv_uses_manual_aliases(client, seeded_user):
    """真实 Garmin 表头（活动类型/日期/距离/时间）经外层引号兼容后可直接预览。"""
    content = (
        '"活动类型,日期,距离,时间,平均心率"\n'
        '"跑步,2026-11-01 07:30:00,""5,000"",""30:00"",""148"""\n'
        '"跑步,2026-11-02 07:30:00,""6,010"",""33:00"",""152"""\n'
    ).encode("utf-8")
    response = post_preview(client, content, mapping={"units": {"distance": "m"}})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total_rows"] == 2
    assert body["mapping"] == {
        "started_at": "日期",
        "activity_type": "活动类型",
        "duration_s": "时间",
        "distance_m": "距离",
        "avg_hr": "平均心率",
    }
    assert not [issue for issue in body["issues"] if issue["level"] == "error"]


def test_i02_preview_writes_nothing(client, db, seeded_user):
    before = (
        db.query(Activity).count(),
        db.query(ActivitySource).count(),
        db.query(SyncJob).count(),
    )
    response = post_preview(client, build_csv(5), mapping={"units": {"distance": "km"}})
    assert response.status_code == 200
    after = (
        db.query(Activity).count(),
        db.query(ActivitySource).count(),
        db.query(SyncJob).count(),
    )
    assert before == after


def test_i02b_preview_row_normalization_receives_resolved_offset(client, db, seeded_user, monkeypatch):
    """S1 / C-6：预览逐行标准化必须收到已解析偏移（与执行链路同口径），且仍零写入。"""
    from app.services.normalization import NormalizationService

    captured: list[int] = []
    original = NormalizationService.normalize

    def spy(self, raw, **kwargs):
        captured.append(kwargs.get("tz_offset_min"))
        return original(self, raw, **kwargs)

    monkeypatch.setattr(NormalizationService, "normalize", spy)

    before = (
        db.query(Activity).count(),
        db.query(ActivitySource).count(),
        db.query(SyncJob).count(),
    )
    response = post_preview(client, build_csv(3), mapping={"units": {"distance": "km"}})
    assert response.status_code == 200, response.text

    # 档案无时区 → 解析结果回退 480；每一行都必须显式收到该值
    assert captured and set(captured) == {480}

    after = (
        db.query(Activity).count(),
        db.query(ActivitySource).count(),
        db.query(SyncJob).count(),
    )
    assert before == after


def test_i03_bad_row_reports_row_number_and_field(client, seeded_user):
    response = post_preview(client, build_csv(5, bad_duration_row=3), mapping={"units": {"distance": "km"}})
    assert response.status_code == 200
    body = response.json()
    row_errors = [issue for issue in body["issues"] if issue["level"] == "error" and issue["row"] == 3]
    assert row_errors, body["issues"]
    assert row_errors[0]["field"] == "duration_s"


def test_i04_missing_required_columns(client, seeded_user):
    response = post_preview(client, build_csv(3, with_distance=False), mapping={"units": {"distance": "km"}})
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "IMPORT_REQUIRED_COLUMNS_MISSING"
    assert "distance_m" in body["detail"]["missing"]


def test_i05_file_too_large(client, seeded_user, monkeypatch):
    monkeypatch.setattr(get_settings(), "IMPORT_MAX_FILE_MB", 1)
    big = ("开始时间,距离,时长\n" + "2026-11-01 07:30:00,5.0,30:00\n" * 40_000).encode("utf-8")
    assert len(big) > 1024 * 1024
    response = post_preview(client, big, mapping={"units": {"distance": "km"}})
    assert response.status_code == 413, response.text
    assert response.json()["code"] == "IMPORT_FILE_TOO_LARGE"


def test_i06_empty_file(client, seeded_user):
    response = post_preview(client, b"")
    assert response.status_code == 422
    assert response.json()["code"] == "IMPORT_EMPTY_FILE"


def test_i07_unsupported_content(client, seeded_user):
    response = post_preview(client, b"hello world\nnothing structured\n", filename="notes.txt")
    assert response.status_code == 422
    assert response.json()["code"] == "IMPORT_UNSUPPORTED_FORMAT"


def test_i08_format_override_beats_extension(client, seeded_user):
    payload = json.dumps([{"日期": "2026-11-01 07:30:00", "距离": 5, "时长": "30:00"}], ensure_ascii=False)
    response = post_preview(client, payload.encode("utf-8"), filename="data.txt", format_hint="json")
    assert response.status_code == 200, response.text
    assert response.json()["detected_format"] == "json"


def test_i09_unit_not_confirmed_then_confirmed(client, seeded_user):
    first = post_preview(client, build_csv(3))
    assert first.status_code == 200
    assert any(
        issue["level"] == "error" and issue["field"] == "distance_m" for issue in first.json()["issues"]
    )

    second = post_preview(client, build_csv(3), mapping={"units": {"distance": "km"}})
    assert second.status_code == 200
    assert not any(
        issue["level"] == "error" and issue["field"] == "distance_m" for issue in second.json()["issues"]
    )


def test_i09b_mapping_override_changes_result(client, seeded_user):
    content = "日期,开始时间,距离,时长\n2026-11-01,2026-11-02 07:30:00,5.0,30:00\n".encode("utf-8")
    auto = post_preview(client, content, mapping={"units": {"distance": "km"}})
    assert auto.status_code == 200
    assert auto.json()["mapping"]["started_at"] == "日期"

    overridden = post_preview(
        client,
        content,
        mapping={"units": {"distance": "km"}, "fields": {"started_at": "开始时间"}},
    )
    assert overridden.status_code == 200
    assert overridden.json()["mapping"]["started_at"] == "开始时间"


def test_i10_chinese_filename(client, seeded_user):
    response = post_preview(client, build_csv(3), filename="跑步记录.csv", mapping={"units": {"distance": "km"}})
    assert response.status_code == 200


def test_i11_import_task_status(client, db, seeded_user):
    source = sync_repo.create_data_source(
        seeded_user.id, db, source_type="manual", name="手动导入", status="connected", is_enabled=1
    )
    db.commit()
    job = sync_repo.create_sync_job(seeded_user.id, db, data_source_id=source.id, trigger_type="manual_import")
    db.commit()

    response = client.get(f"/api/v1/data/import/{job.id}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["task_id"] == str(job.id)
    assert body["sync_job_id"] == job.id
    assert body["trigger_type"] == "manual_import"
    assert body["status"] == "pending"
    assert body["created"] == 0


def test_i12_import_task_not_found(client, seeded_user):
    assert client.get("/api/v1/data/import/999999").status_code == 404
    assert client.get("/api/v1/data/import/not-a-number").status_code == 404


def test_i13_import_task_cross_user_isolation(client, db, seeded_user, second_user):
    other_source = sync_repo.create_data_source(
        second_user.id, db, source_type="manual", name="手动导入", status="connected", is_enabled=1
    )
    db.commit()
    other_job = sync_repo.create_sync_job(second_user.id, db, data_source_id=other_source.id, trigger_type="manual_import")
    db.commit()

    assert client.get(f"/api/v1/data/import/{other_job.id}").status_code == 404


def test_i14_issue_limit(client, seeded_user):
    content = ("开始时间,距离,时长\n" + "2026-11-01 07:30:00,5.0,abc\n" * 250).encode("utf-8")
    response = post_preview(client, content, mapping={"units": {"distance": "km"}})
    assert response.status_code == 200
    body = response.json()
    assert len(body["issues"]) == get_settings().IMPORT_ISSUE_LIMIT
    assert body["issues"][-1]["level"] == "info"
    assert "问题过多" in body["issues"][-1]["message"]


def test_i15_hr_out_of_range_is_row_field_warning_and_raw_sample_preserved(client, seeded_user):
    content = (
        "开始时间,类型,距离,时长,平均心率,最大心率\n"
        "2026-11-01 07:30:00,跑步,5.0,30:00,29,160\n"
        "2026-11-02 07:30:00,跑步,5.0,30:00,30,160\n"
        "2026-11-03 07:30:00,跑步,5.0,30:00,240,160\n"
        "2026-11-04 07:30:00,跑步,5.0,30:00,241,160\n"
        "2026-11-05 07:30:00,跑步,5.0,30:00,299,160\n"
    ).encode("utf-8")
    response = post_preview(client, content, mapping={"units": {"distance": "km"}})
    assert response.status_code == 200, response.text
    body = response.json()

    warnings = [
        issue for issue in body["issues"]
        if issue["level"] == "warning" and issue["field"] == "avg_hr"
    ]
    assert {issue["row"] for issue in warnings} == {1, 4, 5}
    assert all("30–240" in issue["message"] for issue in warnings)
    # 预览样本保留原始文本，不静默取整/替换。
    assert body["sample_rows"][0]["平均心率"] == "29"
    assert body["sample_rows"][3]["平均心率"] == "241"


@pytest.mark.parametrize("file_format", ["csv", "json"])
def test_hr_p1_preview_validates_selected_columns_only(client, seeded_user, file_format):
    rows = [
        {"started_at": "2026-11-02T00:00:00Z", "duration_s": 600, "distance_m": "1000m",
         "avg_hr": 150, "max_hr": 180, "pulse": 299, "peak": 241},
        {"started_at": "2026-11-03T00:00:00Z", "duration_s": 600, "distance_m": "1000m",
         "avg_hr": 299, "max_hr": 241, "pulse": 30, "peak": 240},
    ]
    if file_format == "csv":
        content = ("\n".join([",".join(rows[0])] + [",".join(map(str, row.values())) for row in rows])).encode()
        samples = [{field: str(value) for field, value in row.items()} for row in rows]
    else:
        content = json.dumps(rows).encode()
        samples = rows

    for fields, expected in (
        # 两个字段分别越界，且平均值高于最大值，保留既有行级冲突警告。
        ({"avg_hr": "pulse", "max_hr": "peak"}, [(1, "avg_hr"), (1, "max_hr"), (1, "row")]),
        ({"avg_hr": "", "max_hr": ""}, []),
    ):
        response = post_preview(client, content, filename=f"run.{file_format}", mapping={"fields": fields})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["sample_rows"] == samples
        for target, source in fields.items():
            assert body["mapping"].get(target) == (source or None)
        assert [(issue["row"], issue["field"]) for issue in body["issues"]
                if issue["level"] == "warning"] == expected


def test_hr_p1_json_preview_keeps_precision_until_validation(client, seeded_user):
    # 手写 JSON 数值，确保 Python 的构造过程没有预先将边界值舍入成 240。
    literals = ("240.0", "150.5", "240.00000000000001", "9007199254740993", "NaN", "Infinity", "1e309")
    prefix = '{"started_at":"2026-11-02T00:00:00Z","duration_s":600,"distance_m":"1000m","pulse":'
    content = ("[" + ",".join(prefix + literal + "}" for literal in literals) + "]").encode()
    response = post_preview(client, content, filename="run.json", mapping={"fields": {"avg_hr": "pulse"}})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total_rows"] == 7
    assert [(issue["row"], issue["field"]) for issue in body["issues"]
            if issue["level"] == "warning"] == [(row, "avg_hr") for row in range(2, 8)]
    samples = [row["pulse"] for row in body["sample_rows"]]
    assert samples == [240.0, 150.5, "240.00000000000001", "9007199254740993", "NaN", "Infinity", "1E+309"]


def test_hr_p1_csv_preview_reports_source_row_after_blank_record(client, seeded_user):
    content = b"started_at,duration_s,distance_m,pulse\n,,,\n2026-11-02T00:00:00Z,600,1000m,299\n"
    response = post_preview(client, content, mapping={"fields": {"avg_hr": "pulse"}})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total_rows"] == 1
    assert body["sample_rows"][0]["pulse"] == "299"
    assert [(issue["row"], issue["field"]) for issue in body["issues"]
            if issue["level"] == "warning"] == [(2, "avg_hr")]
