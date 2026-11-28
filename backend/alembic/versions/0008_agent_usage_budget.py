"""Add the Agent per-attempt ledger and strict budget counters."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "0008_agent_usage_budget"
down_revision = "0007_plan_activity_matches"
branch_labels = None
depends_on = None

SQLITE_COLUMNS = {'agent_budget_counters': (('id', 'INTEGER', True, True),
                           ('user_id', 'INTEGER', True, False),
                           ('period_type', 'VARCHAR(8)', True, False),
                           ('period_key', 'VARCHAR(10)', True, False),
                           ('limit_units', 'BIGINT', True, False),
                           ('reserved_units', 'BIGINT', True, False),
                           ('spent_units', 'BIGINT', True, False),
                           ('updated_at', 'DATETIME', True, False)),
 'agent_usage': (('id', 'INTEGER', True, True),
                 ('user_id', 'INTEGER', True, False),
                 ('run_id', 'VARCHAR(36)', True, False),
                 ('attempt_no', 'INTEGER', True, False),
                 ('conversation_id', 'INTEGER', False, False),
                 ('message_id', 'INTEGER', False, False),
                 ('purpose', 'VARCHAR(16)', True, False),
                 ('provider', 'VARCHAR(32)', True, False),
                 ('model', 'VARCHAR(128)', True, False),
                 ('response_model', 'VARCHAR(128)', False, False),
                 ('price_version', 'VARCHAR(32)', False, False),
                 ('currency', 'VARCHAR(3)', False, False),
                 ('prompt_price_units', 'BIGINT', False, False),
                 ('completion_price_units', 'BIGINT', False, False),
                 ('cached_price_units', 'BIGINT', False, False),
                 ('fx_rate_units', 'BIGINT', False, False),
                 ('prompt_bound', 'INTEGER', False, False),
                 ('completion_bound', 'INTEGER', False, False),
                 ('prompt_tokens', 'INTEGER', False, False),
                 ('completion_tokens', 'INTEGER', False, False),
                 ('cached_tokens', 'INTEGER', False, False),
                 ('reasoning_tokens', 'INTEGER', False, False),
                 ('total_tokens', 'INTEGER', False, False),
                 ('reserved_units', 'BIGINT', True, False),
                 ('cost_units', 'BIGINT', True, False),
                 ('cost_original_units', 'BIGINT', True, False),
                 ('estimated', 'BOOLEAN', True, False),
                 ('status', 'VARCHAR(24)', True, False),
                 ('error_code', 'VARCHAR(32)', False, False),
                 ('latency_ms', 'INTEGER', False, False),
                 ('budget_day', 'DATE', True, False),
                 ('created_at', 'DATETIME', True, False),
                 ('settled_at', 'DATETIME', False, False))}
FOREIGN_KEYS = {'agent_budget_counters': ((('user_id',), 'users', ('id',), 'CASCADE'),),
 'agent_usage': ((('conversation_id',), 'agent_conversations', ('id',), 'SET NULL'),
                 (('message_id',), 'agent_messages', ('id',), 'SET NULL'),
                 (('user_id',), 'users', ('id',), 'CASCADE'))}
INDEXES = (('uk_budget_counter', 'agent_budget_counters', ('user_id', 'period_type', 'period_key'), True),
 ('ix_usage_model', 'agent_usage', ('user_id', 'provider', 'model', 'budget_day'), False),
 ('ix_usage_recovery', 'agent_usage', ('status', 'created_at', 'id'), False),
 ('ix_usage_retention', 'agent_usage', ('created_at', 'id'), False),
 ('ix_usage_user_created', 'agent_usage', ('user_id', 'created_at'), False),
 ('ix_usage_user_day', 'agent_usage', ('user_id', 'budget_day'), False),
 ('uk_usage_attempt', 'agent_usage', ('user_id', 'run_id', 'attempt_no'), True))


def upgrade() -> None:
    op.create_table('agent_budget_counters',
        sa.Column('id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
        sa.Column('user_id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), nullable=False),
        sa.Column('period_type', sa.String(length=8), nullable=False),
        sa.Column('period_key', sa.String(length=10), nullable=False),
        sa.Column('limit_units', sa.BigInteger(), nullable=False),
        sa.Column('reserved_units', sa.BigInteger(), nullable=False),
        sa.Column('spent_units', sa.BigInteger(), nullable=False),
        sa.Column('updated_at', mysql.DATETIME(), nullable=False),
        sa.CheckConstraint("period_type IN ('day', 'month')", name=op.f('ck_agent_budget_counters_period')),
        sa.CheckConstraint('limit_units > 0 AND reserved_units >= 0 AND spent_units >= 0', name=op.f('ck_agent_budget_counters_amounts')),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_agent_budget_counters_user_id'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_agent_budget_counters'))
    )
    op.create_index('uk_budget_counter', 'agent_budget_counters', ['user_id', 'period_type', 'period_key'], unique=True)
    op.create_table('agent_usage',
        sa.Column('id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
        sa.Column('user_id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('attempt_no', sa.Integer(), nullable=False),
        sa.Column('conversation_id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), nullable=True),
        sa.Column('message_id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), nullable=True),
        sa.Column('purpose', sa.String(length=16), nullable=False),
        sa.Column('provider', sa.String(length=32), nullable=False),
        sa.Column('model', sa.String(length=128), nullable=False),
        sa.Column('response_model', sa.String(length=128), nullable=True),
        sa.Column('price_version', sa.String(length=32), nullable=True),
        sa.Column('currency', sa.String(length=3), nullable=True),
        sa.Column('prompt_price_units', sa.BigInteger(), nullable=True),
        sa.Column('completion_price_units', sa.BigInteger(), nullable=True),
        sa.Column('cached_price_units', sa.BigInteger(), nullable=True),
        sa.Column('fx_rate_units', sa.BigInteger(), nullable=True),
        sa.Column('prompt_bound', sa.Integer(), nullable=True),
        sa.Column('completion_bound', sa.Integer(), nullable=True),
        sa.Column('prompt_tokens', sa.Integer(), nullable=True),
        sa.Column('completion_tokens', sa.Integer(), nullable=True),
        sa.Column('cached_tokens', sa.Integer(), nullable=True),
        sa.Column('reasoning_tokens', sa.Integer(), nullable=True),
        sa.Column('total_tokens', sa.Integer(), nullable=True),
        sa.Column('reserved_units', sa.BigInteger(), nullable=False),
        sa.Column('cost_units', sa.BigInteger(), nullable=False),
        sa.Column('cost_original_units', sa.BigInteger(), nullable=False),
        sa.Column('estimated', sa.Boolean(), nullable=False),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('error_code', sa.String(length=32), nullable=True),
        sa.Column('latency_ms', sa.Integer(), nullable=True),
        sa.Column('budget_day', sa.Date(), nullable=False),
        sa.Column('created_at', mysql.DATETIME(), nullable=False),
        sa.Column('settled_at', mysql.DATETIME(), nullable=True),
        sa.CheckConstraint("status IN ('reserved','success','failed','timeout','cancelled','unknown','budget_rejected','price_unavailable','abandoned')", name=op.f('ck_agent_usage_status')),
        sa.CheckConstraint('reserved_units >= 0 AND cost_units >= 0 AND cost_original_units >= 0', name=op.f('ck_agent_usage_amounts')),
        sa.ForeignKeyConstraint(['conversation_id'], ['agent_conversations.id'], name=op.f('fk_agent_usage_conversation_id'), ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['message_id'], ['agent_messages.id'], name=op.f('fk_agent_usage_message_id'), ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_agent_usage_user_id'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_agent_usage'))
    )
    op.create_index('ix_usage_model', 'agent_usage', ['user_id', 'provider', 'model', 'budget_day'], unique=False)
    op.create_index('ix_usage_recovery', 'agent_usage', ['status', 'created_at', 'id'], unique=False)
    op.create_index('ix_usage_retention', 'agent_usage', ['created_at', 'id'], unique=False)
    op.create_index('ix_usage_user_created', 'agent_usage', ['user_id', 'created_at'], unique=False)
    op.create_index('ix_usage_user_day', 'agent_usage', ['user_id', 'budget_day'], unique=False)
    op.create_index('uk_usage_attempt', 'agent_usage', ['user_id', 'run_id', 'attempt_no'], unique=True)


def downgrade() -> None:
    op.drop_table("agent_usage")
    op.drop_table("agent_budget_counters")
