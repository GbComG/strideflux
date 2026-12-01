"""权限模式、审批应答、文件缺口工具（第二阶段回归）。

覆盖任务书 §10.1 权限测试与 §10.2 文件测试的关键路径。全部离线：
- 不启动 DSH 运行时（模式/预设/patch 都是纯函数）；
- 不连真实模型；
- 文件工具只操作 pytest 的 tmp_path。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from app.services import agent_permission as perm
from app.services.dsh_profile import DISABLED_ROWS, build_patch, build_training_patch


# --------------------------------------------------------------------- 模式词表
def test_three_modes_map_to_native_knobs():
    assert perm.sandbox_of("read_only") == "read-only"
    assert perm.sandbox_of("workspace_write") == "workspace-write"
    assert perm.sandbox_of("full_access") == "danger-full-access"
    # 原生 approval 只有 ask / never：完全授权对应 never，其余都是 ask。
    assert perm.approval_of("read_only") == "ask"
    assert perm.approval_of("workspace_write") == "ask"
    assert perm.approval_of("full_access") == "never"


def test_unknown_mode_falls_back_to_read_only():
    assert perm.normalize_mode("root") == perm.DEFAULT_MODE
    assert perm.normalize_mode(None) == "read_only"
    assert perm.normalize_mode("") == "read_only"


def test_mode_persists_and_unknown_on_disk_falls_back(tmp_path: Path):
    root = tmp_path / "data"
    assert perm.read_mode(root) == "read_only"          # 没有文件时默认只读
    perm.write_mode(root, "workspace_write")
    assert perm.read_mode(root) == "workspace_write"
    # 脏配置不能放宽权限
    perm.settings_path(root).write_text('{"mode": "danger-full-access-please"}', encoding="utf-8")
    assert perm.read_mode(root) == "read_only"


def test_describe_modes_exposes_three_entries():
    modes = perm.describe_modes()
    assert [item["mode"] for item in modes] == ["read_only", "workspace_write", "full_access"]
    assert all(item["label"] for item in modes)


# ------------------------------------------------------------------ patch 声明
def test_patch_declares_three_native_presets():
    rows = build_training_patch(
        backend_dir=Path("backend"), data_root=Path("data"), provider="deepseek",
        model="deepseek-flash", servers=[], permission_mode="workspace_write",
        workspace=Path("data/dsh/workspace"),
    )
    by_id = {row["id"]: row for row in rows if "id" in row}
    presets = by_id["permission"]["config"]["presets"]
    assert set(presets) == {"strideflux-read", "strideflux-write", "strideflux-full"}
    assert presets["strideflux-read"]["sandbox"] == "read-only"
    assert presets["strideflux-full"]["approval"] == "never"
    assert by_id["permission"]["config"]["defaultPreset"] == "strideflux-write"
    # 运行时真正按哪个模式执行，由这两行决定，而不是只看 defaultPreset
    assert by_id["sandbox-policy"]["config"]["mode"] == "workspace-write"
    assert by_id["approval"]["config"]["policy"] == "ask"


def test_patch_keeps_native_file_tools_enabled():
    """以前 tool-fs / tool-fs-search 被关掉，等于把 DSH 原生文件能力废掉。"""
    assert "tool-fs" not in DISABLED_ROWS
    assert "tool-fs-search" not in DISABLED_ROWS
    # shell 仍然关闭：产品要文件能力，不要任意命令执行
    assert "tool-bash" in DISABLED_ROWS
    assert "tool-pwsh" in DISABLED_ROWS


def test_patch_sets_workspace_root_for_fs_fence():
    rows = build_patch(
        backend_dir=Path("backend"), data_root=Path("data"), provider="deepseek",
        model="m", servers=[], permission_mode="read_only", workspace=Path("E:/训练资料"),
    )
    by_id = {row["id"]: row for row in rows if "id" in row}
    assert by_id["sandbox-policy"]["config"]["workspaceRoot"].endswith("训练资料")
    assert by_id["sandbox-policy"]["config"]["mode"] == "read-only"


# -------------------------------------------------------------------- 审批应答
def test_broker_allow_once_and_deny():
    broker = perm.ApprovalBroker(timeout=5)
    seen: list[dict] = []

    def worker() -> str:
        return broker.request(run_id="run-1", params={"requestId": "req-1", "toolName": "write"},
                              notify=seen.append)

    box: dict[str, str] = {}
    thread = threading.Thread(target=lambda: box.setdefault("outcome", worker()))
    thread.start()
    for _ in range(100):
        if broker.pending("run-1"):
            break
        time.sleep(0.02)
    assert seen and seen[0]["type"] == "approval_required"
    assert broker.decide("req-1", "allow") is True
    thread.join(5)
    assert box["outcome"] == "allowed-once"
    assert broker.pending("run-1") == []
    assert broker.decide("req-1", "allow") is False   # 一次审批只覆盖一次操作

    broker2 = perm.ApprovalBroker(timeout=5)
    box2: dict[str, str] = {}
    thread2 = threading.Thread(target=lambda: box2.setdefault(
        "outcome", broker2.request(run_id="run-2", params={"requestId": "req-2"})))
    thread2.start()
    for _ in range(100):
        if broker2.pending("run-2"):
            break
        time.sleep(0.02)
    broker2.decide("req-2", "deny")
    thread2.join(5)
    assert box2["outcome"] == "rejected"


def test_protected_targets_veto_escalation():
    # 模型给的升级理由里出现受保护位置 → 直接判为命中，交给 facade 拒绝
    hits = perm.protected_targets(r"覆盖 E:\RunnerData\dsh\home\patch.yml")
    assert hits and "dsh" in hits[0].lower()
    assert perm.protected_targets(r"写入 E:\训练资料\本周.md") == []
    assert perm.protected_targets(None) == []


def test_full_access_is_not_released_by_default(monkeypatch):
    assert perm.full_access_enabled() is False
    assert "full_access" not in perm.release_modes()
    monkeypatch.setenv("RUNNERDATA_ENABLE_FULL_ACCESS", "1")
    assert perm.full_access_enabled() is True
    assert "full_access" in perm.release_modes()


def test_broker_timeout_fails_closed():
    broker = perm.ApprovalBroker(timeout=0.1)
    started = time.monotonic()
    outcome = broker.request(run_id="run-3", params={"requestId": "req-3"})
    assert outcome == "rejected"
    assert time.monotonic() - started < 5


# ------------------------------------------------------------------ 文件工具
@pytest.fixture()
def file_env(tmp_path, monkeypatch):
    """把 data_root / workspace 指到 tmp，避免碰真实数据根。"""
    from app.services import agent_runtime

    root = tmp_path / "data"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(agent_runtime, "data_root", lambda: root)
    monkeypatch.setattr(agent_runtime, "agent_workspace", lambda *_a, **_k: workspace)
    return root, workspace


def _call_tool(name: str, **payload):
    from app.core.context import UserContext
    from app.tools.registry import get_tool_registry

    registry = get_tool_registry()
    handler = registry._tools[name].handler  # noqa: SLF001 - 测试直接打 handler
    return handler(UserContext(1), **payload)


def test_file_tools_registered_in_whitelist():
    from app.tools.registry import AGENT_READ_TOOLS

    for name in ("file_copy", "file_move", "file_delete", "directory_create"):
        assert name in AGENT_READ_TOOLS


def test_read_only_mode_denies_mkdir(file_env):
    root, workspace = file_env
    perm.write_mode(root, "read_only")
    with pytest.raises(Exception) as excinfo:
        _call_tool("directory_create", path=str(workspace / "新目录"))
    assert "read-only" in str(excinfo.value)
    assert not (workspace / "新目录").exists()


def test_workspace_write_confines_to_workspace(file_env):
    from app.tools import file_tools

    root, workspace = file_env
    perm.write_mode(root, "workspace_write")
    (workspace / "计划").mkdir()
    result = _call_tool("directory_create", path=str(workspace / "计划" / "第二周"))
    assert result["ok"] is True
    assert (workspace / "计划" / "第二周").is_dir()

    outside = workspace.parent / "外面"
    with pytest.raises(file_tools.FileToolDenied) as excinfo:
        _call_tool("directory_create", path=str(outside))
    assert "不在授权目录" in str(excinfo.value)


def test_traversal_and_protected_paths_always_denied(file_env):
    from app.tools import file_tools

    root, workspace = file_env
    perm.write_mode(root, "full_access")           # 即使完全授权
    with pytest.raises(file_tools.FileToolDenied):
        _call_tool("directory_create", path=str(workspace / ".." / "逃逸"))
    with pytest.raises(file_tools.FileToolDenied):
        _call_tool("directory_create", path=str(root / "dsh" / "run"))   # 运行时目录
    assert file_tools.is_protected(root / "dsh" / "permission.json") is True
    assert file_tools.is_protected(Path("C:/Windows/System32/drivers/etc/hosts")) is True


def test_default_workspace_under_data_root_is_writable(tmp_path, monkeypatch):
    """默认工作区就在 <data_root>/dsh/workspace，扩展工具必须能在里面写。

    2026-11-30 实测 bug：保护名单把整个 <data_root>/dsh 都当成重要文件，
    结果 directory_create 在**授权目录里**被自己的保护规则拦下（中文目录更明显）。
    """
    from app.services import agent_runtime
    from app.tools import file_tools

    root = tmp_path / "data"
    workspace = root / "dsh" / "workspace"
    workspace.mkdir(parents=True)
    monkeypatch.setattr(agent_runtime, "data_root", lambda: root)
    monkeypatch.setattr(agent_runtime, "agent_workspace", lambda *_a, **_k: workspace)
    perm.write_mode(root, "workspace_write")

    result = _call_tool("directory_create", path=str(workspace / "训练笔记" / "归档"))
    assert result["ok"] is True
    assert (workspace / "训练笔记" / "归档").is_dir()
    # 同一个 data_root 下的运行时目录仍然受保护
    assert file_tools.is_protected(root / "dsh" / "home" / "patch.yml") is True


def test_copy_and_move_reject_existing_target(file_env):
    """同名冲突：默认不覆盖，必须显式 overwrite=true，避免"顺手覆盖"毁掉用户文件。"""
    from app.core.errors import ValidationAppError

    root, workspace = file_env
    perm.write_mode(root, "workspace_write")
    (workspace / "a.txt").write_text("A", encoding="utf-8")
    (workspace / "b.txt").write_text("B", encoding="utf-8")
    with pytest.raises(ValidationAppError):
        _call_tool("file_copy", source=str(workspace / "a.txt"), destination=str(workspace / "b.txt"))
    assert (workspace / "b.txt").read_text(encoding="utf-8") == "B"
    result = _call_tool("file_copy", source=str(workspace / "a.txt"),
                        destination=str(workspace / "b.txt"), overwrite=True)
    assert result["ok"] is True
    assert (workspace / "b.txt").read_text(encoding="utf-8") == "A"


def test_copy_preserves_large_binary(file_env):
    """大文件不做文本处理：按字节复制，sha256 必须一致。"""
    import hashlib

    root, workspace = file_env
    perm.write_mode(root, "workspace_write")
    blob = bytes(range(256)) * (1024 * 256)          # 64 MiB
    source = workspace / "big.bin"
    source.write_bytes(blob)
    result = _call_tool("file_copy", source=str(source), destination=str(workspace / "big-copy.bin"))
    assert result["bytes"] == len(blob)
    digest = hashlib.sha256((workspace / "big-copy.bin").read_bytes()).hexdigest()
    assert digest == hashlib.sha256(blob).hexdigest()


def test_corrupt_or_missing_source_reports_clearly(file_env):
    from app.core.errors import ValidationAppError

    root, workspace = file_env
    perm.write_mode(root, "workspace_write")
    with pytest.raises(ValidationAppError) as excinfo:
        _call_tool("file_copy", source=str(workspace / "没有.txt"),
                   destination=str(workspace / "x.txt"))
    assert "源文件不存在" in str(excinfo.value)


def test_delete_is_recoverable(file_env):
    root, workspace = file_env
    perm.write_mode(root, "workspace_write")
    target = workspace / "旧计划.md"
    target.write_text("# 旧计划", encoding="utf-8")
    result = _call_tool("file_delete", path=str(target))
    assert result["recoverable"] is True
    assert not target.exists()
    assert Path(result["trash"]).exists()
    assert Path(result["trash"]).read_text(encoding="utf-8") == "# 旧计划"


def test_copy_and_move_keep_content(file_env):
    root, workspace = file_env
    perm.write_mode(root, "workspace_write")
    source = workspace / "样例.txt"
    source.write_text("中文内容", encoding="utf-8")
    copied = _call_tool("file_copy", source=str(source), destination=str(workspace / "副本.txt"))
    assert Path(copied["destination"]).read_text(encoding="utf-8") == "中文内容"
    moved = _call_tool("file_move", source=str(source), destination=str(workspace / "改名.txt"))
    assert Path(moved["destination"]).exists() and not source.exists()


# ------------------------------------------------------------------- HTTP 契约
def test_permission_endpoints(client):
    got = client.get("/api/v1/agent/permission")
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["mode"] in perm.MODES
    assert body["sandbox"] in {"read-only", "workspace-write", "danger-full-access"}
    # 完全授权未发布：不出现在可选项里，也不能通过 PUT 打开
    assert body["full_access_enabled"] is False
    assert [item["mode"] for item in body["modes"]] == ["read_only", "workspace_write"]

    saved = client.put("/api/v1/agent/permission", json={"mode": "workspace_write"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["mode"] == "workspace_write"
    assert saved.json()["sandbox"] == "workspace-write"

    bad = client.put("/api/v1/agent/permission", json={"mode": "root"})
    assert bad.status_code in {400, 422}

    blocked = client.put("/api/v1/agent/permission", json={"mode": "full_access"})
    assert blocked.status_code in {400, 422}
    assert "FULL_ACCESS_NOT_RELEASED" in blocked.text

    unknown = client.post("/api/v1/agent/runs/none/approvals/none", json={"decision": "allow"})
    assert unknown.status_code == 404

    # 复位，避免污染同进程后续用例
    client.put("/api/v1/agent/permission", json={"mode": "read_only"})


def test_workspace_can_be_changed_and_validated(client, tmp_path):
    """授权目录可切换，但不能切到数据根/系统目录，也不能是相对路径。"""
    from app.services import agent_permission as perm
    from app.services.agent_runtime import data_root

    target = tmp_path / "训练资料"
    target.mkdir()
    ok = client.put("/api/v1/agent/permission",
                    json={"mode": "workspace_write", "workspace": str(target)})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["workspace"].endswith("训练资料")
    assert body["workspace_is_default"] is False
    assert perm.read_settings(data_root()).get("workspace") == str(target.resolve())

    relative = client.put("/api/v1/agent/permission",
                          json={"mode": "workspace_write", "workspace": "训练资料"})
    assert relative.status_code in {400, 422}
    assert "绝对路径" in relative.text

    missing = client.put("/api/v1/agent/permission",
                         json={"mode": "workspace_write", "workspace": str(tmp_path / "不存在")})
    assert missing.status_code in {400, 422}

    inside_data = client.put("/api/v1/agent/permission",
                             json={"mode": "workspace_write",
                                   "workspace": str(data_root() / "dsh")})
    assert inside_data.status_code in {400, 422}
    assert "数据目录" in inside_data.text

    # 空字符串 = 回到默认工作区
    reset = client.put("/api/v1/agent/permission",
                       json={"mode": "read_only", "workspace": ""})
    assert reset.status_code == 200, reset.text
    assert reset.json()["workspace_is_default"] is True


def test_workspace_picker_reports_unavailable_instead_of_faking(client, monkeypatch):
    """无交互会话时目录选择框不可用，必须明确报错，不能返回一个假路径。"""
    monkeypatch.setenv("RUNNERDATA_DISABLE_PICKER", "1")
    resp = client.post("/api/v1/agent/workspace/pick")
    assert resp.status_code == 409
    body = resp.json()
    assert "PICKER_UNAVAILABLE" in resp.text or body.get("code") == "PICKER_UNAVAILABLE"


def test_workspace_picker_returns_selected_path(client, monkeypatch):
    """桌面会话下返回系统对话框选中的路径（此处替换子进程，验证解析与返回契约）。"""
    import subprocess

    class Done:
        stdout = "E:/训练资料/2026 冬训"

    def fake_run(*args, **kwargs):
        return Done()

    monkeypatch.delenv("RUNNERDATA_DISABLE_PICKER", raising=False)
    monkeypatch.setattr(subprocess, "run", fake_run)
    resp = client.post("/api/v1/agent/workspace/pick")
    assert resp.status_code == 200, resp.text
    assert resp.json()["path"].endswith("冬训")


def test_unicode_names_and_bom_content_survive_copy(file_env):
    """中文 / 日文 / 全角标点 / 空格 / UTF-8 BOM：复制前后字节完全一致。"""
    root, workspace = file_env
    perm.write_mode(root, "workspace_write")
    name = "训练 记录・ノート（２０２６）＃1.md"
    source = workspace / name
    payload = (chr(0xFEFF) + "# 标题：冬训" + chr(10) + chr(10)
               + "- 中文列表" + chr(10) + "- English item" + chr(10)
               + "- 日本語のメモ" + chr(10))
    source.write_bytes(payload.encode("utf-8"))
    assert source.read_bytes()[:3] == bytes([0xEF, 0xBB, 0xBF])

    copied = _call_tool("file_copy", source=str(source),
                        destination=str(workspace / "副本 训练.md"))
    assert copied["ok"] is True
    assert (workspace / "副本 训练.md").read_bytes() == source.read_bytes()


def test_long_path_beyond_260_characters(file_env):
    """超过 260 字符的目录/文件：能建就验证内容，做不到就明确 skip（不静默通过）。"""
    root, workspace = file_env
    perm.write_mode(root, "workspace_write")
    segment = "长目录名" * 8
    deep = workspace
    for index in range(7):
        deep = deep / f"{segment}{index}"
    if len(str(deep)) <= 260:
        pytest.skip("构造出的路径没有超过 260 字符")
    try:
        created = _call_tool("directory_create", path=str(deep))
    except OSError as exc:                      # 系统未开启长路径策略
        pytest.skip(f"当前系统不支持长路径：{exc}")
    assert created["ok"] is True
    assert deep.is_dir()
    source = workspace / "源.md"
    source.write_text("长路径内容", encoding="utf-8")
    try:
        result = _call_tool("file_copy", source=str(source),
                            destination=str(deep / "目标.md"))
    except OSError as exc:
        pytest.skip(f"长路径复制不可用：{exc}")
    assert result["ok"] is True
    assert (deep / "目标.md").read_text(encoding="utf-8") == "长路径内容"
