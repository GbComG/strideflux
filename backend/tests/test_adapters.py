"""适配器契约：Manual / Mock 可跑，COROS / Garmin 明确待验证。"""

from __future__ import annotations

import pytest

from app.adapters import adapter_types, get_adapter
from app.adapters.base import AdapterError, PageCursor, SourceAdapter, SourceConfig
from app.adapters.coros import CorosMCPAdapter
from app.adapters.garmin import GarminMCPAdapter
from app.adapters.manual import ManualAdapter
from app.adapters.mock import MockAdapter, _default_records


def test_adapter_registry_covers_four_sources():
    assert adapter_types() == ["coros_mcp", "garmin_mcp", "manual", "mock"]
    for source_type in adapter_types():
        assert isinstance(get_adapter(source_type), SourceAdapter)


def test_manual_adapter_paginates_500_rows():
    rows = [
        {"source_record_id": f"r{i}", "started_at": "2026-11-01 07:00:00", "activity_type": "running",
         "duration": "30:00", "distance": "5.0"}
        for i in range(12)
    ]
    adapter = ManualAdapter(rows)
    cfg = SourceConfig(source_type="manual")
    page = adapter.fetch_page(cfg, None, None, None)
    assert len(page.records) == 12
    assert page.has_more is False
    caps = adapter.list_capabilities(cfg)
    assert caps.supports_incremental is True
    assert caps.page_size_max == 500
    assert adapter.test_connection(cfg).reachable is True


def test_manual_adapter_normalizes_row():
    adapter = ManualAdapter([{"source_record_id": "r1"}])
    record = adapter.normalize(
        {
            "source_record_id": "r1",
            "date": "2026-11-01 07:00:00",
            "type": "跑步",
            "distance": "5.0",
            "duration": "30:00",
        }
    )
    assert record.activity_type == "running"
    assert record.distance_m == 5000.0


def test_mock_adapter_is_marked_simulated_and_can_inject_errors():
    adapter = MockAdapter()
    cfg = SourceConfig(source_type="mock")
    page = adapter.fetch_page(cfg, None, None, None)
    assert page.server_meta["simulated"] is True
    assert all(rec["is_simulated"] for rec in _default_records())
    assert page.has_more is True  # 默认 5 条 / 每页 2 条

    broken = MockAdapter(fail_on_page=0)
    with pytest.raises(AdapterError):
        broken.fetch_page(cfg, PageCursor(), None, None)

    down = MockAdapter(unreachable=True)
    assert down.test_connection(cfg).reachable is False
    with pytest.raises(AdapterError):
        down.fetch_page(cfg, None, None, None)


def test_coros_adapter_is_explicitly_unverified():
    adapter = CorosMCPAdapter()
    cfg = SourceConfig(source_type="coros_mcp")
    result = adapter.test_connection(cfg)
    # Phase 2：未授权时不得声称已连接、不得声称工具已验证
    assert result.reachable is False
    assert result.authenticated is False
    assert "未验证" in result.message
    caps = adapter.list_capabilities(cfg)
    assert caps.tools == []  # 未授权不猜测工具名
    assert caps.notes and "未验证" in caps.notes[0]
    with pytest.raises(AdapterError):
        adapter.fetch_page(cfg, None, None, None)


def test_garmin_adapter_records_environment_hint_but_not_verified():
    adapter = GarminMCPAdapter()
    cfg = SourceConfig(source_type="garmin_mcp", options={"endpoint": "http://127.0.0.1:8765/mcp"})
    result = adapter.test_connection(cfg)
    assert result.reachable is False
    assert result.details["verified"] is False
    assert "127.0.0.1:8765" in result.message
    assert adapter.list_capabilities(cfg).tools == []
    with pytest.raises(AdapterError):
        adapter.normalize({})
