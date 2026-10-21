"""audit_event.key_id: which key-ring key sealed each record (ID-2)

Existing rows keep NULL, which means "the single unnamed key" and keeps verifying exactly as before.

Revision ID: 0006
Revises: 0005
"""
import sqlalchemy as sa
from alembic import op

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('audit_event', sa.Column('key_id', sa.String(length=32), nullable=True))


def downgrade() -> None:
    op.drop_column('audit_event', 'key_id')