"""Add confirmed activity links and immutable matching audit payloads."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "0007_plan_activity_matches"
down_revision = "0006_agent_training_plans"
branch_labels = None
depends_on = None

SQLITE_COLUMNS = {
    "training_plan_sessions": (
        ("matched_activity_id", "INTEGER", False, False),
        ("match_evidence", "JSON", False, False),
        ("match_revision", "INTEGER", True, False),
    ),
    "agent_action_events": (("details_json", "JSON", False, False),),
}
FOREIGN_KEYS = {
    "training_plan_sessions": ((("matched_activity_id",), "activities", ("id",), "SET NULL"),),
}


def upgrade() -> None:
    dialect = op.get_context().dialect.name
    if dialect == "sqlite":
        op.execute(
            "ALTER TABLE training_plan_sessions ADD COLUMN matched_activity_id INTEGER "
            "CONSTRAINT fk_tps_matched_activity REFERENCES activities(id) ON DELETE SET NULL"
        )
    else:
        op.add_column("training_plan_sessions", sa.Column("matched_activity_id", mysql.BIGINT(unsigned=True)))
        op.create_foreign_key(
            "fk_tps_matched_activity", "training_plan_sessions", "activities",
            ["matched_activity_id"], ["id"], ondelete="SET NULL",
        )
    op.add_column("training_plan_sessions", sa.Column("match_evidence", mysql.JSON()))
    op.add_column("training_plan_sessions", sa.Column("match_revision", mysql.INTEGER(), server_default="0", nullable=False))
    op.add_column("agent_action_events", sa.Column("details_json", mysql.JSON()))
    op.create_index("ux_tps_activity", "training_plan_sessions", ["matched_activity_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ux_tps_activity", table_name="training_plan_sessions")
    if op.get_context().dialect.name != "sqlite":
        op.drop_constraint("fk_tps_matched_activity", "training_plan_sessions", type_="foreignkey")
    op.drop_column("training_plan_sessions", "matched_activity_id")
    op.drop_column("training_plan_sessions", "match_evidence")
    op.drop_column("training_plan_sessions", "match_revision")
    op.drop_column("agent_action_events", "details_json")

