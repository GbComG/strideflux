"""Store budget and display currencies without rewriting historical settlement.

Revision ID: 0012_agent_currencies
Revises: 0011_model_pricing
"""
import sqlalchemy as sa
from alembic import op

revision = "0012_agent_currencies"
down_revision = "0011_model_pricing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    db = op.get_bind()
    offline = op.get_context().as_sql
    if not offline and db.dialect.name == "sqlite" and not db.connection.driver_connection.in_transaction:
        db.exec_driver_sql("BEGIN IMMEDIATE")
    for table, columns in (
        ("user_settings", (sa.Column("agent_currency_json", sa.JSON()),)),
        ("agent_budget_counters", (sa.Column("budget_currency", sa.String(3), nullable=False, server_default="CNY"),)),
        ("agent_usage", (
            sa.Column("budget_currency", sa.String(3), nullable=False, server_default="CNY"),
            sa.Column("display_currency", sa.String(3)),
            sa.Column("cost_display_units", sa.BigInteger()),
        )),
    ):
        present = set() if offline else {item["name"] for item in sa.inspect(db).get_columns(table)}
        for column in columns:
            if column.name not in present:
                op.add_column(table, column)
    # Old budget counters and converted cost units were denominated in CNY.


def downgrade() -> None:
    db = op.get_bind()
    if not op.get_context().as_sql:
        for table in ("agent_budget_counters", "agent_usage"):
            if db.execute(sa.text(f"SELECT 1 FROM {table} WHERE budget_currency <> 'CNY' LIMIT 1")).first():
                raise RuntimeError("Non-CNY budget history requires preserving schema 0012")
    for column in ("cost_display_units", "display_currency", "budget_currency"):
        op.drop_column("agent_usage", column)
    op.drop_column("agent_budget_counters", "budget_currency")
    op.drop_column("user_settings", "agent_currency_json")
