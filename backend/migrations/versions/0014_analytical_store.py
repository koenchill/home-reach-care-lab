"""evidence store, change feed, analytical store, notices (INT-4, gap #39)

Append-only tables. The previous release does not read them, so it keeps running against this schema. It also does
not copy changes into the analytical store, write versioned evidence, or record notice delivery.

Revision ID: 0014
Revises: 0013
"""
import sqlalchemy as sa
from alembic import op

revision = '0014'
down_revision = '0013'
branch_labels = None
depends_on = None

_TENANT = (
    "evidence_record",
    "change_feed",
    "analytical_fact",
    "notice",
)


def upgrade() -> None:
    op.create_table(
        'evidence_record',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('subject_type', sa.String(length=32), nullable=False),
        sa.Column('subject_id', sa.String(length=64), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('body', sa.JSON(), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('prev_hash', sa.String(length=64), nullable=False),
        sa.Column('recorded_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('actor', sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_evidence_record_tenant_id'), 'evidence_record', ['tenant_id'], unique=False)
    op.create_index('uq_evidence_version', 'evidence_record', ['tenant_id', 'subject_type', 'subject_id', 'version'], unique=True)
    op.create_table(
        'change_feed',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('origin', sa.String(length=16), nullable=False),
        sa.Column('entity', sa.String(length=32), nullable=False),
        sa.Column('entity_id', sa.String(length=64), nullable=False),
        sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_change_feed_tenant_id'), 'change_feed', ['tenant_id'], unique=False)
    op.create_index('uq_change_feed_seq', 'change_feed', ['tenant_id', 'seq'], unique=True)
    op.create_table(
        'analytical_fact',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('origin', sa.String(length=16), nullable=False),
        sa.Column('entity', sa.String(length=32), nullable=False),
        sa.Column('entity_id', sa.String(length=64), nullable=False),
        sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('published_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_analytical_fact_tenant_id'), 'analytical_fact', ['tenant_id'], unique=False)
    op.create_index('uq_analytical_seq', 'analytical_fact', ['tenant_id', 'seq'], unique=True)
    op.create_table(
        'notice',
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('appointment_id', sa.String(length=64), nullable=False),
        sa.Column('change_seq', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=24), nullable=False),
        sa.Column('source_confirmed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('patient_notified_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('delivery_status', sa.String(length=16), nullable=False),
        sa.Column('acknowledged_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('acknowledged_via', sa.String(length=32), nullable=True),
        sa.Column('manual_task', sa.String(length=64), nullable=True),
        sa.Column('superseded_by', sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint('tenant_id', 'appointment_id', 'change_seq'),
    )
    if op.get_bind().dialect.name == "postgresql":
        for table in _TENANT:
            op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
            op.execute(
                f'CREATE POLICY tenant_isolation ON "{table}" '
                f"USING (tenant_id = current_setting('app.tenant_id', true)) "
                f"WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
            )


def downgrade() -> None:
    op.drop_table('notice')
    op.drop_index('uq_analytical_seq', table_name='analytical_fact')
    op.drop_index(op.f('ix_analytical_fact_tenant_id'), table_name='analytical_fact')
    op.drop_table('analytical_fact')
    op.drop_index('uq_change_feed_seq', table_name='change_feed')
    op.drop_index(op.f('ix_change_feed_tenant_id'), table_name='change_feed')
    op.drop_table('change_feed')
    op.drop_index('uq_evidence_version', table_name='evidence_record')
    op.drop_index(op.f('ix_evidence_record_tenant_id'), table_name='evidence_record')
    op.drop_table('evidence_record')
