"""Create model profiles and the route assignments used for the global default.

Revision ID: 0009_model_profiles
Revises: 0008_agent_usage_budget
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0009_model_profiles"
down_revision = "0008_agent_usage_budget"
branch_labels = None
depends_on = None

ID = mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), "sqlite")


SQLITE_COLUMNS = {
    "model_profiles": (
        ("id", "INTEGER", True, True), ("user_id", "INTEGER", True, False),
        ("name", "VARCHAR(64)", True, False), ("provider_key", "VARCHAR(32)", True, False),
        ("base_url", "VARCHAR(512)", False, False), ("model", "VARCHAR(128)", False, False),
        ("api_key_enc", "VARBINARY(2048)", False, False), ("temperature", "DECIMAL(3,2)", False, False),
        ("max_tokens", "INTEGER", False, False), ("enabled", "BOOLEAN", True, False),
        ("legacy_imported", "BOOLEAN", True, False), ("revision", "INTEGER", True, False),
        ("connection_status", "VARCHAR(32)", False, False), ("tested_at", "DATETIME", False, False),
        ("created_at", "DATETIME", True, False), ("updated_at", "DATETIME", True, False),
    ),
    "model_routes": (
        ("id", "INTEGER", True, True), ("user_id", "INTEGER", True, False),
        ("scope", "VARCHAR(8)", True, False), ("agent_key", "VARCHAR(32)", True, False),
        ("task_key", "VARCHAR(32)", True, False), ("profile_id", "INTEGER", True, False),
    ),
}
FOREIGN_KEYS = {
    "model_profiles": ((("user_id",), "users", ("id",), "CASCADE"),),
    "model_routes": ((("user_id", "profile_id"), "model_profiles", ("user_id", "id"), "RESTRICT"),),
}


def upgrade() -> None:
    db = op.get_bind()
    offline = op.get_context().as_sql
    if not offline and db.dialect.name == "sqlite" and not db.connection.driver_connection.in_transaction:
        db.exec_driver_sql("BEGIN IMMEDIATE")
    existing = set() if offline else set(sa.inspect(db).get_table_names())
    if "model_profiles" not in existing:
        op.create_table(
            "model_profiles",
            sa.Column("id", ID, primary_key=True, autoincrement=True),
            sa.Column("user_id", ID, nullable=False),
            sa.Column("name", sa.String(64), nullable=False),
            sa.Column("provider_key", sa.String(32), nullable=False),
            sa.Column("base_url", sa.String(512)),
            sa.Column("model", sa.String(128)),
            sa.Column("api_key_enc", mysql.VARBINARY(2048)),
            sa.Column("temperature", mysql.DECIMAL(3, 2)),
            sa.Column("max_tokens", sa.Integer()),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("1")),
            sa.Column("legacy_imported", sa.Boolean(), nullable=False, server_default=sa.text("0")),
            sa.Column("revision", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("connection_status", sa.String(32)),
            sa.Column("tested_at", mysql.DATETIME()),
            sa.Column("created_at", mysql.DATETIME(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", mysql.DATETIME(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_model_profile_user", ondelete="CASCADE"),
            sa.UniqueConstraint("user_id", "name", name="uk_model_profile_name"),
            sa.UniqueConstraint("user_id", "id", name="uk_model_profile_owner_id"),
            sqlite_autoincrement=True,
        )
    if "model_routes" not in existing:
        op.create_table(
            "model_routes",
            sa.Column("id", ID, primary_key=True, autoincrement=True),
            sa.Column("user_id", ID, nullable=False),
            sa.Column("scope", sa.String(8), nullable=False),
            sa.Column("agent_key", sa.String(32), nullable=False),
            sa.Column("task_key", sa.String(32), nullable=False),
            sa.Column("profile_id", ID, nullable=False),
            sa.ForeignKeyConstraint(
                ["user_id", "profile_id"], ["model_profiles.user_id", "model_profiles.id"],
                name="fk_model_route_profile_owner", ondelete="RESTRICT",
            ),
            sa.UniqueConstraint("user_id", "scope", "agent_key", "task_key", name="uk_model_route_scope"),
        )

    route_indexes = set() if offline else {index["name"] for index in sa.inspect(db).get_indexes("model_routes")}
    # InnoDB creates the supporting index with the same name as the foreign key.
    if db.dialect.name == "sqlite" and "fk_model_route_profile_owner" not in route_indexes:
        op.create_index("fk_model_route_profile_owner", "model_routes", ["user_id", "profile_id"])

    # Copy ciphertext in SQL. A partial or unreadable predecessor remains selectable for repair.
    op.execute(sa.text("""
        INSERT INTO model_profiles
            (user_id, name, provider_key, base_url, model, api_key_enc, temperature,
             max_tokens, legacy_imported, created_at, updated_at)
        SELECT s.user_id, :name, 'custom', s.llm_base_url, s.llm_model, s.llm_api_key_enc,
               s.llm_temperature, s.llm_max_tokens, 1, s.created_at, s.updated_at
        FROM user_settings AS s
        LEFT JOIN model_profiles AS p ON p.user_id = s.user_id AND p.legacy_imported = 1
        WHERE p.id IS NULL AND (
          NULLIF(TRIM(s.llm_base_url), '') IS NOT NULL OR
          NULLIF(TRIM(s.llm_model), '') IS NOT NULL OR s.llm_api_key_enc IS NOT NULL
        )
    """).bindparams(sa.bindparam("name", "旧模型配置", literal_execute=True)))
    op.execute(sa.text("""
        INSERT INTO model_routes (user_id, scope, agent_key, task_key, profile_id)
        SELECT p.user_id, 'system', '', '', p.id FROM model_profiles AS p
        LEFT JOIN model_routes AS r ON r.user_id = p.user_id AND r.scope = 'system'
           AND r.agent_key = '' AND r.task_key = ''
        WHERE p.legacy_imported = 1 AND r.id IS NULL
    """))


def downgrade() -> None:
    op.drop_table("model_routes")
    op.drop_table("model_profiles")
