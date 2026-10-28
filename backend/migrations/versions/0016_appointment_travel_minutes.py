"""travel minutes recorded on the appointment at booking

The previous release does not read the column. A visit booked by that release leaves it null, and a score for that
visit cannot use a stored travel time.

Revision ID: 0016
Revises: 0015
"""
import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("appointment", sa.Column("travel_minutes", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("appointment", "travel_minutes")
