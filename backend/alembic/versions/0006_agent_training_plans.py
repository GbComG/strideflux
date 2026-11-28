"""Add Agent D plan containers, weeks, sessions, confirmations and events."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "0006_agent_training_plans"
down_revision = "0005_agent_training_memory"
branch_labels = None
depends_on = None

INDEX_SHAPES = {'training_plans': (('ux_tp_owner_id', ('user_id', 'id'), True),
                    ('ux_tp_request', ('user_id', 'request_key'), True),
                    ('ux_tp_version', ('user_id', 'plan_group_key', 'version'), True)),
 'training_plan_weeks': (('ux_tpw_index', ('user_id', 'plan_id', 'week_index'), True),
                         ('ux_tpw_owner_id', ('user_id', 'id'), True)),
 'training_plan_sessions': (('ux_tps_index', ('user_id', 'week_id', 'session_index'), True),),
 'agent_action_confirmations': (('idx_aac_expiry', ('expires_at',), False),
                                ('ux_aac_digest', ('user_id', 'token_sha256'), True)),
 'agent_action_events': (('ux_aae_confirmation', ('confirmation_id',), True),)}

SQLITE_COLUMNS = {'training_plans': (('id', 'INTEGER', True, True),
                    ('user_id', 'INTEGER', True, False),
                    ('goal_id', 'INTEGER', False, False),
                    ('goal_version', 'INTEGER', False, False),
                    ('plan_group_key', 'VARCHAR(36)', True, False),
                    ('version', 'INTEGER', True, False),
                    ('request_key', 'VARCHAR(36)', True, False),
                    ('request_sha256', 'VARCHAR(64)', True, False),
                    ('title', 'VARCHAR(128)', True, False),
                    ('cycle_phase', 'VARCHAR(16)', False, False),
                    ('status', 'VARCHAR(16)', True, False),
                    ('start_date', 'DATE', True, False),
                    ('end_date', 'DATE', True, False),
                    ('created_at', 'DATETIME', True, False),
                    ('confirmed_at', 'DATETIME', False, False),
                    ('activated_at', 'DATETIME', False, False)),
 'training_plan_weeks': (('id', 'INTEGER', True, True),
                         ('user_id', 'INTEGER', True, False),
                         ('plan_id', 'INTEGER', True, False),
                         ('week_index', 'INTEGER', True, False),
                         ('week_start', 'DATE', True, False),
                         ('week_end', 'DATE', True, False),
                         ('volume_target_m', 'INTEGER', False, False),
                         ('focus', 'VARCHAR(128)', False, False)),
 'training_plan_sessions': (('id', 'INTEGER', True, True),
                            ('user_id', 'INTEGER', True, False),
                            ('week_id', 'INTEGER', True, False),
                            ('session_index', 'INTEGER', True, False),
                            ('session_date', 'DATE', True, False),
                            ('session_type', 'VARCHAR(32)', True, False),
                            ('target_distance_m', 'INTEGER', False, False),
                            ('target_duration_s', 'INTEGER', False, False),
                            ('target_pace_s_per_km', 'INTEGER', False, False),
                            ('target_hr_zone', 'VARCHAR(8)', False, False),
                            ('content', 'VARCHAR(512)', False, False)),
 'agent_action_confirmations': (('id', 'INTEGER', True, True),
                                ('user_id', 'INTEGER', True, False),
                                ('token_sha256', 'VARCHAR(64)', True, False),
                                ('action', 'VARCHAR(16)', True, False),
                                ('payload_sha256', 'VARCHAR(64)', True, False),
                                ('expected_version', 'INTEGER', False, False),
                                ('expires_at', 'DATETIME', True, False),
                                ('consumed_at', 'DATETIME', False, False),
                                ('result_plan_id', 'INTEGER', False, False)),
 'agent_action_events': (('id', 'INTEGER', True, True),
                         ('user_id', 'INTEGER', True, False),
                         ('plan_id', 'INTEGER', True, False),
                         ('confirmation_id', 'INTEGER', True, False),
                         ('action', 'VARCHAR(16)', True, False),
                         ('from_status', 'VARCHAR(16)', False, False),
                         ('to_status', 'VARCHAR(16)', True, False),
                         ('created_at', 'DATETIME', True, False))}

FOREIGN_KEYS = {'training_plans': ((('goal_id',), 'training_goals', ('id',), 'SET NULL'),
                    (('user_id',), 'users', ('id',), 'CASCADE')),
 'training_plan_weeks': ((('user_id', 'plan_id'), 'training_plans', ('user_id', 'id'), 'CASCADE'),),
 'training_plan_sessions': ((('user_id', 'week_id'), 'training_plan_weeks', ('user_id', 'id'), 'CASCADE'),),
 'agent_action_confirmations': ((('result_plan_id',), 'training_plans', ('id',), 'SET NULL'),
                                (('user_id',), 'users', ('id',), 'CASCADE')),
 'agent_action_events': ((('confirmation_id',), 'agent_action_confirmations', ('id',), 'CASCADE'),
                         (('plan_id',), 'training_plans', ('id',), 'CASCADE'),
                         (('user_id',), 'users', ('id',), 'CASCADE'))}

def upgrade() -> None:
    op.create_table('training_plans',
        sa.Column('id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
        sa.Column('user_id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), nullable=False),
        sa.Column('goal_id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), nullable=True),
        sa.Column('goal_version', mysql.INTEGER(), nullable=True),
        sa.Column('plan_group_key', mysql.VARCHAR(length=36), nullable=False),
        sa.Column('version', mysql.INTEGER(), nullable=False),
        sa.Column('request_key', mysql.VARCHAR(length=36), nullable=False),
        sa.Column('request_sha256', mysql.VARCHAR(length=64), nullable=False),
        sa.Column('title', mysql.VARCHAR(length=128), nullable=False),
        sa.Column('cycle_phase', mysql.VARCHAR(length=16), nullable=True),
        sa.Column('status', mysql.VARCHAR(length=16), nullable=False),
        sa.Column('start_date', sa.Date(), nullable=False),
        sa.Column('end_date', sa.Date(), nullable=False),
        sa.Column('created_at', mysql.DATETIME(), nullable=False),
        sa.Column('confirmed_at', mysql.DATETIME(), nullable=True),
        sa.Column('activated_at', mysql.DATETIME(), nullable=True),
        sa.CheckConstraint("status IN ('draft','confirmed','active','completed','archived','superseded')", name=op.f('ck_training_plans_status')),
        sa.CheckConstraint('start_date <= end_date AND version > 0', name=op.f('ck_training_plans_range')),
        sa.ForeignKeyConstraint(['goal_id'], ['training_goals.id'], name='fk_tp_goal', ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name='fk_tp_user', ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_training_plans'))
    )
    op.create_index('ux_tp_owner_id', 'training_plans', ['user_id', 'id'], unique=True)
    op.create_index('ux_tp_request', 'training_plans', ['user_id', 'request_key'], unique=True)
    op.create_index('ux_tp_version', 'training_plans', ['user_id', 'plan_group_key', 'version'], unique=True)
    op.create_table('training_plan_weeks',
        sa.Column('id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
        sa.Column('user_id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), nullable=False),
        sa.Column('plan_id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), nullable=False),
        sa.Column('week_index', mysql.INTEGER(), nullable=False),
        sa.Column('week_start', sa.Date(), nullable=False),
        sa.Column('week_end', sa.Date(), nullable=False),
        sa.Column('volume_target_m', mysql.INTEGER(), nullable=True),
        sa.Column('focus', mysql.VARCHAR(length=128), nullable=True),
        sa.CheckConstraint('week_start <= week_end AND week_index > 0', name=op.f('ck_training_plan_weeks_range')),
        sa.ForeignKeyConstraint(['user_id', 'plan_id'], ['training_plans.user_id', 'training_plans.id'], name='fk_tpw_plan', ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_training_plan_weeks'))
    )
    op.create_index('ux_tpw_index', 'training_plan_weeks', ['user_id', 'plan_id', 'week_index'], unique=True)
    op.create_index('ux_tpw_owner_id', 'training_plan_weeks', ['user_id', 'id'], unique=True)
    op.create_table('training_plan_sessions',
        sa.Column('id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
        sa.Column('user_id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), nullable=False),
        sa.Column('week_id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), nullable=False),
        sa.Column('session_index', mysql.INTEGER(), nullable=False),
        sa.Column('session_date', sa.Date(), nullable=False),
        sa.Column('session_type', mysql.VARCHAR(length=32), nullable=False),
        sa.Column('target_distance_m', mysql.INTEGER(), nullable=True),
        sa.Column('target_duration_s', mysql.INTEGER(), nullable=True),
        sa.Column('target_pace_s_per_km', mysql.INTEGER(), nullable=True),
        sa.Column('target_hr_zone', mysql.VARCHAR(length=8), nullable=True),
        sa.Column('content', mysql.VARCHAR(length=512), nullable=True),
        sa.CheckConstraint('session_index > 0', name=op.f('ck_training_plan_sessions_index')),
        sa.ForeignKeyConstraint(['user_id', 'week_id'], ['training_plan_weeks.user_id', 'training_plan_weeks.id'], name='fk_tps_week', ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_training_plan_sessions'))
    )
    op.create_index('ux_tps_index', 'training_plan_sessions', ['user_id', 'week_id', 'session_index'], unique=True)
    op.create_table('agent_action_confirmations',
        sa.Column('id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
        sa.Column('user_id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), nullable=False),
        sa.Column('token_sha256', mysql.VARCHAR(length=64), nullable=False),
        sa.Column('action', mysql.VARCHAR(length=16), nullable=False),
        sa.Column('payload_sha256', mysql.VARCHAR(length=64), nullable=False),
        sa.Column('expected_version', mysql.INTEGER(), nullable=True),
        sa.Column('expires_at', mysql.DATETIME(), nullable=False),
        sa.Column('consumed_at', mysql.DATETIME(), nullable=True),
        sa.Column('result_plan_id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), nullable=True),
        sa.ForeignKeyConstraint(['result_plan_id'], ['training_plans.id'], name='fk_aac_result', ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name='fk_aac_user', ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_agent_action_confirmations'))
    )
    op.create_index('idx_aac_expiry', 'agent_action_confirmations', ['expires_at'], unique=False)
    op.create_index('ux_aac_digest', 'agent_action_confirmations', ['user_id', 'token_sha256'], unique=True)
    op.create_table('agent_action_events',
        sa.Column('id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
        sa.Column('user_id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), nullable=False),
        sa.Column('plan_id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), nullable=False),
        sa.Column('confirmation_id', mysql.BIGINT(unsigned=True).with_variant(sa.Integer(), 'sqlite'), nullable=False),
        sa.Column('action', mysql.VARCHAR(length=16), nullable=False),
        sa.Column('from_status', mysql.VARCHAR(length=16), nullable=True),
        sa.Column('to_status', mysql.VARCHAR(length=16), nullable=False),
        sa.Column('created_at', mysql.DATETIME(), nullable=False),
        sa.ForeignKeyConstraint(['confirmation_id'], ['agent_action_confirmations.id'], name='fk_aae_confirmation', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['plan_id'], ['training_plans.id'], name='fk_aae_plan', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name='fk_aae_user', ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_agent_action_events'))
    )
    op.create_index('ux_aae_confirmation', 'agent_action_events', ['confirmation_id'], unique=True)

def downgrade() -> None:
    for name in reversed(tuple(INDEX_SHAPES)):
        op.drop_table(name)
