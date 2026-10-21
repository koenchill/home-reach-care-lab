"""legal_hold (blocks the retention purge job)

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('legal_hold',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('scope_kind', sa.String(length=16), nullable=False),
        sa.Column('scope_ref', sa.String(length=64), nullable=False),
        sa.Column('matter_ref', sa.String(length=64), nullable=False),
        sa.Column('placed_by', sa.String(length=64), nullable=False),
        sa.Column('placed_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('released_by', sa.String(length=64), nullable=True),
        sa.Column('released_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('release_ref', sa.String(length=64), nullable=True),
        sa.PrimaryKeyConstraint('id'))
    op.create_index(op.f('ix_legal_hold_tenant_id'), 'legal_hold', ['tenant_id'], unique=False)
    op.create_index('ix_legal_hold_scope', 'legal_hold', ['tenant_id', 'scope_kind', 'scope_ref'], unique=False)
    if op.get_bind().dialect.name == "postgresql":
        op.execute('ALTER TABLE "legal_hold" ENABLE ROW LEVEL SECURITY')
        op.execute('ALTER TABLE "legal_hold" FORCE ROW LEVEL SECURITY')
        op.execute(
            'CREATE POLICY tenant_isolation ON "legal_hold" '
            "USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        )


def downgrade() -> None:
    op.drop_table('legal_hold')
