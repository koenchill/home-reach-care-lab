"""durable lone-worker (missed check-out) alerts (OPS-5 gap, doc section 7)

One new tenant table with row-level security on PostgreSQL. Nothing existing is changed, so the previous release keeps working against
this schema (expand step); it simply does not read or write alerts.

Revision ID: 0009
Revises: 0008
"""
import sqlalchemy as sa
from alembic import op

revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('safety_alert',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('appointment_id', sa.String(length=64), nullable=False),
        sa.Column('clinician_id', sa.String(length=64), nullable=False),
        sa.Column('planned_end', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_known_location_ref', sa.String(length=128), nullable=False),
        sa.Column('raised_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('primary_role', sa.String(length=48), nullable=False),
        sa.Column('backup_role', sa.String(length=48), nullable=False),
        sa.Column('welfare_check_route', sa.String(length=64), nullable=False),
        sa.Column('acknowledged_by', sa.String(length=64), nullable=True),
        sa.Column('acknowledged_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('disposition', sa.String(length=32), nullable=True),
        sa.Column('disposition_note', sa.String(length=300), nullable=True),
        sa.Column('disposition_by', sa.String(length=64), nullable=True),
        sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('raised_audit_seq', sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint('id'))
    op.create_index(op.f('ix_safety_alert_tenant_id'), 'safety_alert', ['tenant_id'], unique=False)
    op.create_index('uq_safety_alert_appointment', 'safety_alert', ['tenant_id', 'appointment_id'], unique=True)
    if op.get_bind().dialect.name == "postgresql":
        op.execute('ALTER TABLE "safety_alert" ENABLE ROW LEVEL SECURITY')
        op.execute('ALTER TABLE "safety_alert" FORCE ROW LEVEL SECURITY')
        op.execute(
            'CREATE POLICY tenant_isolation ON "safety_alert" '
            "USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        )


def downgrade() -> None:
    op.drop_table('safety_alert')
