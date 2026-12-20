"""Pro upgrade A: per-user instrument list and broker instrument specs.

Revision ID: a1f2c3d4e5f6
Revises: e7a9b1c3d5f7
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a1f2c3d4e5f6"
down_revision: Union[str, None] = "e7a9b1c3d5f7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MAJORS = '["EUR_USD","GBP_USD","USD_JPY","AUD_USD","USD_CAD","USD_CHF","NZD_USD"]'


def upgrade() -> None:
    op.add_column("risk_settings", sa.Column("enabled_instruments", sa.JSON(), nullable=False, server_default=MAJORS))
    op.create_table(
        "broker_instruments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("broker_key", sa.String(40), nullable=False),
        sa.Column("instrument", sa.String(20), nullable=False),
        sa.Column("broker_symbol", sa.String(40), nullable=True),
        sa.Column("available", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("specs", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("refreshed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("uq_broker_instrument", "broker_instruments", ["broker_key", "instrument"], unique=True)


def downgrade() -> None:
    op.drop_index("uq_broker_instrument", table_name="broker_instruments")
    op.drop_table("broker_instruments")
    op.drop_column("risk_settings", "enabled_instruments")
