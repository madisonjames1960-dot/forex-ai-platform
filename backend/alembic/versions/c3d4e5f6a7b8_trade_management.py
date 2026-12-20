"""Pro upgrade G: trade management, losing-streak pause, weekend guard, demo record before real money.

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c3d4e5f6a7b8"
down_revision: Union[str, None] = "b2c3d4e5f6a7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

RS = [("be_at_r", sa.Numeric(6, 2), "0"), ("trail_atr", sa.Numeric(6, 2), "0"), ("partial_at_r", sa.Numeric(6, 2), "0"),
      ("partial_pct", sa.Numeric(6, 2), "50"), ("max_losing_streak", sa.Integer(), "4"),
      ("streak_pause_hours", sa.Integer(), "24"), ("weekend_cutoff_hours", sa.Numeric(6, 2), "4"),
      ("close_before_weekend", sa.Boolean(), "false"), ("min_demo_trades", sa.Integer(), "20")]


def upgrade():
    for name, typ, default in RS:
        op.add_column("risk_settings", sa.Column(name, typ, nullable=False, server_default=default))
    op.add_column("positions", sa.Column("initial_units", sa.Integer(), nullable=True))
    op.add_column("positions", sa.Column("initial_stop", sa.Numeric(18, 8), nullable=True))
    op.add_column("positions", sa.Column("partial_pnl_usd", sa.Numeric(14, 2), nullable=False, server_default="0"))
    op.add_column("positions", sa.Column("partial_taken", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column("positions", sa.Column("manage_note", sa.Text(), nullable=True))


def downgrade():
    for c in ("manage_note", "partial_taken", "partial_pnl_usd", "initial_stop", "initial_units"):
        op.drop_column("positions", c)
    for name, _, _ in RS:
        op.drop_column("risk_settings", name)
