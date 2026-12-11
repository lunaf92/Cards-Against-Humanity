"""Add decks.category and decks.sort_order for grouping built-in packs.

The seeder fills both from the pack files. Category groups packs in the deck
picker ("core", "themed", "holiday", ...); built-in "core" packs are the room
default. User decks leave both null.

Revision ID: 011
Revises: 010
Create Date: 2026-12-09 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = '011'
down_revision = '010'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('decks', sa.Column('category', sa.String(length=16), nullable=True))
    op.add_column('decks', sa.Column('sort_order', sa.Integer(), nullable=True))


def downgrade():
    op.drop_column('decks', 'sort_order')
    op.drop_column('decks', 'category')
