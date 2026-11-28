from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.adapters import coros_mcp_client, garmin_mcp_client
from scripts import v1_acceptance_cli


def _patch_evidence(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(v1_acceptance_cli, "acceptance_evidence_root", lambda: tmp_path)

    class _FakeEvidence:
        def __init__(self, root: Path):
            self.root = root

        def preflight(self) -> str:
            return "123:456"

    monkeypatch.setattr(v1_acceptance_cli, "AcceptanceEvidence", _FakeEvidence)


def test_v1_acceptance_cli_garmin_g1_builds_exact_approval(tmp_path: Path, monkeypatch):
    captured: dict = {}
    _patch_evidence(monkeypatch, tmp_path)

    def fake_audit(*, approval, evidence_directory, access_token=None):
        captured["approval"] = approval
        captured["evidence_directory"] = evidence_directory
        captured["access_token"] = access_token
        return {"state": "review_required", "tool": approval.tool, "approval_consumed": True}

    monkeypatch.setattr(v1_acceptance_cli, "audit_acceptance_tool", fake_audit)

    rc = v1_acceptance_cli.main(["--tool", "get_activities_by_date"])
    assert rc == 0
    approval = captured["approval"]
    assert approval.tool == "get_activities_by_date"
    assert approval.operation == "v1_acceptance:get_activities_by_date"
    assert approval.endpoint == garmin_mcp_client.DEFAULT_ENDPOINT
    assert approval.max_calls == 1
    assert approval.evidence_directory == str(tmp_path)
    assert approval.evidence_identity == "123:456"
    assert json.loads(approval.arguments_json) == {
        "start_date": "2026-10-06",
        "end_date": "2026-10-06",
        "page": 0,
        "page_size": 1,
        "activity_type": "running",
    }
    assert captured["access_token"] is None


def test_v1_acceptance_cli_coros_reuses_oauth_token_without_prompting(
    tmp_path: Path, monkeypatch, capsys
):
    """COROS 令牌必须来自既有 OAuth/DPAPI 存储，且不得要求任何交互输入。"""
    captured: dict = {}
    _patch_evidence(monkeypatch, tmp_path)
    monkeypatch.setattr(
        v1_acceptance_cli, "resolve_coros_access_token", lambda source_id=None: "oauth-access-token"
    )

    def forbidden_input(*_args, **_kwargs):  # pragma: no cover - 触发即失败
        raise AssertionError("Stage A 入口不应再提示输入 Token")

    monkeypatch.setattr("builtins.input", forbidden_input)

    def fake_audit(*, approval, evidence_directory, access_token=None):
        captured["approval"] = approval
        captured["access_token"] = access_token
        return {"state": "review_required", "tool": approval.tool, "approval_consumed": True}

    monkeypatch.setattr(v1_acceptance_cli, "audit_acceptance_tool", fake_audit)

    rc = v1_acceptance_cli.main(["--tool", "querySleepOverview"])

    assert rc == 0
    assert captured["access_token"] == "oauth-access-token"
    assert captured["approval"].endpoint == coros_mcp_client.DEFAULT_MCP_URL
    assert json.loads(captured["approval"].arguments_json) == {
        "startDate": "20260922", "endDate": "20260927",
    }
    # 令牌不得出现在任何输出里
    out, err = capsys.readouterr()
    assert "oauth-access-token" not in out and "oauth-access-token" not in err


def test_v1_acceptance_cli_coros_unauthorized_exits_before_any_evidence(
    tmp_path: Path, monkeypatch, capsys
):
    """未授权时给出一次性浏览器授权指引并退出，不创建审批、不写证据。"""
    _patch_evidence(monkeypatch, tmp_path)

    def unavailable(source_id=None):
        raise v1_acceptance_cli.CorosAuthUnavailable("COROS 尚未授权", code="AUTH_REQUIRED")

    monkeypatch.setattr(v1_acceptance_cli, "resolve_coros_access_token", unavailable)

    def forbidden_audit(**_kwargs):  # pragma: no cover - 触发即失败
        raise AssertionError("未授权时不得进入审批/取证流程")

    monkeypatch.setattr(v1_acceptance_cli, "audit_acceptance_tool", forbidden_audit)

    rc = v1_acceptance_cli.main(["--tool", "querySleepHrv"])

    assert rc == 3
    _out, err = capsys.readouterr()
    assert "AUTH_REQUIRED" in err
    assert "127.0.0.1:8765" in err and "连接 COROS" in err
    assert "浏览器" in err


def test_v1_acceptance_cli_coros_ambiguous_source_requires_source_id(
    tmp_path: Path, monkeypatch, capsys
):
    _patch_evidence(monkeypatch, tmp_path)

    def ambiguous(source_id=None):
        raise v1_acceptance_cli.CorosAuthUnavailable("存在多个 COROS 数据源", code="SOURCE_AMBIGUOUS")

    monkeypatch.setattr(v1_acceptance_cli, "resolve_coros_access_token", ambiguous)
    monkeypatch.setattr(
        v1_acceptance_cli, "audit_acceptance_tool",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("不应进入审批")),
    )

    rc = v1_acceptance_cli.main(["--tool", "queryFitnessAssessmentOverview"])

    assert rc == 3
    assert "SOURCE_AMBIGUOUS" in capsys.readouterr().err


def test_v1_acceptance_cli_rejects_unknown_or_incomplete_args():
    assert v1_acceptance_cli.main(["--tool", "not_a_real_tool"]) == 2
    assert v1_acceptance_cli.main(["--tool", "get_activity"]) == 2
    assert v1_acceptance_cli.main(["--tool", "get_activities_by_date", "--ttl-minutes", "0"]) == 2
