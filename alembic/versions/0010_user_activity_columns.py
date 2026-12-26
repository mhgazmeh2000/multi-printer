"""Add last_seen_at and last_digest_at columns to users.

Revision ID: 0010
Revises: 0009
"""

from alembic import op
import sqlalchemy as sa

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_context().dialect.name != "postgresql":
        return
    op.add_column("users", sa.Column("last_seen_at", sa.Text(), nullable=True))
    op.add_column("users", sa.Column("last_digest_at", sa.Text(), nullable=True))


def downgrade():
    if op.get_context().dialect.name != "postgresql":
        return
    op.drop_column("users", "last_digest_at")
    op.drop_column("users", "last_seen_at")
