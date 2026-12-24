"""Owner's Start/Stop switch for the server's own 5-minute trading run (replaces the outside timer).

Revision ID: a1b2c3d4e5f6
Revises: f3a4b5c6d7e8
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, None] = "f3a4b5c6d7e8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    op.add_column("platform_settings", sa.Column("auto_run_on", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column("platform_settings", sa.Column("auto_run_changed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("platform_settings", sa.Column("auto_run_changed_by", sa.String(255), nullable=True))
    op.add_column("platform_settings", sa.Column("auto_run_last_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("platform_settings", sa.Column("auto_run_last_result", sa.String(500), nullable=True))


def downgrade():
    for c in ("auto_run_last_result", "auto_run_last_at", "auto_run_changed_by", "auto_run_changed_at", "auto_run_on"):
        op.drop_column("platform_settings", c)
