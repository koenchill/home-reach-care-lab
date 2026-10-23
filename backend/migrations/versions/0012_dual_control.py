"""dual control for suspending a person and for signing an access review (ID-4)

Nullable columns on `access_subject` (who suspended in which access role, who confirmed and when) and on `access_attestation` (the
first signer's roles, the second signer, the report the second signer read, a withdrawal), plus `countersign_required`, false for
every existing row. Nothing existing is changed or removed, so the previous release keeps working against this schema (expand step),
with two consequences to know before rolling back (docs/governance/releases.md):
- the previous release never asks for a confirmation, so a suspension made while it runs is not confirmed by anyone, and the
  next release reads it as unconfirmed until someone confirms;
- the previous release treats EVERY row of `access_attestation` as a finished sign-off, including one that is still waiting for its
  countersignature, so the access review would read as signed off before the second person has signed.

Revision ID: 0012
Revises: 0011
"""
import sqlalchemy as sa
from alembic import op

revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('access_subject') as batch:
        batch.add_column(sa.Column('suspended_by_roles', sa.JSON(), nullable=True))
        batch.add_column(sa.Column('suspend_confirmed_by', sa.String(length=64), nullable=True))
        batch.add_column(sa.Column('suspend_confirmed_at', sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table('access_attestation') as batch:
        batch.add_column(sa.Column('countersign_required', sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column('attested_by_roles', sa.JSON(), nullable=True))
        batch.add_column(sa.Column('countersigned_by', sa.String(length=64), nullable=True))
        batch.add_column(sa.Column('countersigned_at', sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column('countersigned_digest', sa.String(length=64), nullable=True))
        batch.add_column(sa.Column('countersign_note', sa.String(length=300), nullable=True))
        batch.add_column(sa.Column('countersign_audit_seq', sa.Integer(), nullable=True))
        batch.add_column(sa.Column('withdrawn_by', sa.String(length=64), nullable=True))
        batch.add_column(sa.Column('withdrawn_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('access_attestation') as batch:
        for col in ('withdrawn_at', 'withdrawn_by', 'countersign_audit_seq', 'countersign_note', 'countersigned_digest',
                    'countersigned_at', 'countersigned_by', 'attested_by_roles', 'countersign_required'):
            batch.drop_column(col)
    with op.batch_alter_table('access_subject') as batch:
        for col in ('suspend_confirmed_at', 'suspend_confirmed_by', 'suspended_by_roles'):
            batch.drop_column(col)
