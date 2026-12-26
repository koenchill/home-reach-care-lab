"""a clinician on site is tracked apart from the visit's state, and events sent from a device are kept

`appointment.clinician_on_site` is set by a check-in and cleared by a check-out, so a visit that moves to another state in between
still raises the missed check-out alert. `offline_event` keeps every accepted event from a device: the notes, which were
discarded before, and the event ids, which make sending the same event twice harmless.

Revision ID: 0017
Revises: 0016
"""
import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

# Visits that are open now and have a check-in with no later check-out. Finished visits are left alone, so old ones raise no alert.
BACKFILL = """
UPDATE appointment SET clinician_on_site = true
WHERE state = 'checked_in' OR (state IN ('source_confirmed', 'unresolved') AND EXISTS (
    SELECT 1 FROM state_event i
    WHERE i.tenant_id = appointment.tenant_id AND i.machine = 'appointment' AND i.entity_id = appointment.id AND i.command = 'check_in'
      AND NOT EXISTS (
        SELECT 1 FROM state_event o
        WHERE o.tenant_id = i.tenant_id AND o.machine = 'appointment' AND o.entity_id = i.entity_id AND o.seq > i.seq
          AND o.command IN ('check_out', 'mark_service_incomplete'))))
"""


def upgrade() -> None:
    postgres = op.get_bind().dialect.name == "postgresql"
    op.add_column("appointment", sa.Column("clinician_on_site", sa.Boolean(), nullable=False, server_default=sa.false()))
    # Row-level security is forced on the owner too, which would hide every row from the backfill. It is lifted for the owner only and
    # put back in the same transaction; other roles stay restricted throughout.
    tables = ("appointment", "state_event") if postgres else ()
    for table in tables:
        op.execute(f'ALTER TABLE "{table}" NO FORCE ROW LEVEL SECURITY')
    op.execute(BACKFILL)
    for table in tables:
        op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')

    op.create_table(
        "offline_event",
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("subject", sa.String(length=64), nullable=False),
        sa.Column("client_event_id", sa.String(length=64), nullable=False),
        sa.Column("device_id", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("appointment_id", sa.String(length=64), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("note", sa.String(length=300), nullable=True),
        sa.PrimaryKeyConstraint("tenant_id", "subject", "client_event_id"),
    )
    op.create_index("ix_offline_event_appointment", "offline_event", ["tenant_id", "appointment_id", "occurred_at"])
    if postgres:
        op.execute('ALTER TABLE "offline_event" ENABLE ROW LEVEL SECURITY')
        op.execute('ALTER TABLE "offline_event" FORCE ROW LEVEL SECURITY')
        op.execute(
            'CREATE POLICY tenant_isolation ON "offline_event" '
            "USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        )


def downgrade() -> None:
    op.drop_index("ix_offline_event_appointment", table_name="offline_event")
    op.drop_table("offline_event")
    op.drop_column("appointment", "clinician_on_site")
