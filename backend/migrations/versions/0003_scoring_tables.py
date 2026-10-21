"""score instances, experiments, assignments, intervention log

Revision ID: 0003
Revises: 0002
"""
import sqlalchemy as sa
from alembic import op

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None

TABLES = ("score_instance", "experiment_def", "experiment_assignment", "intervention_log")


def _ts() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table('score_instance',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('referral_id', sa.String(length=64), nullable=False),
        sa.Column('referral_version', sa.Integer(), nullable=False),
        sa.Column('source_version', sa.Integer(), nullable=False),
        sa.Column('appointment_id', sa.String(length=64), nullable=False),
        sa.Column('planned_start', _ts(), nullable=False),
        sa.Column('cutoff', _ts(), nullable=False),
        sa.Column('feature_version', sa.String(length=48), nullable=False),
        sa.Column('model_version', sa.String(length=64), nullable=False),
        sa.Column('model_digest', sa.String(length=64), nullable=False),
        sa.Column('intended_use', sa.String(length=300), nullable=False),
        sa.Column('features', sa.JSON(), nullable=False),
        sa.Column('probability', sa.Float(), nullable=False),
        sa.Column('above_operating_point', sa.Boolean(), nullable=False),
        sa.Column('computed_at', _ts(), nullable=False),
        sa.Column('expires_at', _ts(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('invalidated_at', _ts(), nullable=True),
        sa.Column('invalidated_reason', sa.String(length=64), nullable=True),
        sa.Column('requested_by', sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(['referral_id'], ['referral.id'], ),
        sa.ForeignKeyConstraint(['appointment_id'], ['appointment.id'], ),
        sa.PrimaryKeyConstraint('id'))
    op.create_index(op.f('ix_score_instance_tenant_id'), 'score_instance', ['tenant_id'], unique=False)
    op.create_index(op.f('ix_score_instance_referral_id'), 'score_instance', ['referral_id'], unique=False)
    op.create_index(op.f('ix_score_instance_appointment_id'), 'score_instance', ['appointment_id'], unique=False)
    op.create_table('experiment_def',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('title', sa.String(length=160), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('arms', sa.JSON(), nullable=False),
        sa.Column('holdout_fraction', sa.Float(), nullable=False),
        sa.Column('salt', sa.String(length=64), nullable=False),
        sa.Column('primary_metric', sa.String(length=160), nullable=False),
        sa.Column('baseline_rate', sa.Float(), nullable=False),
        sa.Column('min_detectable_effect', sa.Float(), nullable=False),
        sa.Column('alpha', sa.Float(), nullable=False),
        sa.Column('power', sa.Float(), nullable=False),
        sa.Column('required_per_arm', sa.Integer(), nullable=False),
        sa.Column('approval_ref', sa.String(length=128), nullable=True),
        sa.Column('created_by', sa.String(length=64), nullable=False),
        sa.Column('created_at', _ts(), nullable=False),
        sa.Column('started_at', _ts(), nullable=True),
        sa.Column('stopped_at', _ts(), nullable=True),
        sa.PrimaryKeyConstraint('id'))
    op.create_index(op.f('ix_experiment_def_tenant_id'), 'experiment_def', ['tenant_id'], unique=False)
    op.create_table('experiment_assignment',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('experiment_id', sa.String(length=64), nullable=False),
        sa.Column('unit_id', sa.String(length=64), nullable=False),
        sa.Column('arm', sa.String(length=32), nullable=False),
        sa.Column('bucket', sa.Integer(), nullable=False),
        sa.Column('assigned_at', _ts(), nullable=False),
        sa.ForeignKeyConstraint(['experiment_id'], ['experiment_def.id'], ),
        sa.PrimaryKeyConstraint('id'))
    op.create_index(op.f('ix_experiment_assignment_tenant_id'), 'experiment_assignment', ['tenant_id'], unique=False)
    op.create_index(op.f('ix_experiment_assignment_experiment_id'), 'experiment_assignment', ['experiment_id'], unique=False)
    op.create_index('uq_assignment_unit', 'experiment_assignment', ['experiment_id', 'unit_id'], unique=True)
    op.create_table('intervention_log',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', sa.String(length=64), nullable=False),
        sa.Column('experiment_id', sa.String(length=64), nullable=False),
        sa.Column('unit_id', sa.String(length=64), nullable=False),
        sa.Column('arm', sa.String(length=32), nullable=False),
        sa.Column('intervention', sa.String(length=48), nullable=False),
        sa.Column('delivered_by', sa.String(length=64), nullable=False),
        sa.Column('delivered_at', _ts(), nullable=False),
        sa.Column('score_informed', sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(['experiment_id'], ['experiment_def.id'], ),
        sa.PrimaryKeyConstraint('id'))
    op.create_index(op.f('ix_intervention_log_tenant_id'), 'intervention_log', ['tenant_id'], unique=False)
    op.create_index(op.f('ix_intervention_log_experiment_id'), 'intervention_log', ['experiment_id'], unique=False)
    op.create_index(op.f('ix_intervention_log_unit_id'), 'intervention_log', ['unit_id'], unique=False)
    if op.get_bind().dialect.name == "postgresql":
        for table in TABLES:
            op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
            op.execute(
                f'CREATE POLICY tenant_isolation ON "{table}" '
                f"USING (tenant_id = current_setting('app.tenant_id', true)) "
                f"WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
            )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table)
