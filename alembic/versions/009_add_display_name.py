"""Add users.display_name: the name other players see, separate from the login.

Existing accounts get one from their username. A username that is an email
(and the account has no email yet) is also copied into ``email``, and the
display name becomes the part before the @, so emails stop showing in rooms.

Revision ID: 009
Revises: 008
Create Date: 2026-11-29 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = '009'
down_revision = '008'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('users', sa.Column('display_name', sa.String(24), nullable=True))
    # Email-looking usernames become the account's email, unless someone else already has it.
    op.execute(
        """
        UPDATE users AS u SET email = u.username
        WHERE u.email IS NULL AND u.username LIKE '%_@_%'
          AND NOT EXISTS (SELECT 1 FROM users o WHERE o.email = u.username)
        """
    )
    op.execute(
        """
        UPDATE users SET display_name = LEFT(
            CASE WHEN username LIKE '%_@_%' THEN split_part(username, '@', 1) ELSE username END,
            24)
        """
    )
    op.alter_column('users', 'display_name', nullable=False)


def downgrade():
    op.drop_column('users', 'display_name')
