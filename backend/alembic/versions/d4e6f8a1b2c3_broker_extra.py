"""broker account details for cTrader and MetaTrader (MetaApi)

Revision ID: d4e6f8a1b2c3
Revises: c9d1e2f3a4b5
Create Date: 2026-12-18 11:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd4e6f8a1b2c3'
down_revision: Union[str, Sequence[str], None] = 'c9d1e2f3a4b5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # New, empty column: existing OANDA accounts are untouched.
    op.add_column('broker_accounts', sa.Column('extra', sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column('broker_accounts', 'extra')
