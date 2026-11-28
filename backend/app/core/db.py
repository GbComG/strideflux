"""数据库装配：引擎、会话、声明式基类。

支持两种后端：
- MySQL：开发与未来云端（连接池参数照旧）；
- SQLite：Windows 本地正式运行（文件库，连接级 PRAGMA，不启用 WAL）。
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings


def _detect_sqlite_url(database_url: str | None) -> bool:
    """与 sqlite_guard.is_sqlite_url 同一判定口径：解析 backend_name。

    URL 解析失败时按配置错误 fail-closed：不进入 SQLite 分支（不挂 PRAGMA
    连接事件），错误留给引擎/配置层暴露。
    """
    if not database_url:
        return False
    try:
        return make_url(database_url).get_backend_name() == "sqlite"
    except ArgumentError:
        return False


_settings = get_settings()

_DATABASE_URL = _settings.DATABASE_URL
_IS_SQLITE = _detect_sqlite_url(_DATABASE_URL)

if _IS_SQLITE:
    # SQLite 不需要连接池调参；check_same_thread=False 允许 FastAPI 线程池复用连接，
    # timeout 与 busy_timeout 让并发写在锁冲突时短暂等待而不是立即失败。
    engine = create_engine(
        _DATABASE_URL,
        connect_args={"timeout": 30, "check_same_thread": False},
        echo=_settings.DB_ECHO,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _connection_record) -> None:  # noqa: ANN001
        """连接建立时启用外键约束（SQLite 默认关闭）并设置忙等超时。

        必须在任何事务开始前执行，因此在 connect 事件里做，而不是在会话中做。
        WAL 保持关闭：项目本机实测 WAL 提交可能静默回滚。
        """
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=30000")
        finally:
            cursor.close()

else:
    engine = create_engine(
        _DATABASE_URL,
        pool_pre_ping=True,
        pool_size=_settings.DB_POOL_SIZE,
        max_overflow=_settings.DB_MAX_OVERFLOW,
        pool_recycle=_settings.DB_POOL_RECYCLE_S,
        echo=_settings.DB_ECHO,
        future=True,
    )

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    """FastAPI 依赖：请求级会话，异常回滚，结束关闭。"""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
