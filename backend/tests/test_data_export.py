"""数据导出（P2-T12）：CSV / JSON、按用户隔离、导出→导入往返一致。"""

from __future__ import annotations

import io

from app.models.activity import Activity

PAYLOAD = {
    "activity_type": "running",
    "started_at": "2026-11-01T07:30:00+08:00",
    "duration_s": 1800,
    "distance_m": 5000,
    "avg_hr": 148,
    "max_hr": 172,
    "title": "晨跑 5K",
}


def _create(client, **overrides):
    payload = {**PAYLOAD, **overrides}
    response = client.post("/api/v1/activities", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def test_export_csv_has_headers_and_rows(client, seeded_user):
    _create(client)
    response = client.get("/api/v1/data/export", params={"format": "csv"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    text = response.content.decode("utf-8-sig")
    lines = text.strip().splitlines()
    assert lines[0].split(",")[:3] == ["开始时间", "运动类型", "距离(m)"]
    assert len(lines) == 2
    assert "2026-11-01 07:30:00+0800" in lines[1]
    assert "00:30:00" in lines[1]


def test_export_csv_round_trip_imports_back(client, db, seeded_user):
    _create(client)
    _create(client, started_at="2026-11-03T07:00:00+08:00", title="第二次")
    exported = client.get("/api/v1/data/export", params={"format": "csv"})
    assert exported.status_code == 200

    # 导出文件必须能被导入链路原样读回（表头别名 + 距离单位后缀 + HH:MM:SS 时长）。
    preview = client.post(
        "/api/v1/data/import/preview",
        files={"file": ("export.csv", exported.content, "text/csv")},
        data={"format": "csv"},
    )
    assert preview.status_code == 200, preview.text
    preview_body = preview.json()
    assert preview_body["total_rows"] == 2
    assert [issue for issue in preview_body["issues"] if issue["level"] == "error"] == []

    imported = client.post(
        "/api/v1/data/import",
        files={"file": ("export.csv", exported.content, "text/csv")},
        data={"format": "csv"},
    )
    assert imported.status_code == 202, imported.text
    body = imported.json()
    assert body["status"] == "succeeded"
    assert body["created"] == 2
    assert body["failed"] == 0


def test_export_json_lists_activity_fields(client, db, seeded_user):
    created = _create(client)
    response = client.get("/api/v1/data/export", params={"format": "json"})
    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 1
    assert payload[0]["id"] == created["id"]
    assert payload[0]["distance_m"] == 5000.0
    assert payload[0]["duration_s"] == 1800
    assert payload[0]["title"] == "晨跑 5K"


def test_export_respects_user_scope_and_deleted(client, db, seeded_user, second_user):
    db.add(
        Activity(
            user_id=2,
            activity_type="running",
            started_at=__import__("datetime").datetime(2026, 11, 2, 0, 0, 0),
            tz_offset_min=480,
            duration_s=600,
            distance_m=2000,
            is_simulated=0,
            is_manual_edited=0,
        )
    )
    db.commit()
    response = client.get("/api/v1/data/export", params={"format": "json"})
    assert response.status_code == 200
    assert response.json() == []


def test_export_rejects_bad_format_and_half_range(client, seeded_user):
    assert client.get("/api/v1/data/export", params={"format": "zip"}).status_code == 422
    response = client.get(
        "/api/v1/data/export", params={"format": "csv", "start": "2026-11-01T00:00:00+08:00"}
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
