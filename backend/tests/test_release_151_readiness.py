"""1.5.1 发布修复的回归测试（2026-12-01 发布审计）。

这些事必须有测试盯着，否则下次发布又会被改回去：
* 版本身份统一（`APP_VERSION` 与安装器/前端清单一致）；
* 桌面模式关闭 `/docs` `/redoc` `/openapi.json`（同源边界的令牌只护 `/api/*`）；
* `--maintenance fit-backfill` 是可执行入口（不是只存在于证据脚本里的能力）；
* 测试用的二进制 fixture **真的进了 Git**（`*.fit` 曾被 .gitignore 吞掉，
  本地全绿、CI 检出后 FileNotFound —— 2026-12-01 v1.5.1 CI 事故）。
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.core.config import Settings

ROOT = Path(__file__).resolve().parents[2]
VERSION = "1.5.1"


def _read(*parts: str) -> str:
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def test_version_is_uniform_across_artifacts() -> None:
    assert Settings().APP_VERSION == VERSION
    assert f"StringStruct('FileVersion', '{VERSION}')" in _read("packaging/windows/version_info.txt")
    assert f"StringStruct('ProductVersion', '{VERSION}')" in _read("packaging/windows/version_info.txt")
    iss = _read("packaging/windows/RunnerData.iss")
    assert f"AppVersion={VERSION}" in iss
    assert f"VersionInfoVersion={VERSION}.0" in iss
    assert f"APP_VERSION={VERSION}" in _read(".env.example")
    package = _read("frontend/package.json")
    assert re.search(r'"version":\s*"%s"' % re.escape(VERSION), package)


def test_desktop_mode_disables_public_docs() -> None:
    from app.main import create_app

    app = create_app(expose_docs=False)
    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/docs" not in paths
    assert "/redoc" not in paths
    assert "/openapi.json" not in paths
    assert app.openapi_url is None


def test_non_desktop_keeps_docs_available() -> None:
    """开发/测试仍要能看契约文档，别把能力整体删掉。"""
    from app.main import create_app

    app = create_app()
    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/docs" in paths
    assert app.openapi_url == "/openapi.json"


def test_desktop_forces_prod_env() -> None:
    """桌面模式必须显式设置 APP_ENV=prod（否则发布包以 dev 运行并回显 env=dev）。"""
    source = _read("backend/app/desktop.py")
    assert 'APP_ENV="prod"' in source
    assert "expose_docs=False" in source


def test_fit_backfill_is_a_maintenance_entry() -> None:
    from app.desktop_maintenance import run_fit_backfill

    assert callable(run_fit_backfill)
    source = _read("backend/app/desktop.py")
    assert '"fit-backfill"' in source
    assert "--limit" in source


def test_fit_backfill_rejects_missing_database(tmp_path) -> None:
    from app.desktop_maintenance import run_fit_backfill

    code = run_fit_backfill(tmp_path, limit=1)
    assert code == 2  # 明确失败码，不是静默 0


def test_binary_fixtures_are_actually_tracked() -> None:
    """`.fit` 等二进制样本必须被 Git 跟踪，否则只有"本地能过"。

    2026-12-01 v1.5.1 的 CI 事故根因就是这个：`.gitignore` 里的 `*.fit` 把新 fixture 静默吞掉，
    `git add` 不报错、`git status` 显示干净，CI 检出后 12 个用例直接 FileNotFoundError。
    """
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("不是 git 检出，跳过跟踪性检查")
    fixtures = sorted((ROOT / "backend" / "tests" / "fixtures").rglob("*.fit"))
    assert fixtures, "找不到任何 FIT fixture，测试样本丢失"
    tracked = subprocess.run(
        ["git", "ls-files", "--", "backend/tests/fixtures"],
        cwd=ROOT, capture_output=True, text=True, check=True).stdout.splitlines()
    missing = [f.relative_to(ROOT).as_posix() for f in fixtures
               if f.relative_to(ROOT).as_posix() not in tracked]
    assert not missing, f"这些 fixture 未被 Git 跟踪（CI 会 FileNotFoundError）：{missing}"


def test_fit_fixture_stays_deidentified() -> None:
    """入库的 FIT fixture 必须是去标识化样本，不能含真实常跑坐标。"""
    from app.adapters.coros_fit import parse_fit

    path = ROOT / "backend" / "tests" / "fixtures" / "coros" / "synthetic_activity.fit"
    outcome = parse_fit(path.read_bytes())
    lats = [r.lat for r in outcome.records if r.lat is not None]
    assert lats, "样本没有 GPS 点，等于退化成纯心率样本"
    # 镜像后的样本在北纬以南；真实常跑点在 31.42N 一带，这里必须整体翻到南半球
    assert max(lats) < 0, "FIT 样本仍在北半球，疑似真实轨迹未脱敏"
