"""two administrators to restore a suspended subject (ID-4)

Two nullable columns on `access_subject` (who asked to restore, and when). Nothing existing is changed or removed, so the previous
release keeps working against this schema (expand step); it simply restores in one step and ignores the columns.

Revision ID: 0010
Revises: 0009
"""
import sqlalchemy as sa
from alembic import op

revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('access_subject') as batch:
        batch.add_column(sa.Column('restore_requested_by', sa.String(length=64), nullable=True))
        batch.add_column(sa.Column('restore_requested_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('access_subject') as batch:
        batch.drop_column('restore_requested_at')
        batch.drop_column('restore_requested_by')
