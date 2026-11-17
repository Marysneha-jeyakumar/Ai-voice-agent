"""call records

One row per customer call: when it started and ended, the language, links to the
customer, lead and appointment it produced, and a short structured summary. No
conversation text and no audio are stored. Nothing existing is changed.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "call_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.String(length=128), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("lead_id", sa.Uuid(), nullable=True),
        sa.Column("appointment_id", sa.Uuid(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("language", sa.String(length=2), nullable=True),
        sa.Column("call_purpose", sa.String(length=300), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("key_points", sa.JSON(), nullable=True),
        sa.Column("interested_service", sa.String(length=40), nullable=True),
        sa.Column("sentiment", sa.String(length=10), nullable=True),
        sa.Column("outcome", sa.String(length=20), nullable=True),
        sa.Column(
            "follow_up_required",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("next_action", sa.String(length=500), nullable=True),
        sa.Column(
            "status", sa.String(length=20), server_default="in_progress", nullable=False
        ),
        sa.Column(
            "summary_status",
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
            "status IN ('in_progress', 'completed', 'disconnected', 'failed')",
            name=op.f("ck_call_records_status_valid"),
        ),
        sa.CheckConstraint(
            "summary_status IN ('pending', 'completed', 'failed', 'skipped')",
            name=op.f("ck_call_records_summary_status_valid"),
        ),
        sa.CheckConstraint(
            "outcome IS NULL OR outcome IN ('general_enquiry', 'demo_requested', 'demo_booked', 'follow_up_required', 'no_action')",
            name=op.f("ck_call_records_outcome_valid"),
        ),
        sa.CheckConstraint(
            "sentiment IS NULL OR sentiment IN ('positive', 'neutral', 'negative', 'unknown')",
            name=op.f("ck_call_records_sentiment_valid"),
        ),
        sa.CheckConstraint(
            "language IS NULL OR language IN ('en', 'ta', 'si')",
            name=op.f("ck_call_records_language_valid"),
        ),
        sa.CheckConstraint(
            "interested_service IS NULL OR interested_service IN ('ai_voice_agents', 'ai_booking_agents', 'ai_workflow_agents', 'ai_document_processing', 'business_intelligence', 'custom_ai_software', 'not_sure')",
            name=op.f("ck_call_records_interested_service_valid"),
        ),
        sa.CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds >= 0",
            name=op.f("ck_call_records_duration_not_negative"),
        ),
        sa.CheckConstraint(
            "ended_at IS NULL OR ended_at >= started_at",
            name=op.f("ck_call_records_ends_after_start"),
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customers.id"],
            name=op.f("fk_call_records_customer_id_customers"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lead_id"],
            ["leads.id"],
            name=op.f("fk_call_records_lead_id_leads"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["appointment_id"],
            ["appointments.id"],
            name=op.f("fk_call_records_appointment_id_appointments"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_call_records")),
        sa.UniqueConstraint("session_id", name=op.f("uq_call_records_session_id")),
    )
    op.create_index(
        "ix_call_records_started_at", "call_records", ["started_at"], unique=False
    )
    op.create_index(
        "ix_call_records_status_started_at",
        "call_records",
        ["status", "started_at"],
        unique=False,
    )
    op.create_index(
        "ix_call_records_customer_id", "call_records", ["customer_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_call_records_customer_id", table_name="call_records")
    op.drop_index("ix_call_records_status_started_at", table_name="call_records")
    op.drop_index("ix_call_records_started_at", table_name="call_records")
    op.drop_table("call_records")
