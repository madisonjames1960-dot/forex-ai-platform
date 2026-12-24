"""Automatic trading Start/Stop switch per user (each person starts and stops only their own account).

Revision ID: 9c4d2e7f1a38
Revises: a1b2c3d4e5f6
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "9c4d2e7f1a38"
down_revision: Union[str, None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    op.add_column("system_state", sa.Column("auto_run_on", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column("system_state", sa.Column("auto_run_changed_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE platform_settings SET auto_run_on = false")  # the earlier single switch is retired


def downgrade():
    op.drop_column("system_state", "auto_run_changed_at")
    op.drop_column("system_state", "auto_run_on")
