"""Add users.is_bot: accounts the server plays itself as room bots.

Bot accounts are created on demand when a host adds a bot to a lobby. They
can't log in and never open a socket.

Revision ID: 010
Revises: 009
Create Date: 2026-12-08 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = '010'
down_revision = '009'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        'users', sa.Column('is_bot', sa.Boolean(), nullable=False, server_default=sa.false())
    )


def downgrade():
    op.drop_column('users', 'is_bot')
