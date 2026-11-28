"""Add model route attribution to the immutable attempt ledger.

Revision ID: 0010_model_routes
Revises: 0009_model_profiles
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0010_model_routes"
down_revision = "0009_model_profiles"
branch_labels = None
depends_on = None

SQLITE_COLUMNS = (
    ("model_profile_id", "INTEGER", False, False), ("agent_key", "VARCHAR(32)", False, False),
    ("task_key", "VARCHAR(32)", False, False), ("route_scope", "VARCHAR(8)", False, False),
)
INDEXES = (
    ("ix_usage_profile_day", "agent_usage", ("user_id", "model_profile_id", "budget_day"), False),
    ("ix_usage_task_day", "agent_usage", ("user_id", "agent_key", "task_key", "budget_day"), False),
)


def upgrade() -> None:
    db = op.get_bind()
    offline = op.get_context().as_sql
    if not offline and db.dialect.name == "sqlite" and not db.connection.driver_connection.in_transaction:
        db.exec_driver_sql("BEGIN IMMEDIATE")
    columns = set() if offline else {column["name"] for column in sa.inspect(db).get_columns("agent_usage")}
    for column in (
        sa.Column("model_profile_id", mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), "sqlite")),
        sa.Column("agent_key", sa.String(32)),
        sa.Column("task_key", sa.String(32)),
        sa.Column("route_scope", sa.String(8)),
    ):
        if column.name not in columns:
            op.add_column("agent_usage", column)
    indexes = set() if offline else {index["name"] for index in sa.inspect(db).get_indexes("agent_usage")}
    for name, table, columns, unique in INDEXES:
        if name not in indexes:
            op.create_index(name, table, columns, unique=unique)


def downgrade() -> None:
    for name, table, _, _ in reversed(INDEXES):
        op.drop_index(name, table_name=table)
    for column, _, _, _ in reversed(SQLITE_COLUMNS):
        op.drop_column("agent_usage", column)
