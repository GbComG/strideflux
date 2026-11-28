"""A-05: simulation identity through public import and query APIs."""

import json

import pytest
from sqlalchemy import select

from app.models.activity import Activity, ActivitySource
from app.tools.registry import get_tool_registry
from app.core.context import UserContext

FROM_FILE = {
    "started_at": "2026-11-24T07:30:00+08:00",
    "activity_type": "running",
    "distance_m": "5000 m",
    "duration_s": 1200,
}


def upload(client, content, name, *, preview=False, dry_run=False):
    return client.post(
        "/api/v1/data/import" + ("/preview" if preview else ""),
        files={"file": (name, content, "application/octet-stream")},
        data={"dry_run": str(dry_run).lower()},
    )


@pytest.mark.parametrize("synthetic_first", [False, True])
def test_csv_simulation_identity_and_replay(client, db, seeded_user, synthetic_first):
    def body(flag):
        return ("started_at,activity_type,distance_m,duration_s,is_simulated\n"
                "2026-11-24T07:30:00+08:00,running,5000 m,1200," + flag + "\n").encode()

    files = [body("TRUE"), body("")] if synthetic_first else [body(""), body("TRUE")]
    for content in files:
        reply = upload(client, content, "activity.csv")
        assert reply.status_code == 202 and reply.json()["created"] == 1, reply.text
    for content in files:
        reply = upload(client, content, "activity.csv")
        assert reply.json()["created"] == 0 and reply.json()["skipped"] == 1, reply.text

    flags = [row.is_simulated for row in db.scalars(select(Activity).order_by(Activity.id))]
    assert flags == ([1, 0] if synthetic_first else [0, 1])
    ids = list(db.scalars(select(ActivitySource.source_record_id)))
    assert len(ids) == len(set(ids)) == 2
    default = client.get("/api/v1/activities").json()["items"]
    assert [row["is_simulated"] for row in default] == [False]
    explicit = client.get("/api/v1/activities", params={"include_simulated": True}).json()["items"]
    assert sorted(row["is_simulated"] for row in explicit) == [False, True]


@pytest.mark.parametrize("wrapper", ["activities", "items", "data"])
def test_json_synthetic_root_cannot_be_downgraded(client, db, seeded_user, wrapper):
    payload = {"synthetic": True, wrapper: [{**FROM_FILE, "is_simulated": False}]}
    encoded = json.dumps(payload).encode()
    response = upload(client, encoded, "activity.json", dry_run=True)
    assert response.status_code == 202 and response.json()["created"] == 1
    assert db.scalar(select(Activity)) is None
    response = upload(client, encoded, "activity.json")
    assert response.status_code == 202 and response.json()["created"] == 1
    assert db.scalar(select(Activity)).is_simulated == 1
    args = {"as_of": "2026-11-26T00:00:00+08:00", "distance": "5k"}
    result = get_tool_registry().execute("personal_best", UserContext(seeded_user.id), **args)
    assert result.ok and result.data["items"][0]["best"] is None


def test_json_row_flag_and_invalid_flag_are_explicit(client, db, seeded_user):
    invalid = {**FROM_FILE, "is_simulated": "maybe"}
    preview = upload(client, json.dumps([invalid]).encode(), "activity.json", preview=True)
    assert preview.status_code == 200
    assert any(i["field"] == "is_simulated" and i["level"] == "error" for i in preview.json()["issues"])
    rows = [{**FROM_FILE, "is_simulated": True}, invalid]
    response = upload(client, json.dumps(rows).encode(), "activity.json")
    assert response.status_code == 202 and response.json()["created"] == 1 and response.json()["skipped"] == 1
    assert response.json()["errors"][0]["row"] == 2
    assert [row.is_simulated for row in db.scalars(select(Activity))] == [1]


def test_invalid_json_root_does_not_write(client, db, seeded_user):
    payload = {"synthetic": "true", "activities": [FROM_FILE]}
    for preview in (True, False):
        assert upload(client, json.dumps(payload).encode(), "activity.json", preview=preview).status_code == 422
    assert db.scalar(select(Activity)) is None


@pytest.mark.parametrize("fmt", ["csv", "json"])
def test_explicit_simulated_export_retains_identity_on_reimport(client, db, seeded_user, fmt):
    initial = {
        **FROM_FILE, "distance_m": 5000, "is_simulated": True,
    }
    created = client.post("/api/v1/activities", json=initial)
    assert created.status_code == 201, created.text
    export = client.get("/api/v1/data/export", params={"format": fmt, "include_simulated": True})
    assert export.status_code == 200, export.text
    response = client.post("/api/v1/data/import",
                           data={"mapping": json.dumps({"units": {"distance": "m"}})},
                           files={"file": ("export." + fmt, export.content)})
    assert response.status_code == 202 and response.json()["created"] == 1, response.text
    assert [row.is_simulated for row in db.scalars(select(Activity))] == [1, 1]

