"""1.5.1 发布修复的回归测试（2026-12-01 发布审计）。

三件事必须有测试盯着，否则下次发布又会被改回去：
* 版本身份统一（`APP_VERSION` 与安装器/前端清单一致）；
* 桌面模式关闭 `/docs` `/redoc` `/openapi.json`（同源边界的令牌只护 `/api/*`）；
* `--maintenance fit-backfill` 是可执行入口（不是只存在于证据脚本里的能力）。
"""
from __future__ import annotations

import re
from pathlib import Path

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
