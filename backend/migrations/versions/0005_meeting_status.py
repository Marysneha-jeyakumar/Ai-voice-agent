"""meeting status

Lets an employee record by hand whether a booked meeting was held. Two columns on the
existing appointments table; every existing appointment starts as "scheduled".

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "appointments",
        sa.Column(
            "meeting_status",
            sa.String(length=20),
            server_default="scheduled",
            nullable=False,
        ),
    )
    op.add_column(
        "appointments",
        sa.Column("meeting_marked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_appointments_meeting_status_valid"),
        "appointments",
        "meeting_status IN ('scheduled', 'done', 'not_done')",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_appointments_meeting_status_valid"), "appointments", type_="check"
    )
    op.drop_column("appointments", "meeting_marked_at")
    op.drop_column("appointments", "meeting_status")
