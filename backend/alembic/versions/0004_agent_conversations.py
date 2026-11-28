"""Add durable Agent turn and audit state, including resumption after partial DDL."""

import re

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import DATETIME, VARCHAR

revision = "0004_agent_conversations"
down_revision = "0003_phase1_core_schema"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("agent_conversations", "active_request_key", VARCHAR(36)),
    ("agent_conversations", "lease_until", DATETIME()),
    ("agent_messages", "request_key", VARCHAR(36)),
    ("agent_messages", "state", VARCHAR(16)),
    ("agent_tool_calls", "execution_state", VARCHAR(16)),
    ("agent_tool_calls", "started_at", DATETIME()),
)
_INDEXES = (
    ("idx_agent_msg_page", ("conversation_id", "id"), False),
    ("ux_agent_msg_request", ("conversation_id", "request_key", "role"), True),
)


def agent_columns() -> tuple[tuple[str, sa.Column], ...]:
    """Fresh column definitions shared with the SQLite guard for this revision."""
    return tuple((table, sa.Column(name, datatype, nullable=True)) for table, name, datatype in _COLUMNS)


def _index_matches(bind, index, columns, unique) -> bool:
    if tuple(index["column_names"]) != columns or bool(index["unique"]) != unique:
        return False
    name = index["name"]
    if bind.dialect.name == "sqlite":
        # Reflection omits key order/collation. All expected keys are ascending and binary.
        keys = bind.exec_driver_sql(f'PRAGMA index_xinfo("{name}")').mappings()
        return tuple((row["name"], row["desc"], row["coll"]) for row in keys if row["key"]) == tuple(
            (column, 0, "BINARY") for column in columns
        ) and index.get("dialect_options", {}).get("sqlite_where") is None
    # A prefix key or invisible index can reflect as the same list of column names.
    keys = bind.execute(sa.text(
        "SELECT COLLATION, SUB_PART, INDEX_TYPE, IS_VISIBLE, EXPRESSION "
        "FROM information_schema.statistics "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'agent_messages' AND INDEX_NAME = :name "
        "ORDER BY SEQ_IN_INDEX"
    ), {"name": name})
    return tuple(tuple(row) for row in keys) == (("A", None, "BTREE", "YES", None),) * len(columns)


def _existing_objects(bind) -> tuple[set[tuple[str, str]], set[str]]:
    inspector = sa.inspect(bind)
    tables = {table: {col["name"]: col for col in inspector.get_columns(table)}
              for table in dict.fromkeys(table for table, _, _ in _COLUMNS)}
    checks = {table: inspector.get_check_constraints(table) for table in tables}
    existing_columns = set()
    for table, expected in agent_columns():
        name = expected.name
        column = tables[table].get(name)
        if column is None:
            continue
        if (
            column["type"].compile(dialect=bind.dialect) != expected.type.compile(dialect=bind.dialect)
            or column["nullable"] != expected.nullable
            or column.get("default") is not None
            or column.get("computed") is not None
            or any(re.search(rf"\b{re.escape(name)}\b", constraint["sqltext"], re.IGNORECASE)
                   for constraint in checks[table])
        ):
            raise RuntimeError(f"0004 schema mismatch: {table}.{name}")
        existing_columns.add((table, name))

    indexes = {index["name"]: index for index in inspector.get_indexes("agent_messages")}
    if bind.dialect.name == "sqlite":
        # SQLAlchemy can omit expression indexes from reflection, and index names are database-wide.
        names = set(bind.execute(sa.text("SELECT name FROM sqlite_master WHERE type = 'index'")).scalars())
        for name, _, _ in _INDEXES:
            if name in names and name not in indexes:
                raise RuntimeError(f"0004 schema mismatch: agent_messages.{name}")
    existing_indexes = set()
    for name, columns, unique in _INDEXES:
        if name in indexes:
            if not _index_matches(bind, indexes[name], columns, unique):
                raise RuntimeError(f"0004 schema mismatch: agent_messages.{name}")
            existing_indexes.add(name)
    return existing_columns, existing_indexes


def upgrade() -> None:
    # Offline SQL targets the untouched 0003 schema. Online preflight rejects drift before writing.
    context = op.get_context()
    columns, indexes = (set(), set()) if context.as_sql else _existing_objects(op.get_bind())
    for table, column in agent_columns():
        if (table, column.name) not in columns:
            op.add_column(table, column)
    for name, keys, unique in _INDEXES:
        if name not in indexes:
            op.create_index(name, "agent_messages", list(keys), unique=unique)
    if not context.as_sql:
        # Check what the database actually created before writing the Alembic revision.
        _existing_objects(op.get_bind())


def downgrade() -> None:
    op.drop_index("ux_agent_msg_request", table_name="agent_messages")
    op.drop_index("idx_agent_msg_page", table_name="agent_messages")
    op.drop_column("agent_tool_calls", "started_at")
    op.drop_column("agent_tool_calls", "execution_state")
    op.drop_column("agent_messages", "state")
    op.drop_column("agent_messages", "request_key")
    op.drop_column("agent_conversations", "lease_until")
    op.drop_column("agent_conversations", "active_request_key")
