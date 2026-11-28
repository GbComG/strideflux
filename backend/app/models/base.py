"""SQLAlchemy 声明式基类与通用列。

字段的唯一事实源是 docs/contracts/schema.sql；本模块只做映射，不新增/改名/删字段。
"""

from __future__ import annotations

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

# 显式命名约定：让 Alembic 生成的约束名与 schema.sql 中的命名一致，便于契约比对。
NAMING_CONVENTION = {
    "ix": "idx_%(table_name)s_%(column_0_name)s",
    "uq": "uk_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
