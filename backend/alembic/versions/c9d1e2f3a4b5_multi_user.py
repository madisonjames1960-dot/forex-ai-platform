"""multi user: user_id on every per-user table, sign-up tokens, platform settings, broker accounts

Existing rows all belong to the owner (the platform had one user until now), so they are given the
owner's id. Nothing is deleted, except default rows made before any account existed.

Revision ID: c9d1e2f3a4b5
Revises: b8e2f4a6c1d3
Create Date: 2026-12-18
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'c9d1e2f3a4b5'
down_revision: Union[str, Sequence[str], None] = 'b8e2f4a6c1d3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNED = ["system_state", "risk_settings", "paper_account", "strategy_deployments", "positions", "decisions",
         "equity_snapshots", "ai_usage", "chat_messages", "research_reports", "push_subscriptions",
         "notification_settings", "notification_log", "custom_strategies", "jobs", "backtest_runs"]
SERIAL = ["system_state", "risk_settings", "paper_account", "notification_settings"]  # used fixed id 1 before


def upgrade() -> None:
    op.add_column('users', sa.Column('email_verified_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('users', sa.Column('last_login_at', sa.DateTime(timezone=True), nullable=True))
    # The owner signed up with the setup key, so their email counts as checked.
    op.execute("UPDATE users SET email_verified_at = created_at WHERE role = 'owner'")

    conn = op.get_bind()
    owner = conn.execute(sa.text(
        "SELECT id FROM users ORDER BY (role = 'owner') DESC, id LIMIT 1")).scalar()
    for t in OWNED:
        op.add_column(t, sa.Column('user_id', sa.Integer(), nullable=True))
        if owner is None:
            op.execute(f"DELETE FROM {t}")  # no account yet: only default rows can exist
        else:
            conn.execute(sa.text(f"UPDATE {t} SET user_id = :u"), {"u": owner})
        op.alter_column(t, 'user_id', nullable=False)
        op.create_foreign_key(f'fk_{t}_user', t, 'users', ['user_id'], ['id'])
        if t != 'ai_usage':
            op.create_index(f'ix_{t}_user_id', t, ['user_id'])
    # Rows that used a fixed id (1): make sure new users get fresh ids.
    for t in SERIAL:
        op.execute(f"CREATE SEQUENCE IF NOT EXISTS {t}_id_seq OWNED BY {t}.id")
        op.execute(f"ALTER TABLE {t} ALTER COLUMN id SET DEFAULT nextval('{t}_id_seq')")
        op.execute(f"SELECT setval('{t}_id_seq', COALESCE((SELECT MAX(id) FROM {t}), 0) + 1, false)")

    op.add_column('system_state', sa.Column('broker_account_id', sa.Integer(), nullable=True))
    op.add_column('system_state', sa.Column('live_unlocked_at', sa.DateTime(timezone=True), nullable=True))

    for t in ["system_state", "risk_settings", "paper_account", "notification_settings"]:
        op.create_index(f'uq_{t}_user', t, ['user_id'], unique=True)
    op.drop_index('uq_deploy_strategy_pair', table_name='strategy_deployments')
    op.create_index('uq_deploy_user_strategy_pair', 'strategy_deployments', ['user_id', 'strategy', 'instrument'], unique=True)
    op.drop_constraint('push_subscriptions_endpoint_key', 'push_subscriptions', type_='unique')
    op.create_index('uq_push_user_endpoint', 'push_subscriptions', ['user_id', 'endpoint'], unique=True)
    op.drop_constraint('notification_log_key_key', 'notification_log', type_='unique')
    op.create_index('uq_notification_user_key', 'notification_log', ['user_id', 'key'], unique=True)
    op.drop_constraint('ai_usage_pkey', 'ai_usage', type_='primary')
    op.create_primary_key('ai_usage_pkey', 'ai_usage', ['user_id', 'day'])

    op.create_table('auth_tokens',
        sa.Column('id', sa.BigInteger(), nullable=False),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('purpose', sa.String(20), nullable=False),
        sa.Column('token_hash', sa.String(64), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'), sa.UniqueConstraint('token_hash'))
    op.create_index('ix_auth_tokens_user_id', 'auth_tokens', ['user_id'])
    op.create_index('ix_auth_tokens_created_at', 'auth_tokens', ['created_at'])

    op.create_table('platform_settings',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('signups_open', sa.Boolean(), nullable=False),
        sa.Column('ai_user_daily_limit', sa.Integer(), nullable=False),
        sa.Column('max_users', sa.Integer(), nullable=False),
        sa.Column('updated_by', sa.String(255), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'))

    op.create_table('broker_accounts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('kind', sa.String(20), nullable=False),
        sa.Column('environment', sa.String(10), nullable=False),
        sa.Column('label', sa.String(80), nullable=False),
        sa.Column('account_id', sa.String(60), nullable=False),
        sa.Column('token_encrypted', sa.Text(), nullable=False),
        sa.Column('token_hint', sa.String(12), nullable=False),
        sa.Column('currency', sa.String(3), nullable=True),
        sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('check_error', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'))
    op.create_index('ix_broker_accounts_user_id', 'broker_accounts', ['user_id'])
    op.create_index('uq_broker_user_account', 'broker_accounts', ['user_id', 'kind', 'environment', 'account_id'], unique=True)


def downgrade() -> None:
    raise NotImplementedError("Going back would mix every user's data together; restore a backup instead.")
