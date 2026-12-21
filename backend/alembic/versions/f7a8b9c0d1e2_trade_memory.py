"""Phase D: trade memory on positions (market type, session, news, spread, expected vs actual entry).

Revision ID: f7a8b9c0d1e2
Revises: e6f7a8b9c0d1
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f7a8b9c0d1e2"
down_revision: Union[str, None] = "e6f7a8b9c0d1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    op.add_column("positions", sa.Column("memory", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("positions", "memory")
