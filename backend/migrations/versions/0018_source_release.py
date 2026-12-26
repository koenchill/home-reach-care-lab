"""a cancelled or replaced visit keeps its time until the source scheduler has let it go

`appointment.awaiting_source_release` is set when a visit ends before it happened and the source may still hold the booking. It is cleared
when the source says it cancelled the booking or never had it.

Revision ID: 0018
Revises: 0017
"""
import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

# Nothing told the source about these before, so it still holds every one it had confirmed. The reconcile job asks it about each of them.
BACKFILL = """
UPDATE appointment SET awaiting_source_release = true
WHERE state IN ('cancelled_patient', 'cancelled_operational', 'cancelled_provider', 'rescheduled')
  AND external_id IS NOT NULL AND "end" > CURRENT_TIMESTAMP
"""


def upgrade() -> None:
    postgres = op.get_bind().dialect.name == "postgresql"
    op.add_column("appointment", sa.Column("awaiting_source_release", sa.Boolean(), nullable=False, server_default=sa.false()))
    if postgres:  # forced row-level security would hide every row from the owner; see migration 0017
        op.execute('ALTER TABLE "appointment" NO FORCE ROW LEVEL SECURITY')
    op.execute(BACKFILL)
    if postgres:
        op.execute('ALTER TABLE "appointment" FORCE ROW LEVEL SECURITY')


def downgrade() -> None:
    op.drop_column("appointment", "awaiting_source_release")
