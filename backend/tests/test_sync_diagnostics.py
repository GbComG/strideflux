"""同步错误分类：类别必须互斥且能指导下一步动作（任务书 §11）。"""
from __future__ import annotations

import pytest

from app.services import sync_diagnostics as diag


@pytest.mark.parametrize("code,expected", [
    ("COROS_PROXY_UNAVAILABLE", diag.CONNECTION),
    ("MCP_CONNECT_FAILED", diag.CONNECTION),
    ("REQUEST_TIMEOUT", diag.CONNECTION),
    ("UNAUTHORIZED", diag.AUTH),
    ("TOKEN_EXPIRED", diag.AUTH),
    ("GATE_HEADER_INVALID", diag.SHAPE),      # 实测出现：连上了，但内容不合格
    ("T10_GATE_NOT_JSON", diag.SHAPE),        # 实测出现：指标接口返回非 JSON
    ("SCHEMA_HASH_MISMATCH", diag.SHAPE),
    ("RESULT_TRUNCATED", diag.PARTIAL),
    ("ACTIVITY_ENRICHMENT_PARTIAL", diag.PARTIAL),
    ("TRAINING_METRICS_PARTIAL", diag.PARTIAL),
    ("NO_RECORDS_PERSISTED", diag.EMPTY),
    ("ADAPTER_NOT_CONFIGURED", diag.INTERNAL),
])
def test_categories_cover_real_codes(code, expected):
    assert diag.categorize(code) == expected


def test_shape_is_never_reported_as_connection():
    """把"返回不合格"说成"断连"会让人一直查网络——这条是硬约束。"""
    assert diag.categorize("GATE_HEADER_INVALID") != diag.CONNECTION
    assert diag.categorize("T10_GATE_NOT_JSON") != diag.CONNECTION
    assert diag.diagnose("GATE_HEADER_INVALID").action_required is False
    assert diag.diagnose("COROS_PROXY_UNAVAILABLE").action_required is True


def test_success_and_empty_are_complete():
    ok = diag.diagnose(None, status="succeeded")
    assert ok.category == "ok" and ok.complete is True
    empty = diag.diagnose("NO_RECORDS_PERSISTED", status="failed")
    assert empty.category == diag.EMPTY
    assert empty.complete is True      # 没有数据不等于数据缺失


def test_partial_is_not_complete():
    for code in ("RESULT_TRUNCATED", "ACTIVITY_ENRICHMENT_PARTIAL", "TRAINING_METRICS_PARTIAL"):
        assert diag.diagnose(code, status="partial").complete is False


def test_label_carries_raw_code_for_support():
    text = diag.diagnose("GATE_HEADER_INVALID").label
    assert "GATE_HEADER_INVALID" in text and "不符合契约" in text
