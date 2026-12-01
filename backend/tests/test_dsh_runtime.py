"""DSH 托管层测试：用假运行时验证握手、事件、审批回灌、关闭与 patch 生成。

不依赖官方 dsh、不联网、不产生模型费用。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest
import yaml

from app.services.dsh_profile import (
    STRIDEFLUX_PRESET,
    build_patch,
    default_patch_path,
    internal_server,
    write_patch,
)
from app.services.dsh_runtime import DshRuntime, DshRuntimeError

FIXTURES = Path(__file__).resolve().parent / "fixtures"
FAKE = FIXTURES / "fake_dsh.py"


def _fake_cmd() -> str:
    return sys.executable


def _runtime(tmp_path: Path, **kwargs) -> DshRuntime:
    defaults = dict(
        home=tmp_path / "dshhome",
        workspace=tmp_path / "ws",
        dsh_bin=_fake_cmd(),
        extra_env={"FAKE_DSH_MODE": "normal", "FAKE_DSH_OUTCOME_FILE": str(tmp_path / "outcome.jsonl")},
    )
    defaults.update(kwargs)
    return DshRuntime(**defaults)


def _with_fake_script(runtime: DshRuntime, tmp_path: Path) -> DshRuntime:
    """把 dsh_bin 换成 `python fake_dsh.py`：用包装脚本模拟可执行文件。"""
    wrapper = tmp_path / "dsh-fake.cmd"
    wrapper.write_text(f'@"{sys.executable}" "{FAKE}" %*\n', encoding="utf-8")
    runtime.dsh_bin = str(wrapper)
    return runtime


def test_handshake_events_and_approval_roundtrip(tmp_path):
    events: list[str] = []
    approvals: list[dict] = []
    runtime = _with_fake_script(_runtime(
        tmp_path,
        on_event=lambda event: events.append(event.method),
        on_approval=lambda params: (approvals.append(params), "allowed-once")[1],
    ), tmp_path)
    result = runtime.start()
    assert result["serverInfo"]["name"] == "deepseek-harness-sdk-runtime"
    assert runtime.initialized is True

    receipt = runtime.prompt("总结这周训练", session_id=runtime.new_session_id())
    assert receipt["messageId"] == "msg-1"

    deadline = time.time() + 10
    outcome_file = tmp_path / "outcome.jsonl"
    while time.time() < deadline and not outcome_file.exists():
        time.sleep(0.05)

    assert "session.status" in events
    assert "session.event" in events
    assert approvals and approvals[0]["toolName"] == "get_activities_by_date"
    assert json.loads(outcome_file.read_text(encoding="utf-8").splitlines()[0])["outcome"] == "allowed-once"

    assert runtime.stop() == 0
    assert runtime.running is False


def test_approval_callback_failure_fails_closed(tmp_path):
    def boom(_params):
        raise RuntimeError("gate down")

    outcome_file = tmp_path / "outcome.jsonl"
    runtime = _with_fake_script(_runtime(tmp_path, on_approval=boom), tmp_path)
    runtime.start()
    runtime.prompt("x", session_id="s1")
    deadline = time.time() + 10
    while time.time() < deadline and not outcome_file.exists():
        time.sleep(0.05)
    assert json.loads(outcome_file.read_text(encoding="utf-8").splitlines()[0])["outcome"] == "rejected"
    runtime.stop()


def test_wrong_server_identity_rejected(tmp_path):
    runtime = _with_fake_script(_runtime(tmp_path, extra_env={"FAKE_DSH_MODE": "wrong-server"}), tmp_path)
    with pytest.raises(DshRuntimeError) as exc:
        runtime.start()
    assert exc.value.code == "DSH_RUNTIME_MISMATCH"
    assert runtime.running is False


def test_missing_binary_is_reported(tmp_path):
    runtime = DshRuntime(home=tmp_path / "h", workspace=tmp_path / "w", dsh_bin="definitely-not-a-dsh-binary")
    with pytest.raises(DshRuntimeError) as exc:
        runtime.start()
    assert exc.value.code == "DSH_RUNTIME_MISSING"


def test_prompt_before_initialize_is_refused(tmp_path):
    runtime = _with_fake_script(_runtime(tmp_path), tmp_path)
    with pytest.raises(DshRuntimeError) as exc:
        runtime.prompt("x", session_id="s")
    assert exc.value.code == "DSH_RUNTIME_NOT_READY"


def test_patch_generation_contains_business_server_and_readonly_preset(tmp_path):
    backend = Path(r"E:\RunnerDataDev\runs\strideflux_mcp_ux_20261128\backend")
    server = internal_server(backend_dir=backend, data_root=tmp_path, python="C:/py.exe")
    rows = build_patch(
        backend_dir=backend, data_root=tmp_path, provider="deepseek-official",
        model="deepseek-flash", servers=[server], python="C:/py.exe",
    )
    path = write_patch(default_patch_path(tmp_path), rows)
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))

    inserted = loaded[0]["insert"][0]
    assert inserted["id"] == "mcp-strideflux"
    assert inserted["name"] == "@deepseek-ai/dsh-mcp-client"
    assert inserted["config"]["transport"] == "stdio"
    assert inserted["config"]["args"] == ["-m", "app.mcp.strideflux_server"]
    assert inserted["config"]["env"]["STRIDEFLUX_MCP_USER_ID"] == "1"

    by_id = {row["id"]: row for row in loaded[1:]}
    assert by_id["agent-default-model"]["config"] == {"provider": "deepseek-official", "model": "deepseek-flash"}
    preset = by_id["permission"]["config"]["presets"][STRIDEFLUX_PRESET]
    assert preset["sandbox"] == "read-only"
    assert preset["approval"] == "ask"
    assert by_id["permission"]["config"]["defaultPreset"] == STRIDEFLUX_PRESET


def test_resolve_dsh_bin_prefers_env_and_falls_back_cleanly(monkeypatch):
    import app.services.dsh_runtime as module

    monkeypatch.setenv("STRIDEFLUX_DSH_BIN", "C:/custom/dsh.exe")
    assert module.resolve_dsh_bin() == "C:/custom/dsh.exe"

    monkeypatch.delenv("STRIDEFLUX_DSH_BIN")
    monkeypatch.setattr(module.shutil, "which", lambda name: None)
    # 没装 official wheel 时不应抛异常，只回退到 PATH（此处为 None）
    assert module.resolve_dsh_bin() in (None, "dsh") or module.resolve_dsh_bin().endswith(".exe")


def test_resolver_finds_packaged_runtime_by_glob(monkeypatch, tmp_path):
    """打包目录里的运行时可执行文件名不一定是 dsh.exe（官方 wheel 用平台名）。"""
    import sys as _sys

    import app.services.dsh_runtime as module

    bundle = tmp_path / "_MEIPASS"
    (bundle / "dsh").mkdir(parents=True)
    runtime = bundle / "dsh" / "deepseek-harness-sdk-runtime-win32-x64.exe"
    runtime.write_text("stub", encoding="utf-8")

    monkeypatch.delenv("STRIDEFLUX_DSH_BIN", raising=False)
    monkeypatch.setattr(_sys, "_MEIPASS", str(bundle), raising=False)
    assert module.resolve_dsh_bin() == str(runtime)


def test_windows_runtime_spawn_uses_no_window(monkeypatch):
    """冻结桌面版不应因为子进程弹出 CMD 窗口：Windows 下必须带 CREATE_NO_WINDOW。"""
    import os as _os
    import subprocess as _sp

    import app.services.dsh_runtime as module

    recorded: dict[str, object] = {}

    class _Proc:
        def __init__(self) -> None:
            self.stdin = self.stdout = self.stderr = None

        def wait(self, timeout=None):  # noqa: ANN001 - 占位
            return 0

        def terminate(self) -> None:
            return None

        def kill(self) -> None:
            return None

    def fake_popen(cmd, **kwargs):  # noqa: ANN001
        recorded.update(kwargs)
        return _Proc()

    monkeypatch.setattr(module.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(_os, "name", "nt")
    runtime = module.DshRuntime(dsh_bin="dsh.exe", home=module.Path("h"), workspace=module.Path("w"))
    # 假进程没有 stdin，初始化握手会失败；这里只关心启动参数。
    try:
        runtime.start()
    except module.DshRuntimeError:
        pass
    assert recorded.get("creationflags") == getattr(_sp, "CREATE_NO_WINDOW", 0)
