"""shared rate limiter: request counts per user, bucket and minute (OPS-4)

One new tenant table with row-level security on PostgreSQL. Nothing existing is changed, so the previous release keeps working
against this schema (expand step); it simply keeps using its in-memory limiter.

Revision ID: 0008
Revises: 0007
"""
import sqlalchemy as sa
from alembic import op

revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('rate_window',
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('subject', sa.String(length=64), nullable=False),
        sa.Column('bucket', sa.String(length=32), nullable=False),
        sa.Column('slot', sa.Integer(), nullable=False),
        sa.Column('hits', sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint('tenant_id', 'subject', 'bucket', 'slot'))
    if op.get_bind().dialect.name == "postgresql":
        op.execute('ALTER TABLE "rate_window" ENABLE ROW LEVEL SECURITY')
        op.execute('ALTER TABLE "rate_window" FORCE ROW LEVEL SECURITY')
        op.execute(
            'CREATE POLICY tenant_isolation ON "rate_window" '
            "USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        )


def downgrade() -> None:
    op.drop_table('rate_window')
