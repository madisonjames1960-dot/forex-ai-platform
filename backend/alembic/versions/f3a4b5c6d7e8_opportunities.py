"""Opportunity watchlist: each strategy's conditions on each watched instrument.
Also: manual approval is enforced 24/7. system_state.auto_approve (default false) is the only way trades skip the
owner's Approve, and only the owner's confirmed switch sets it. Open "Ask me first" windows no longer end by
themselves, so trading that is on stays on (with approval) instead of stopping or turning automatic at 17:00 New York.

Revision ID: f3a4b5c6d7e8
Revises: e2f3a4b5c6d7
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f3a4b5c6d7e8"
down_revision: Union[str, None] = "e2f3a4b5c6d7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    op.create_table(
        "opportunities",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("strategy", sa.String(40), nullable=False),
        sa.Column("instrument", sa.String(16), nullable=False),
        sa.Column("timeframe", sa.String(4), nullable=False),
        sa.Column("direction", sa.String(4), nullable=True),
        sa.Column("ready", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("met", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("conditions", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("invalidation", sa.Text(), nullable=False, server_default=""),
        sa.Column("market", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("check", sa.JSON(), nullable=True),
        sa.Column("stage", sa.String(12), nullable=False, server_default="none"),
        sa.Column("stage_note", sa.Text(), nullable=False, server_default=""),
        sa.Column("price", sa.Numeric(18, 8), nullable=True),
        sa.Column("data_ok", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("data_note", sa.Text(), nullable=False, server_default=""),
        sa.Column("bar_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_opportunities_user_id", "opportunities", ["user_id"])
    op.create_index("uq_opportunity_user_strategy_pair", "opportunities", ["user_id", "strategy", "instrument"], unique=True)
    op.add_column("system_state", sa.Column("auto_approve", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column("system_state", sa.Column("auto_approve_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE system_state SET ask_until = '9999-12-31 00:00:00+00' "
               "WHERE ask_until IS NOT NULL AND ask_until > now()")


def downgrade():
    op.drop_column("system_state", "auto_approve_at")
    op.drop_column("system_state", "auto_approve")
    op.drop_table("opportunities")
