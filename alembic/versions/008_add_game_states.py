"""Add game_states: one saved state per room for games built on the framework core.

The game's rules own the shape of ``state``; the framework only stores it,
along with who is playing, running timers and the final result. CAH still uses
its own tables until it is moved onto the core.

Revision ID: 008
Revises: 007
Create Date: 2026-11-28 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = '008'
down_revision = '007'
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
STATUS = sa.Enum('active', 'over', name='game_state_status')


def upgrade() -> None:
    """Create the game_states table."""
    op.create_table(
        'game_states',
        sa.Column('room_id', UUID, sa.ForeignKey('rooms.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('game_id', sa.String(64), nullable=False),
        sa.Column('status', STATUS, nullable=False, server_default='active'),
        sa.Column('version', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('players', sa.JSON(), nullable=False),
        sa.Column('state', sa.JSON(), nullable=False),
        sa.Column('timers', sa.JSON(), nullable=False),
        sa.Column('result', sa.JSON(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    """Drop the game_states table."""
    op.drop_table('game_states')
    STATUS.drop(op.get_bind(), checkfirst=True)
