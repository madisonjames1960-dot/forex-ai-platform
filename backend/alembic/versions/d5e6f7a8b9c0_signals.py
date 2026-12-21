"""Signals only: the user's own account balance for sizing, and what they did with each signal.

Revision ID: d5e6f7a8b9c0
Revises: c3d4e5f6a7b8
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d5e6f7a8b9c0"
down_revision: Union[str, None] = "c3d4e5f6a7b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    op.add_column("risk_settings", sa.Column("signal_balance", sa.Numeric(14, 2), nullable=True))
    op.add_column("positions", sa.Column("signal_action", sa.String(10), nullable=True))


def downgrade():
    op.drop_column("positions", "signal_action")
    op.drop_column("risk_settings", "signal_balance")
