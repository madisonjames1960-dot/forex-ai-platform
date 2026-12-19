"""intelligence layer: calendar numbers and daily briefings

Revision ID: e7a9b1c3d5f7
Revises: d4e6f8a1b2c3
Create Date: 2026-12-18 23:30:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e7a9b1c3d5f7'
down_revision: Union[str, Sequence[str], None] = 'd4e6f8a1b2c3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # New, empty columns and a new table: existing data is untouched.
    for col in ('forecast', 'previous', 'actual'):
        op.add_column('economic_events', sa.Column(col, sa.String(length=30), nullable=True))
    op.create_table(
        'briefings',
        sa.Column('id', sa.BigInteger(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('day', sa.String(length=10), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('facts', sa.JSON(), nullable=False),
        sa.Column('content', sa.JSON(), nullable=False),
        sa.Column('written_by', sa.String(length=20), nullable=False),
    )
    op.create_index('ix_briefings_user_id', 'briefings', ['user_id'])
    op.create_index('ix_briefings_day', 'briefings', ['day'])


def downgrade() -> None:
    op.drop_index('ix_briefings_day', table_name='briefings')
    op.drop_index('ix_briefings_user_id', table_name='briefings')
    op.drop_table('briefings')
    for col in ('actual', 'previous', 'forecast'):
        op.drop_column('economic_events', col)
