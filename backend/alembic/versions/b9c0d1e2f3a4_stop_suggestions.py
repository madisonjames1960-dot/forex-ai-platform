"""Phase D: stop-loss suggestions from the AI, applied only after the user approves and the stop rules agree.

Revision ID: b9c0d1e2f3a4
Revises: a8b9c0d1e2f3
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b9c0d1e2f3a4"
down_revision: Union[str, None] = "a8b9c0d1e2f3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade():
    op.create_table(
        "stop_suggestions",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("position_id", sa.BigInteger(), nullable=False),
        sa.Column("old_stop", sa.Numeric(18, 8), nullable=False),
        sa.Column("new_stop", sa.Numeric(18, 8), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("source", sa.String(20), nullable=False, server_default="assistant"),
        sa.Column("status", sa.String(12), nullable=False, server_default="pending"),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_stop_suggestions_user_id", "stop_suggestions", ["user_id"])
    op.create_index("ix_stop_suggestions_position_id", "stop_suggestions", ["position_id"])
    op.create_index("ix_stop_suggestions_status", "stop_suggestions", ["status"])


def downgrade():
    op.drop_table("stop_suggestions")
