"""Lease locks (replace Postgres session advisory locks, which can get stuck through Neon's pooler).

Revision ID: e2f3a4b5c6d7
Revises: d1e2f3a4b5c6
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2f3a4b5c6d7"
down_revision: Union[str, None] = "d1e2f3a4b5c6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    op.create_table("leases",
                    sa.Column("name", sa.String(120), primary_key=True),
                    sa.Column("owner", sa.String(64), nullable=False),
                    sa.Column("until", sa.DateTime(timezone=True), nullable=False))


def downgrade():
    op.drop_table("leases")
