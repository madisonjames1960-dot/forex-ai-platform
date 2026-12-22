"""Limit orders (SLP): waiting -> placed at the broker -> filled or cancelled.

Revision ID: d1e2f3a4b5c6
Revises: c0d1e2f3a4b5
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d1e2f3a4b5c6"
down_revision: Union[str, None] = "c0d1e2f3a4b5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    op.create_table(
        "pending_orders",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("deployment_id", sa.BigInteger(), nullable=False),
        sa.Column("client_order_id", sa.String(64), nullable=False, unique=True),
        sa.Column("broker", sa.String(30), nullable=False),
        sa.Column("broker_order_id", sa.String(64), nullable=True),
        sa.Column("strategy", sa.String(40), nullable=False),
        sa.Column("version", sa.String(20), nullable=False),
        sa.Column("instrument", sa.String(16), nullable=False),
        sa.Column("direction", sa.Integer(), nullable=False),
        sa.Column("units", sa.Numeric(20, 4), nullable=False),
        sa.Column("entry", sa.Numeric(18, 8), nullable=False),
        sa.Column("stop", sa.Numeric(18, 8), nullable=False),
        sa.Column("target", sa.Numeric(18, 8), nullable=True),
        sa.Column("invalid_close", sa.Numeric(18, 8), nullable=True),
        sa.Column("risk_usd", sa.Numeric(14, 2), nullable=False, server_default="0"),
        sa.Column("bar_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("active_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="waiting"),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("end_reason", sa.Text(), nullable=True),
        sa.Column("proposal", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("position_id", sa.BigInteger(), nullable=True),
        sa.Column("placed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("checked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_pending_orders_user_id", "pending_orders", ["user_id"])
    op.create_index("ix_pending_orders_deployment_id", "pending_orders", ["deployment_id"])
    op.create_index("ix_pending_orders_status", "pending_orders", ["status"])


def downgrade():
    op.drop_table("pending_orders")
