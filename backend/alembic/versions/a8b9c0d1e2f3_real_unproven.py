"""Phase E: the user's opt-in to real money before a strategy's edge is statistically proven.

Revision ID: a8b9c0d1e2f3
Revises: f7a8b9c0d1e2
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a8b9c0d1e2f3"
down_revision: Union[str, None] = "f7a8b9c0d1e2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    op.add_column("system_state", sa.Column("real_unproven_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column("system_state", "real_unproven_at")
