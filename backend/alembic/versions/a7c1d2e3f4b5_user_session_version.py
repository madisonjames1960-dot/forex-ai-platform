"""user session version (sign out on all devices)

Revision ID: a7c1d2e3f4b5
Revises: 39ed285db7b3
Create Date: 2026-12-18 08:05:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a7c1d2e3f4b5'
down_revision: Union[str, Sequence[str], None] = '39ed285db7b3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Existing sign-ins carry no version and count as version 0, so nobody is signed out by this change.
    op.add_column('users', sa.Column('session_version', sa.Integer(), server_default='0', nullable=False))


def downgrade() -> None:
    op.drop_column('users', 'session_version')
