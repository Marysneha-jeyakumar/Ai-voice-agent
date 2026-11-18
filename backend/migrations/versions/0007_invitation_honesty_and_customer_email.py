"""invitation honesty and the customer confirmation email

* customer_invitation_status may now be "on_calendar": the customer owns the calendar, so Google
  sends no email and the event is simply on their calendar.
* appointments.customer_email_status tracks the separate direct confirmation email to the
  customer. Existing appointments start as "disabled" (nothing is ever sent retroactively).

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_INVITATION = "customer_invitation_status IN ('pending', 'sent', 'failed')"
NEW_INVITATION = (
    "customer_invitation_status IN ('pending', 'sent', 'failed', 'on_calendar')"
)


def upgrade() -> None:
    op.drop_constraint(
        op.f("ck_appointments_customer_invitation_status_valid"),
        "appointments",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_appointments_customer_invitation_status_valid"),
        "appointments",
        NEW_INVITATION,
    )
    op.add_column(
        "appointments",
        sa.Column(
            "customer_email_status",
            sa.String(length=20),
            server_default="disabled",
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("ck_appointments_customer_email_status_valid"),
        "appointments",
        "customer_email_status IN ('disabled', 'pending', 'sending', 'sent', 'failed')",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_appointments_customer_email_status_valid"),
        "appointments",
        type_="check",
    )
    op.drop_column("appointments", "customer_email_status")
    op.execute(
        "UPDATE appointments SET customer_invitation_status = 'sent' "
        "WHERE customer_invitation_status = 'on_calendar'"
    )
    op.drop_constraint(
        op.f("ck_appointments_customer_invitation_status_valid"),
        "appointments",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_appointments_customer_invitation_status_valid"),
        "appointments",
        OLD_INVITATION,
    )
