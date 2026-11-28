"""跨数据库列类型：MySQL 原生类型 + SQLite 变体。

唯一职责：让同一份 ORM 模型在 MySQL（开发/未来云端）与 SQLite（Windows 本地）下都能建表。
MySQL 侧渲染结果与直接使用 ``sqlalchemy.dialects.mysql`` 类型**逐字节一致**（由
``tests/test_dual_db.py`` 的快照断言守护）；SQLite 侧回落到通用类型。

注意：``mysql.TINYINT`` / ``mysql.MEDIUMTEXT`` 是**类**，必须实例化后才能 ``with_variant``；
``TINYINT()``（无 display_width）与 ``TINYINT(display_width=1)`` 在 MySQL 下渲染不同，
因此这里保留两种形态（``TINY_PLAIN`` / ``TINY01``），不做合并。
"""

from __future__ import annotations

from sqlalchemy import Integer, SmallInteger, String, Text
from sqlalchemy.dialects import mysql

#: 自增主键 / 外键：MySQL BIGINT UNSIGNED，SQLite INTEGER（SQLite 只有 INTEGER PRIMARY KEY 才自增）。
BIGINT_U = mysql.BIGINT(unsigned=True).with_variant(Integer, "sqlite")

#: MySQL TINYINT(1)（布尔语义），SQLite SMALLINT。
TINY01 = mysql.TINYINT(display_width=1).with_variant(SmallInteger, "sqlite")

#: MySQL TINYINT（无宽度），SQLite SMALLINT。
TINY_PLAIN = mysql.TINYINT().with_variant(SmallInteger, "sqlite")

#: MySQL MEDIUMTEXT，SQLite TEXT。
MEDIUMTEXT_P = mysql.MEDIUMTEXT().with_variant(Text, "sqlite")


def enum_type(*values: str, sqlite_len: int = 32):
    """MySQL ENUM，SQLite 回落为 VARCHAR。

    SQLite 没有枚举约束，取值合法性由 Pydantic schema 与 Service 层保证。
    """
    return mysql.ENUM(*values).with_variant(String(sqlite_len), "sqlite")


__all__ = ["BIGINT_U", "TINY01", "TINY_PLAIN", "MEDIUMTEXT_P", "enum_type"]
