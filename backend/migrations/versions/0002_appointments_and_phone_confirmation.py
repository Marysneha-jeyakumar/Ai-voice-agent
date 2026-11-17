"""appointments and phone confirmation

Adds the appointments table (one demonstration booked in Google Calendar) and two
columns on customers that record a phone number the customer confirmed when it was
read back to them. Nothing existing is recreated or changed.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "customers",
        sa.Column(
            "phone_confirmed",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.add_column(
        "customers",
        sa.Column("phone_confirmed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_customers_phone_confirmed_needs_phone"),
        "customers",
        "phone_confirmed = false OR phone IS NOT NULL",
    )

    op.create_table(
        "appointments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("lead_id", sa.Uuid(), nullable=True),
        sa.Column("google_event_id", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("meet_url", sa.String(length=300), nullable=True),
        sa.Column(
            "status", sa.String(length=20), server_default="pending", nullable=False
        ),
        sa.Column("failure_reason", sa.String(length=40), nullable=True),
        sa.Column(
            "customer_invitation_status",
            sa.String(length=20),
            server_default="pending",
            nullable=False,
        ),
        sa.Column(
            "team_notification_status",
            sa.String(length=20),
            server_default="pending",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'confirmed', 'failed')",
            name=op.f("ck_appointments_status_valid"),
        ),
        sa.CheckConstraint(
            "customer_invitation_status IN ('pending', 'sent', 'failed')",
            name=op.f("ck_appointments_customer_invitation_status_valid"),
        ),
        sa.CheckConstraint(
            "team_notification_status IN ('pending', 'sending', 'sent', 'failed', 'not_configured')",
            name=op.f("ck_appointments_team_notification_status_valid"),
        ),
        sa.CheckConstraint(
            "end_at > start_at", name=op.f("ck_appointments_ends_after_start")
        ),
        sa.CheckConstraint(
            "status <> 'confirmed' OR meet_url IS NOT NULL",
            name=op.f("ck_appointments_confirmed_needs_meet_url"),
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customers.id"],
            name=op.f("fk_appointments_customer_id_customers"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lead_id"],
            ["leads.id"],
            name=op.f("fk_appointments_lead_id_leads"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_appointments")),
        sa.UniqueConstraint(
            "google_event_id", name=op.f("uq_appointments_google_event_id")
        ),
        sa.UniqueConstraint(
            "idempotency_key", name=op.f("uq_appointments_idempotency_key")
        ),
    )
    op.create_index(
        "ix_appointments_customer_id", "appointments", ["customer_id"], unique=False
    )
    op.create_index(
        "ix_appointments_status_start_at",
        "appointments",
        ["status", "start_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_appointments_status_start_at", table_name="appointments")
    op.drop_index("ix_appointments_customer_id", table_name="appointments")
    op.drop_table("appointments")
    op.drop_constraint(
        op.f("ck_customers_phone_confirmed_needs_phone"), "customers", type_="check"
    )
    op.drop_column("customers", "phone_confirmed_at")
    op.drop_column("customers", "phone_confirmed")
