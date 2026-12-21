"""Owner may switch on any strategy (not proven) for paper/demo/signals.

Revision ID: c0d1e2f3a4b5
Revises: b9c0d1e2f3a4
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c0d1e2f3a4b5"
down_revision: Union[str, None] = "b9c0d1e2f3a4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("strategy_deployments", sa.Column("owner_choice", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.alter_column("strategy_deployments", "backtest_run_id", existing_type=sa.BigInteger(), nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM strategy_deployments WHERE backtest_run_id IS NULL")
    op.alter_column("strategy_deployments", "backtest_run_id", existing_type=sa.BigInteger(), nullable=False)
    op.drop_column("strategy_deployments", "owner_choice")
