"""应用配置：一律来自环境变量（.env），不得硬编码密钥。"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, PrivateAttr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_DIR.parent


def _windows_user_env(name: str) -> str | None:
    """读取 Windows 用户级环境变量；已运行的 Explorer 可能不会刷新环境块。"""
    if os.name != "nt":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, name)
    except OSError:
        return None
    return value if isinstance(value, str) else None


def _sqlite_path_from_url(raw: str) -> Path | None:
    """若 URL 是 SQLite，返回绝对文件路径；MySQL 返回 None。"""
    url = make_url(raw)
    if url.get_backend_name() != "sqlite":
        return None
    database = url.database
    if not database or database == ":memory:":
        raise ValueError("SQLite DATABASE_URL 必须指向绝对文件路径，不能使用 :memory: 或空 database")
    path = Path(database)
    if not path.is_absolute():
        raise ValueError("SQLite DATABASE_URL 必须使用绝对路径")
    return path


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(PROJECT_ROOT / ".env"), str(BACKEND_DIR / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---- 应用 ----
    APP_NAME: str = "RunnerData"
    APP_VERSION: str = "1.5.1"
    APP_ENV: Literal["dev", "test", "prod"] = "dev"
    API_V1_PREFIX: str = "/api/v1"
    LOG_LEVEL: str = "INFO"

    # ---- 数据库 ----
    #: 显式配置优先；未配置时由 model_validator 解析为默认 SQLite URL。
    DATABASE_URL: str | None = None
    #: SQLite 正式数据根目录（可选）；未配置时使用 %LOCALAPPDATA%\RunnerData。
    RUNNERDATA_HOME: str | None = None
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 5
    DB_POOL_RECYCLE_S: int = 1800
    DB_ECHO: bool = False

    _sqlite_data_root: Path | None = PrivateAttr(default=None)
    _database_url_explicit: bool = PrivateAttr(default=False)

    # ---- 鉴权（MVP 单用户，但全链路带 user_id）----
    DEFAULT_USER_ID: int = 1

    # ---- 加密（凭证 AES-GCM；密钥必须来自环境变量）----
    APP_ENCRYPTION_KEY: str = ""

    # ---- CORS ----
    CORS_ORIGINS: str = "http://127.0.0.1:5173,http://localhost:5173"

    # ---- 同步（Phase 1 仅骨架）----
    SYNC_DEFAULT_TRIGGER: str = "manual"
    SCHEDULER_ENABLED: bool = False

    # ---- COROS 出站网络（可选）----
    #: COROS OAuth Token 与 MCP Streamable HTTP 共用的代理；
    #: 为空时两条链路都保持直连，并显式忽略系统环境代理。
    #: 进程环境优先；未注入时回退到 Windows 用户级环境，保证桌面快捷方式冷启动生效。
    RUNNERDATA_COROS_PROXY: str | None = Field(
        default_factory=lambda: _windows_user_env("RUNNERDATA_COROS_PROXY"),
        validate_default=True,
    )

    @field_validator("RUNNERDATA_COROS_PROXY")
    @classmethod
    def _validate_coros_proxy(cls, value: str | None) -> str | None:
        if value is None:
            return None
        raw = str(value).strip()
        if not raw:
            return None
        parsed = urlsplit(raw)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("RUNNERDATA_COROS_PROXY 必须是 http:// 或 https:// 开头且包含主机名")
        try:
            parsed.port
        except ValueError as exc:
            raise ValueError("RUNNERDATA_COROS_PROXY 端口非法") from exc
        if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            raise ValueError("RUNNERDATA_COROS_PROXY 不能包含路径、查询参数或片段")
        return raw

    # ---- 手动导入解析与预览（Phase 2 / P2-T1；P2-T3 执行阶段复用）----
    IMPORT_MAX_FILE_MB: int = 10
    IMPORT_MAX_ROWS: int = 20000
    IMPORT_PREVIEW_SAMPLE_ROWS: int = 20
    # 预览逐行换算的扫描窗口：超长文件不整份换算，避免上传变慢（文档已声明该限制）
    IMPORT_PREVIEW_SCAN_ROWS: int = 2000
    IMPORT_ISSUE_LIMIT: int = 200

    @model_validator(mode="after")
    def _resolve_database_url(self) -> "Settings":
        """解析数据库 URL；只生成字符串，不创建目录、不连接数据库。"""
        raw = self.DATABASE_URL
        if raw is not None:
            if not raw.strip():
                raise ValueError("DATABASE_URL 不能为空；如需默认 SQLite，请删除该配置")
            self._database_url_explicit = True
            _sqlite_path_from_url(raw)
            # MySQL 或显式 SQLite 都使用用户提供的 URL；RUNNERDATA_HOME 不参与重定向。
            self._sqlite_data_root = None
            return self

        self._database_url_explicit = False
        home = self.RUNNERDATA_HOME
        if home is not None:
            if not home.strip():
                raise ValueError("RUNNERDATA_HOME 不能为空")
            root = Path(home)
            if not root.is_absolute():
                raise ValueError("RUNNERDATA_HOME 必须是绝对路径")
        else:
            local_app_data = os.environ.get("LOCALAPPDATA")
            if not local_app_data:
                raise ValueError("未设置 RUNNERDATA_HOME，且 LOCALAPPDATA 不可用，无法确定 SQLite 默认路径")
            local_path = Path(local_app_data)
            if not local_path.is_absolute():
                raise ValueError("LOCALAPPDATA 必须是绝对路径")
            root = local_path / "RunnerData"

        db_path = root / "data" / "runnerdata.db"
        self.DATABASE_URL = str(URL.create("sqlite+pysqlite", database=str(db_path)))
        self._sqlite_data_root = root
        return self

    @property
    def sqlite_data_root(self) -> Path | None:
        """默认/ RUNNERDATA_HOME 的 SQLite 数据根；显式 DATABASE_URL 时为 None。"""
        return self._sqlite_data_root

    @property
    def database_url_explicit(self) -> bool:
        return self._database_url_explicit

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(_env_file=None) if os.environ.get("RUNNERDATA_DESKTOP") == "1" else Settings()
