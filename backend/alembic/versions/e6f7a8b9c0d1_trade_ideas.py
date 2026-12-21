""""Ask me first": trades found for the user to Approve or Reject, and the window in which the bot asks.

Revision ID: e6f7a8b9c0d1
Revises: d5e6f7a8b9c0
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e6f7a8b9c0d1"
down_revision: Union[str, None] = "d5e6f7a8b9c0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    op.add_column("system_state", sa.Column("ask_until", sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        "trade_ideas",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("deployment_id", sa.Integer(), nullable=False),
        sa.Column("strategy", sa.String(40), nullable=False),
        sa.Column("version", sa.String(20), nullable=False),
        sa.Column("instrument", sa.String(16), nullable=False),
        sa.Column("direction", sa.Integer(), nullable=False),
        sa.Column("units", sa.Integer(), nullable=False),
        sa.Column("entry_ref", sa.Numeric(18, 8), nullable=False),
        sa.Column("stop", sa.Numeric(18, 8), nullable=False),
        sa.Column("target", sa.Numeric(18, 8), nullable=True),
        sa.Column("risk_usd", sa.Numeric(14, 2), nullable=False),
        sa.Column("max_hours", sa.Integer(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("bar_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("broker", sa.String(20), nullable=False),
        sa.Column("broker_account_id", sa.Integer(), nullable=True),
        sa.Column("proposal", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="pending"),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("position_id", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_trade_ideas_user_id", "trade_ideas", ["user_id"])
    op.create_index("ix_trade_ideas_status", "trade_ideas", ["status"])
    op.create_index("ux_trade_ideas_once", "trade_ideas", ["user_id", "deployment_id", "bar_time"], unique=True)


def downgrade():
    op.drop_table("trade_ideas")
    op.drop_column("system_state", "ask_until")
