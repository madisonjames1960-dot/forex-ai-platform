"""custom strategies (methods learned from a video)

Revision ID: b8e2f4a6c1d3
Revises: a7c1d2e3f4b5
Create Date: 2026-12-18 08:40:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b8e2f4a6c1d3'
down_revision: Union[str, Sequence[str], None] = 'a7c1d2e3f4b5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'custom_strategies',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=80), nullable=False),
        sa.Column('source_url', sa.String(length=300), nullable=False),
        sa.Column('video_title', sa.String(length=300), nullable=True),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('rules', sa.JSON(), nullable=False),
        sa.Column('notes', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(length=12), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('created_by', sa.String(length=255), nullable=False),
        sa.Column('approved_by', sa.String(length=255), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_custom_strategies_status'), 'custom_strategies', ['status'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_custom_strategies_status'), table_name='custom_strategies')
    op.drop_table('custom_strategies')
