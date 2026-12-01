"""MCP 子进程启动声明的回归（2026-12-01 真机事故）。

事故：dev 启动的 DSH 拉起的 strideflux MCP 子进程 import 不到依赖 → 直接退出，
DSH 报 ``strideflux: server is disconnected``，27 个业务工具全部不可用；
真实模型回合只能改用文件工具，答不出任何训练数据问题。

约束：子进程的 PYTHONPATH 必须包含 backend **和** 当前解释器的 site-packages。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from app.services.dsh_profile import internal_server


def test_dev_pythonpath_carries_interpreter_site_packages(tmp_path: Path) -> None:
    spec = internal_server(backend_dir=Path("E:/backend"), data_root=tmp_path)
    entries = spec.env["PYTHONPATH"].split(os.pathsep)
    assert str(Path("E:/backend")) in entries
    if not getattr(sys, "frozen", False):
        # 至少有一个 site-packages / purelib 路径被带进子进程环境。
        assert any("site-packages" in entry or "Lib" in entry.split(os.sep)[-1]
                   for entry in entries), entries
        assert len(entries) >= 2


def test_pythonpath_is_path_separator_joined_not_concatenated(tmp_path: Path) -> None:
    spec = internal_server(backend_dir=Path("E:/backend"), data_root=tmp_path)
    value = spec.env["PYTHONPATH"]
    assert ";" not in value or os.pathsep == ";"
    assert value.startswith("E:\\backend") or value.startswith("E:/backend")


def test_server_spec_keeps_user_and_data_root_env(tmp_path: Path) -> None:
    spec = internal_server(backend_dir=Path("E:/backend"), data_root=tmp_path, user_id=7)
    assert spec.env["STRIDEFLUX_MCP_USER_ID"] == "7"
    assert spec.env["RUNNERDATA_HOME"] == str(tmp_path)
    assert spec.env["PYTHONUTF8"] == "1"


def test_allowed_tools_are_passed_when_given(tmp_path: Path) -> None:
    spec = internal_server(backend_dir=Path("E:/backend"), data_root=tmp_path,
                           allowed_tools=["activities_query", "stats_compute"])
    assert spec.env["STRIDEFLUX_MCP_ALLOWED_TOOLS"] == "activities_query,stats_compute"


def test_dev_server_is_started_as_module_not_frozen_exe(tmp_path: Path) -> None:
    spec = internal_server(backend_dir=Path("E:/backend"), data_root=tmp_path, python="C:/py/python.exe")
    assert spec.command == "C:/py/python.exe"
    if not getattr(sys, "frozen", False):
        assert spec.args == ["-m", "app.mcp.strideflux_server"]
    assert spec.cwd == "E:\\backend" or spec.cwd == "E:/backend"
