"""session_revocation (back-channel logout, ID-1)

A deployment-wide table, like system_state: no tenant_id and no row-level security. The previous release does not read
it, so it keeps running against this schema. It also does not refuse a session the provider has ended; that session
keeps working until its access token expires.

Revision ID: 0013
Revises: 0012
"""
import sqlalchemy as sa
from alembic import op

revision = '0013'
down_revision = '0012'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'session_revocation',
        sa.Column('kind', sa.String(length=8), nullable=False),
        sa.Column('value', sa.String(length=256), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('kind', 'value'),
    )


def downgrade() -> None:
    op.drop_table('session_revocation')
