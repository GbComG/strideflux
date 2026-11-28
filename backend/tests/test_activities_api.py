"""训练记录最小 CRUD + 分页 + 统一错误结构。"""

from __future__ import annotations

import pytest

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


def test_create_activity_returns_derived_pace(client, seeded_user):
    body = _create(client)
    assert body["id"] >= 1
    assert body["distance_m"] == 5000.0
    assert body["avg_pace_s_per_km"] == 360.0  # 1800s / 5km
    assert body["is_simulated"] is False
    assert body["is_manual_edited"] is False
    # 带时区的入参被换算成 UTC 存储
    assert body["started_at"].startswith("2026-10-31T23:30:00")


def test_create_requires_timezone(client, seeded_user):
    response = client.post("/api/v1/activities", json={**PAYLOAD, "started_at": "2026-11-01T07:30:00"})
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert body["request_id"]


def test_list_pagination_and_total(client, seeded_user):
    for i in range(3):
        _create(client, title=f"run-{i}", started_at=f"2026-11-0{i + 1}T07:00:00+08:00")
    response = client.get("/api/v1/activities", params={"page": 1, "page_size": 2})
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert len(body["items"]) == 2
    assert body["page"] == 1 and body["page_size"] == 2
    # 默认按 started_at 倒序
    assert body["items"][0]["title"] == "run-2"


def test_list_filters(client, seeded_user):
    _create(client, title="long", distance_m=21000)
    _create(client, title="short", distance_m=3000)
    response = client.get("/api/v1/activities", params={"distance_min": 10000})
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["title"] == "long"

    response = client.get("/api/v1/activities", params={"q": "short"})
    assert response.json()["total"] == 1


def test_page_size_upper_bound_enforced(client, seeded_user):
    response = client.get("/api/v1/activities", params={"page_size": 500})
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_get_detail_and_missing_fields(client, seeded_user):
    created = _create(client)
    response = client.get(f"/api/v1/activities/{created['id']}")
    assert response.status_code == 200
    body = response.json()
    assert "avg_hr" in body["available_fields"]
    assert "calories" in body["missing_fields"]
    assert body["hr_zones"] is None  # 未配置生理基线时不臆造区间


def test_patch_marks_manual_edited(client, seeded_user):
    created = _create(client)
    response = client.patch(f"/api/v1/activities/{created['id']}", json={"title": "改过", "distance_m": 10000})
    assert response.status_code == 200
    body = response.json()
    assert body["title"] == "改过"
    assert body["is_manual_edited"] is True
    assert body["avg_pace_s_per_km"] == 180.0  # 1800s / 10km 重算


_REQUIRED_ACTIVITY_JSON = (
    '"activity_type":"running","started_at":"2026-11-01T07:30:00+08:00",'
    '"duration_s":1800.0,"distance_m":5000.25,'
)
_INVALID_HR = object()


@pytest.mark.parametrize("method", ["POST", "PATCH"])
@pytest.mark.parametrize("field", ["avg_hr", "max_hr"])
@pytest.mark.parametrize(
    ("literal", "expected"),
    [
        ("29", _INVALID_HR),
        ("29.999999999999999", _INVALID_HR),
        ("30", 30),
        ("30.0", 30),
        ("30.00000000000001", _INVALID_HR),
        ("150.5", _INVALID_HR),
        ("239.99999999999999", _INVALID_HR),
        ("240", 240),
        ("240.0", 240),
        ("240.00000000000001", _INVALID_HR),
        ("241", _INVALID_HR),
        ("299", _INVALID_HR),
        ("3e1", 30),
        ("1e309", _INVALID_HR),
        ("1e999999999999999999999", _INVALID_HR),
        ("null", None),
    ],
)
def test_activity_write_hr_raw_json_matrix(client, seeded_user, method, field, literal, expected):
    url = "/api/v1/activities"
    if method == "PATCH":
        url += f"/{_create(client)['id']}"
    base = _REQUIRED_ACTIVITY_JSON if method == "POST" else ""
    response = client.request(
        method, url, content=f'{{{base}"{field}":{literal}}}'.encode(),
        headers={"Content-Type": "application/json"},
    )
    other_field = "max_hr" if field == "avg_hr" else "avg_hr"
    if expected is _INVALID_HR:
        assert response.status_code == 422, response.text
        error = response.json()
        assert error["code"] == "VALIDATION_ERROR"
        assert [issue["loc"] for issue in error["detail"]] == [["body", field]]
        if method == "PATCH":
            readback = client.get(url).json()
            assert {key: readback[key] for key in ("avg_hr", "max_hr")} == {"avg_hr": 148, "max_hr": 172}
        else:
            assert client.get(url).json()["total"] == 0
        return

    assert response.status_code == (201 if method == "POST" else 200), response.text
    body = response.json()
    assert body["distance_m"] == (5000.25 if method == "POST" else 5000)
    assert body["duration_s"] == 1800
    readback = client.get(f"/api/v1/activities/{body['id']}")
    assert readback.status_code == 200, readback.text
    for record in (body, readback.json()):
        assert record[field] == expected and type(record[field]) is type(expected)
        assert record[other_field] == (PAYLOAD[other_field] if method == "PATCH" else None)


def test_activity_write_hr_both_fields_and_patch_without_hr(client, seeded_user, db):
    headers = {"Content-Type": "application/vnd.runnerdata+json"}
    invalid_create = client.post(
        "/api/v1/activities",
        content=f'{{{_REQUIRED_ACTIVITY_JSON}"avg_hr":29.999999999999999,"max_hr":240.00000000000001}}'.encode(),
        headers=headers,
    )
    assert invalid_create.status_code == 422, invalid_create.text
    assert {tuple(issue["loc"]) for issue in invalid_create.json()["detail"]} == {
        ("body", "avg_hr"), ("body", "max_hr"),
    }
    assert client.get("/api/v1/activities").json()["total"] == 0

    created = client.post(
        "/api/v1/activities",
        content=f'{{{_REQUIRED_ACTIVITY_JSON}"avg_hr":30.0,"max_hr":240.0}}'.encode(),
        headers=headers,
    )
    assert created.status_code == 201, created.text
    activity_id = created.json()["id"]
    url = f"/api/v1/activities/{activity_id}"
    rejected = client.patch(
        url, content=b'{"title":"must not be saved","avg_hr":239.99999999999999,"max_hr":240.00000000000001}',
        headers=headers,
    )
    assert rejected.status_code == 422, rejected.text
    assert {tuple(issue["loc"]) for issue in rejected.json()["detail"]} == {("body", "avg_hr"), ("body", "max_hr")}
    readback = client.get(url).json()
    assert (readback["avg_hr"], readback["max_hr"], readback["title"]) == (30, 240, None)
    updated = client.patch(url, content=b'{"avg_hr":160.0,"max_hr":180.0}', headers=headers)
    assert updated.status_code == 200, updated.text
    assert (updated.json()["avg_hr"], updated.json()["max_hr"]) == (160, 180)
    other_update = client.patch(url, content=b'{"title":"updated","distance_m":4500.25,"duration_s":900.0}',
                                headers=headers)
    assert other_update.status_code == 200, other_update.text
    readback = client.get(url).json()
    assert (readback["title"], readback["distance_m"], readback["duration_s"]) == ("updated", 4500.25, 900)
    assert (readback["avg_hr"], readback["max_hr"]) == (160, 180)
    saved = db.get(Activity, activity_id)
    assert (saved.avg_hr, saved.max_hr) == (160, 180)
    assert type(saved.avg_hr) is int and type(saved.max_hr) is int


@pytest.mark.parametrize("method", ["POST", "PATCH"])
def test_activity_write_hr_keeps_json_error_contract(client, seeded_user, method):
    url = "/api/v1/activities"
    if method == "PATCH":
        url += f"/{_create(client)['id']}"
    response = client.request(method, url, content=b'{"avg_hr":', headers={"Content-Type": "application/json"})
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert response.json()["detail"][0]["type"] == "json_invalid"


def test_activity_write_hr_openapi_keeps_nullable_integer_fields(client):
    schema = client.get("/openapi.json").json()
    for path, method, request_model, status_code in (
        ("/api/v1/activities", "post", "ActivityCreate", "201"),
        ("/api/v1/activities/{activity_id}", "patch", "ActivityPatch", "200"),
    ):
        operation = schema["paths"][path][method]
        request_body = operation["requestBody"]
        assert request_body["required"] is True
        assert request_body["content"]["application/json"]["schema"]["$ref"] == (
            f"#/components/schemas/{request_model}"
        )
        response_body = operation["responses"][status_code]["content"]["application/json"]["schema"]
        assert response_body["$ref"] == "#/components/schemas/ActivityOut"
        fields = schema["components"]["schemas"][request_model]["properties"]
        for field in ("avg_hr", "max_hr"):
            assert fields[field]["anyOf"] == [{"type": "integer", "minimum": 30, "maximum": 240}, {"type": "null"}]


def test_patch_404_for_unknown_id(client, seeded_user):
    response = client.patch("/api/v1/activities/9999", json={"title": "x"})
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_soft_delete_hides_record(client, seeded_user):
    created = _create(client)
    assert client.delete(f"/api/v1/activities/{created['id']}").status_code == 204
    assert client.get(f"/api/v1/activities/{created['id']}").status_code == 404
    assert client.get("/api/v1/activities").json()["total"] == 0


def test_simulated_records_excluded_by_default(client, seeded_user):
    _create(client, title="real", is_simulated=False)
    _create(client, title="mock", is_simulated=True)
    assert client.get("/api/v1/activities").json()["total"] == 1
    assert client.get("/api/v1/activities", params={"include_simulated": "true"}).json()["total"] == 2
