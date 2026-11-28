"""Retain source metadata alongside the per-attempt monetary snapshot.

Revision ID: 0011_model_pricing
Revises: 0010_model_routes
"""

import sqlalchemy as sa
from alembic import op

revision = "0011_model_pricing"
down_revision = "0010_model_routes"
branch_labels = None
depends_on = None
SQLITE_COLUMNS = (("pricing_snapshot_json", "JSON", False, False),)


def upgrade() -> None:
    db = op.get_bind()
    offline = op.get_context().as_sql
    if not offline and db.dialect.name == "sqlite" and not db.connection.driver_connection.in_transaction:
        db.exec_driver_sql("BEGIN IMMEDIATE")
    if offline or "pricing_snapshot_json" not in {column["name"] for column in sa.inspect(db).get_columns("agent_usage")}:
        op.add_column("agent_usage", sa.Column("pricing_snapshot_json", sa.JSON()))


def downgrade() -> None:
    op.drop_column("agent_usage", "pricing_snapshot_json")
