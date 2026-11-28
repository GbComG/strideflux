from copy import deepcopy

import pytest

from app.core.context import UserContext, get_user_context

_URL = "/api/v1/agent/plans/preview"
_MEMORY = "/api/v1/agent/memory"


@pytest.fixture
def draft():
    return {
        "title": "  跑步周草案  ",
        "weeks": [{
            "week_start": "2026-12-01", "week_end": "2026-12-07", "volume_target_m": 18000,
            "sessions": [
                {"session_date": "2026-12-02", "session_type": "running", "target_distance_m": 6000},
                {"session_date": "2026-12-04", "session_type": "rest"},
                {"session_date": "2026-12-05", "session_type": "cycling", "target_distance_m": 10000},
            ],
        }],
    }


def test_preview_summarizes_draft_distances_and_preserves_unknown(client, seeded_user, draft):
    response = client.post(_URL, json=draft)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["state"] == "draft"
    assert data["draft"]["title"] == "跑步周草案"
    assert (data["start_date"], data["end_date"]) == ("2026-12-01", "2026-12-07")
    assert data["weeks"] == [{
        "week_index": 1, "week_start": "2026-12-01", "week_end": "2026-12-07",
        "scheduled_sessions": 2, "rest_sessions": 1, "volume_target_m": 18000,
        "planned_running_distance_m": 6000, "difference_to_volume_target_m": 12000,
    }]
    draft["weeks"][0]["sessions"][0].pop("target_distance_m")
    week = client.post(_URL, json=draft).json()["weeks"][0]
    assert week["planned_running_distance_m"] is None and week["difference_to_volume_target_m"] is None


@pytest.mark.parametrize("issue", ["out_of_week", "rest_target", "overlap", "gap", "user_scope", "numeric_date"])
def test_preview_rejects_ambiguous_or_invalid_draft(client, seeded_user, draft, issue):
    if issue == "out_of_week":
        draft["weeks"][0]["sessions"][0]["session_date"] = "2026-11-30"
    elif issue == "rest_target":
        draft["weeks"][0]["sessions"][1]["target_distance_m"] = 1000
    elif issue in {"overlap", "gap"}:
        duplicate = deepcopy(draft["weeks"][0])
        duplicate.update(
            week_start="2026-12-07" if issue == "overlap" else "2026-12-09",
            week_end="2026-12-13", sessions=[],
        )
        draft["weeks"].append(duplicate)
    elif issue == "user_scope":
        draft["user_id"] = 1
    else:
        draft["weeks"][0]["sessions"][0]["session_date"] = 0
    assert client.post(_URL, json=draft).status_code == 422


def test_preview_only_uses_own_current_confirmed_goal(client, seeded_user, second_user, monkeypatch, draft):
    created = client.post(_MEMORY, json={"kind": "goal", "draft": {"title": "目标", "goal_type": "performance"}})
    assert created.status_code == 201
    goal = created.json()
    draft["goal_id"] = goal["id"]
    own = client.post(_URL, json=draft)
    assert own.status_code == 200 and own.json()["goal_version"] == 1
    with monkeypatch.context() as ctx:
        ctx.setitem(client.app.dependency_overrides, get_user_context, lambda: UserContext(second_user.id))
        foreign = client.post(_URL, json=draft)
        missing = client.post(_URL, json={**draft, "goal_id": 999999})
        assert foreign.status_code == missing.status_code == 404
        assert foreign.json()["message"] == missing.json()["message"]

    changed = client.post(f"{_MEMORY}/goal/{goal['id']}/decision", json={
        "action": "edit", "draft": {"title": "已修订目标", "goal_type": "performance"},
    })
    assert changed.status_code == 200
    assert client.post(_URL, json=draft).status_code == 404
    new = client.post(_URL, json={**draft, "goal_id": changed.json()["id"]})
    assert new.status_code == 200 and new.json()["goal_version"] == 2

