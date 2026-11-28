"""Create the versioned Agent C training memory tables."""

import re

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import DATETIME, INTEGER, JSON, SMALLINT, VARCHAR

revision = "0005_agent_training_memory"
down_revision = "0004_agent_conversations"
branch_labels = None
depends_on = None

_PREFIXES = (
    ("training_profile_facts", "tpf"),
    ("training_goals", "tg"),
    ("training_reviews", "tr"),
)
_ID = sa.dialects.mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), "sqlite")
_CHECKS = {
    "status": "status IN ('proposed', 'confirmed', 'rejected', 'superseded', 'deleted')",
    "source": "source IN ('user', 'device', 'computed', 'agent_inferred')",
    "versions": "version >= 1 AND (base_version IS NULL OR (base_version >= 1 AND base_version < version))",
    "active_slot": "(status = 'confirmed' AND active_slot IS NOT NULL AND active_slot = 1) "
                   "OR (status <> 'confirmed' AND active_slot IS NULL)",
}


# MySQL adds parentheses around comparisons when reflecting CHECK expressions.
_MYSQL_CHECKS = {
    **_CHECKS,
    "versions": "((version >= 1) and ((base_version is null) or ((base_version >= 1) and (base_version < version))))",
    "active_slot": "(((status = 'confirmed') and (active_slot is not null) and (active_slot = 1)) "
                   "or ((status <> 'confirmed') and (active_slot is null)))",
    "status": f"({_CHECKS['status']})",
    "source": f"({_CHECKS['source']})",
}


def _indexes(prefix: str) -> tuple[tuple[str, tuple[str, ...], bool], ...]:
    return (
        (f"ux_{prefix}_version", ("user_id", "memory_key", "version"), True),
        (f"ux_{prefix}_active", ("user_id", "memory_key", "active_slot"), True),
        (f"idx_{prefix}_status", ("user_id", "status", "id"), False),
    )


def memory_columns() -> tuple[sa.Column, ...]:
    """Return fresh column shapes for migration and SQLite guard checks."""
    return (
        sa.Column("id", _ID, primary_key=True, autoincrement=True),
        sa.Column("user_id", _ID, nullable=False),
        sa.Column("memory_key", VARCHAR(64), nullable=False),
        sa.Column("version", INTEGER(), nullable=False),
        sa.Column("status", VARCHAR(16), nullable=False),
        sa.Column("source", VARCHAR(16), nullable=False),
        sa.Column("value_json", JSON(none_as_null=True), nullable=False),
        sa.Column("active_slot", SMALLINT(), nullable=True),
        sa.Column("base_version", INTEGER(), nullable=True),
        sa.Column("source_conversation_id", _ID, nullable=True),
        sa.Column("source_message_id", _ID, nullable=True),
        sa.Column("created_at", DATETIME(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("decided_at", DATETIME(), nullable=True),
    )


def memory_checks() -> tuple[tuple[str, str], ...]:
    return tuple(_CHECKS.items())


def _create_table(table: str, prefix: str) -> None:
    op.create_table(
        table,
        *memory_columns(),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=f"fk_{prefix}_user", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["source_conversation_id"], ["agent_conversations.id"],
            name=f"fk_{prefix}_conversation", ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["source_message_id"], ["agent_messages.id"], name=f"fk_{prefix}_message", ondelete="SET NULL",
        ),
        *(sa.CheckConstraint(expression, name=op.f(f"ck_{table}_{suffix}")) for suffix, expression in _CHECKS.items()),
        *(sa.Index(name, *columns, unique=unique) for name, columns, unique in _indexes(prefix)),
    )


def _normalized_check(expression: str) -> str:
    return re.sub(r"_utf8mb[34](?=')|`|\s+", "", expression.lower())


def _mysql_table_indexes(bind, inspector, table: str, prefix: str) -> set[str]:
    columns = {column["name"]: column for column in inspector.get_columns(table)}
    if set(columns) != {column.name for column in memory_columns()}:
        raise RuntimeError(f"0005 schema mismatch: {table} columns")
    for expected in memory_columns():
        found = columns[expected.name]
        default = found.get("default")
        default = str(default).upper().removesuffix("()") if default is not None else None
        if (
            found["type"].compile(dialect=bind.dialect) != expected.type.compile(dialect=bind.dialect)
            or found["nullable"] != expected.nullable
            or default != ("CURRENT_TIMESTAMP" if expected.server_default is not None else None)
            or bool(found.get("autoincrement")) != expected.primary_key
            or found.get("computed") is not None
        ):
            raise RuntimeError(f"0005 schema mismatch: {table}.{expected.name}")
    if inspector.get_pk_constraint(table)["constrained_columns"] != ["id"]:
        raise RuntimeError(f"0005 schema mismatch: {table} primary key")

    foreign_keys = {
        fk["name"]: (
            fk["constrained_columns"], fk["referred_schema"], fk["referred_table"], fk["referred_columns"],
            fk.get("options", {}).get("ondelete"), fk.get("options", {}).get("onupdate"),
        )
        for fk in inspector.get_foreign_keys(table)
    }
    if foreign_keys != {
        f"fk_{prefix}_user": (["user_id"], None, "users", ["id"], "CASCADE", None),
        f"fk_{prefix}_conversation": (["source_conversation_id"], None, "agent_conversations", ["id"], "SET NULL", None),
        f"fk_{prefix}_message": (["source_message_id"], None, "agent_messages", ["id"], "SET NULL", None),
    }:
        raise RuntimeError(f"0005 schema mismatch: {table} foreign keys")

    checks = {check["name"]: _normalized_check(check["sqltext"]) for check in inspector.get_check_constraints(table)}
    enforced = set(bind.execute(sa.text(
        "SELECT CONSTRAINT_NAME FROM information_schema.table_constraints "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table "
        "AND CONSTRAINT_TYPE = 'CHECK' AND ENFORCED = 'YES'"
    ), {"table": table}).scalars())
    if set(checks) != enforced or set(checks) != {f"ck_{table}_{suffix}" for suffix in _CHECKS}:
        raise RuntimeError(f"0005 schema mismatch: {table} check constraints")
    for suffix, expression in _CHECKS.items():
        name = f"ck_{table}_{suffix}"
        if checks[name] not in {_normalized_check(expression), _normalized_check(_MYSQL_CHECKS[suffix])}:
            raise RuntimeError(f"0005 schema mismatch: {table}.{name}")

    indexes = {index["name"]: index for index in inspector.get_indexes(table)}
    existing = set()
    for name, keys, unique in _indexes(prefix):
        index = indexes.get(name)
        if index is None:
            continue
        details = bind.execute(sa.text(
            "SELECT COLLATION, SUB_PART, INDEX_TYPE, IS_VISIBLE, EXPRESSION "
            "FROM information_schema.statistics "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table AND INDEX_NAME = :name "
            "ORDER BY SEQ_IN_INDEX"
        ), {"table": table, "name": name})
        if (
            tuple(index["column_names"]) != keys
            or bool(index["unique"]) != unique
            or tuple(tuple(row) for row in details) != (("A", None, "BTREE", "YES", None),) * len(keys)
        ):
            raise RuntimeError(f"0005 schema mismatch: {table}.{name}")
        existing.add(name)
    return existing


def _upgrade_mysql(bind) -> None:
    inspector = sa.inspect(bind)
    existing = {
        table: _mysql_table_indexes(bind, inspector, table, prefix)
        for table, prefix in _PREFIXES
        if inspector.has_table(table)
    }
    for table, prefix in _PREFIXES:
        if table not in existing:
            _create_table(table, prefix)
        else:
            for name, columns, unique in _indexes(prefix):
                if name not in existing[table]:
                    op.create_index(name, table, list(columns), unique=unique)
    inspector.clear_cache()
    for table, prefix in _PREFIXES:
        if _mysql_table_indexes(bind, inspector, table, prefix) != {name for name, _, _ in _indexes(prefix)}:
            raise RuntimeError(f"0005 schema mismatch: {table} incomplete indexes")


def upgrade() -> None:
    if not op.get_context().as_sql and op.get_bind().dialect.name == "mysql":
        _upgrade_mysql(op.get_bind())
        return
    for table, prefix in _PREFIXES:
        _create_table(table, prefix)


def downgrade() -> None:
    for table, _ in reversed(_PREFIXES):
        op.drop_table(table)
