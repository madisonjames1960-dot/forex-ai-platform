"""Pro upgrade B: total/correlated risk caps, slippage and ATR stop limits, strategy switches.

Revision ID: b2c3d4e5f6a7
Revises: a1f2c3d4e5f6
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b2c3d4e5f6a7"
down_revision: Union[str, None] = "a1f2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    op.add_column("risk_settings", sa.Column("max_total_risk_pct", sa.Numeric(6, 3), nullable=False, server_default="2.0"))
    op.add_column("risk_settings", sa.Column("max_correlated_risk_pct", sa.Numeric(6, 3), nullable=False, server_default="1.0"))
    op.add_column("risk_settings", sa.Column("max_slippage_stop_pct", sa.Numeric(6, 2), nullable=False, server_default="25.0"))
    op.add_column("risk_settings", sa.Column("min_stop_atr", sa.Numeric(6, 2), nullable=False, server_default="0.5"))
    op.add_column("risk_settings", sa.Column("disabled_strategies", sa.JSON(), nullable=False, server_default="[]"))


def downgrade():
    for c in ("disabled_strategies", "min_stop_atr", "max_slippage_stop_pct", "max_correlated_risk_pct", "max_total_risk_pct"):
        op.drop_column("risk_settings", c)
