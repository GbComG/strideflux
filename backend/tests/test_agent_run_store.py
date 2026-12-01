"""run 快照库与重启恢复测试。"""

from __future__ import annotations

from app.services.agent_facade import AgentFacade
from app.services.agent_run_store import AgentRunStore, mark_interrupted


def _snapshot(run_id: str, status: str = "completed") -> dict:
    return {
        "run_id": run_id, "session_id": "s", "status": status,
        "finish_reason": "completed" if status == "completed" else None,
        "final_text": "本周 43.34 km", "error": None,
        "events": [{"type": "run_started"}, {"type": "answer", "text": "本周 43.34 km"}],
    }


def test_store_roundtrip_and_recent_order(tmp_path):
    store = AgentRunStore(tmp_path)
    store.save(_snapshot("r1"))
    store.save(_snapshot("r2", status="failed"))

    assert store.load("r1")["final_text"] == "本周 43.34 km"
    recent = store.recent(2)
    assert {item["run_id"] for item in recent} == {"r1", "r2"}


def test_store_rejects_path_traversal(tmp_path):
    store = AgentRunStore(tmp_path)
    store.save({"run_id": "../evil", "status": "completed", "events": []})
    assert list(tmp_path.glob("*.json")), "文件名应被清洗到目录内"
    assert not (tmp_path.parent / "evil.json").exists()


def test_unfinished_run_is_marked_interrupted():
    marked = mark_interrupted(_snapshot("r3", status="running"))
    assert marked["status"] == "interrupted"
    assert marked["finish_reason"] == "interrupted"
    assert "重启" in marked["error"]

    done = mark_interrupted(_snapshot("r4"))
    assert done["status"] == "completed"


def test_facade_restores_run_from_store_after_restart(tmp_path):
    store = AgentRunStore(tmp_path)
    store.save(_snapshot("r9", status="running"))

    fresh = AgentFacade()          # 模拟进程重启：内存里没有任何 run
    fresh.attach_store(store)

    restored = fresh.get("r9")
    assert restored is not None
    assert restored.status == "interrupted"   # 不伪装成仍在运行
    assert restored.final_text == "本周 43.34 km"
    assert any(event["type"] == "answer" for event in restored.snapshot()["events"])


def test_facade_recent_runs_reads_store(tmp_path):
    store = AgentRunStore(tmp_path)
    store.save(_snapshot("ra"))
    store.save(_snapshot("rb", status="failed"))
    facade = AgentFacade()
    facade.attach_store(store)
    ids = {item["run_id"] for item in facade.recent_runs(5)}
    assert ids == {"ra", "rb"}
