"""imported_files.user_id 补外键（契约 T-05 处置）+ SQLite 同步互斥索引

背景：其余业务表对 users(id) 都有外键，只有 imported_files 缺；补上后与
`schema.sql` 一致，用户删除时导入记录随之级联，避免孤儿行。

双数据库补充（2026-11-17）：SQLite 会静默丢弃 `SELECT ... FOR UPDATE`，
SyncService 的"同一数据源最多一条 running 任务"不变量需要数据库级兜底，
故额外创建**仅 SQLite 存在**的局部唯一索引 `uk_job_running`。
MySQL 侧不创建该索引（继续由 FOR UPDATE 保证），因此 MySQL 迁移 SQL 与改造前
逐字节一致——由 `tests/test_dual_db.py` 的快照断言守护。

Revision ID: 0002_file_user_fk
Revises: 32787f496365
Create Date: 2026-11-16
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_file_user_fk"
down_revision: str | None = "32787f496365"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RUNNING_JOB_INDEX = "uk_job_running"


def _is_sqlite() -> bool:
    return op.get_bind().dialect.name == "sqlite"


def upgrade() -> None:
    # 用 batch 模式：SQLite 不支持 ALTER TABLE ADD CONSTRAINT，batch 会在 SQLite 上
    # 重建表；MySQL 上仍生成普通的 ALTER TABLE ... ADD CONSTRAINT（离线 SQL 不变）。
    with op.batch_alter_table("imported_files") as batch_op:
        batch_op.create_foreign_key(
            "fk_file_user",
            "users",
            ["user_id"],
            ["id"],
            ondelete="CASCADE",
        )
    if _is_sqlite():
        op.create_index(
            _RUNNING_JOB_INDEX,
            "sync_jobs",
            ["data_source_id"],
            unique=True,
            sqlite_where=sa.text("status = 'running'"),
        )


def downgrade() -> None:
    if _is_sqlite():
        op.drop_index(_RUNNING_JOB_INDEX, table_name="sync_jobs")
    with op.batch_alter_table("imported_files") as batch_op:
        batch_op.drop_constraint("fk_file_user", type_="foreignkey")
