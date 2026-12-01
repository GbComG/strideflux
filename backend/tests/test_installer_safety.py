"""安装器进程安全回归。

背景（2026-11-30 实测事故）：``RunnerData.iss`` 曾设 ``CloseApplications=yes``，
静默安装候选包时把用户正在运行的 ``RunnerData.exe`` 直接关闭；``[Run]`` 又是无条件
postinstall，装完就拉起新实例抢 8765 端口。

这些是安装脚本的**安全约束**，不是样式问题：任何一条回退都会重现事故。
"""
from __future__ import annotations

from pathlib import Path

import pytest

ISS = Path(__file__).resolve().parents[2] / "packaging" / "windows" / "RunnerData.iss"

#: 自动启动必须在编译期开关之后；未定义开关时不得出现在安装流程里。
AUTOLAUNCH_DEFINE = "#ifdef AutoLaunchAfterInstall"
AUTOLAUNCH_LINE = 'Filename: "{app}\\RunnerData.exe";'


@pytest.fixture(scope="module")
def iss_raw() -> str:
    assert ISS.is_file(), f"installer script missing: {ISS}"
    return ISS.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def iss_code(iss_raw: str) -> str:
    """去掉注释行与行尾注释，只看真正生效的配置。"""
    lines = []
    for line in iss_raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(";"):
            continue
        lines.append(stripped)
    return "\n".join(lines)


def test_installer_never_closes_running_instances(iss_code: str) -> None:
    assert "CloseApplications=no" in iss_code
    assert "CloseApplications=yes" not in iss_code


def test_installer_never_restarts_applications(iss_code: str) -> None:
    assert "RestartApplications=no" in iss_code
    assert "RestartApplications=yes" not in iss_code


def test_auto_launch_is_opt_in_only(iss_raw: str) -> None:
    """``[Run]`` 里的自动启动条目必须整行位于 ``#ifdef`` 之内。

    注意 ``[Icons]``/``[InstallDelete]`` 也含 ``Filename: "{app}\\RunnerData.exe"``，
    因此只能按"行首是 Filename"来定位 [Run] 条目。
    """
    lines = iss_raw.splitlines()
    launch_lines = [
        index for index, line in enumerate(lines)
        if line.strip().startswith("Filename:") and AUTOLAUNCH_LINE in line
    ]
    assert launch_lines, "the auto-launch entry itself should still exist for releases"
    define_lines = [index for index, line in enumerate(lines)
                    if line.strip().startswith(AUTOLAUNCH_DEFINE)]
    assert define_lines, "auto-launch must be gated behind a compile-time define"
    assert define_lines[0] < launch_lines[0], "auto-launch entry must sit inside the #ifdef block"
    # #ifdef 之后、条目之前不能出现 #endif，否则等于没有开关。
    between = lines[define_lines[0] + 1:launch_lines[0]]
    assert not any(line.strip().startswith("#endif") for line in between)


def test_install_dir_is_overridable_for_isolated_candidates(iss_code: str) -> None:
    assert "#ifndef DefaultAppDir" in iss_code
    assert "DefaultDirName={#DefaultAppDir}" in iss_code
    # 默认值必须仍是正式目录：隔离靠编译期覆盖，不靠改默认。
    assert '#define DefaultAppDir "{localappdata}\\Programs\\RunnerData"' in iss_code


def test_installer_does_not_touch_user_data_root(iss_code: str) -> None:
    """安装器只允许写 {app}；数据根/密钥/库文件不能出现在任何条目里。"""
    lowered = iss_code.lower()
    for forbidden in ("runnerdata\\data", "runnerdata\\secure", "rootkey.dpapi", "runnerdata.db"):
        assert forbidden not in lowered, f"installer must not reference user data: {forbidden}"


def test_appid_stays_overridable_so_candidates_do_not_share_identity(iss_code: str) -> None:
    assert "#ifndef AppId" in iss_code
    assert "AppId={#AppId}" in iss_code
