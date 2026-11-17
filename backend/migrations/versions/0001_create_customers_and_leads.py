"""create customers and leads

The first tables: customers (people who agreed to be contacted) and leads (one
enquiry each, many per customer).

Revision ID: 0001
Revises: nothing
Create Date: 2026-11-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "customers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("full_name", sa.String(length=200), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=True),
        sa.Column("phone", sa.String(length=16), nullable=True),
        sa.Column("company_name", sa.String(length=200), nullable=True),
        sa.Column("preferred_language", sa.String(length=2), nullable=True),
        sa.Column(
            "contact_consent",
            sa.Boolean(),
            server_default=sa.text("false"),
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
            "phone IS NULL OR (substr(phone, 1, 1) = '+' AND length(phone) >= 8)",
            name=op.f("ck_customers_phone_international"),
        ),
        sa.CheckConstraint(
            "preferred_language IS NULL OR preferred_language IN ('en', 'ta', 'si')",
            name=op.f("ck_customers_preferred_language_valid"),
        ),
        sa.CheckConstraint(
            "email IS NOT NULL OR phone IS NOT NULL",
            name=op.f("ck_customers_contact_method_required"),
        ),
        sa.CheckConstraint(
            "email IS NULL OR email = lower(email)",
            name=op.f("ck_customers_email_lowercase"),
        ),
        sa.CheckConstraint(
            "length(trim(full_name)) >= 2",
            name=op.f("ck_customers_full_name_min_length"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customers")),
        sa.UniqueConstraint("email", name=op.f("uq_customers_email")),
        sa.UniqueConstraint("phone", name=op.f("uq_customers_phone")),
    )
    op.create_table(
        "leads",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("enquiry_type", sa.String(length=30), nullable=False),
        sa.Column("interested_service", sa.String(length=40), nullable=True),
        sa.Column("enquiry_notes", sa.Text(), nullable=True),
        sa.Column(
            "demo_requested",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "follow_up_requested",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=20), server_default="new", nullable=False),
        sa.Column(
            "source", sa.String(length=30), server_default="voice_agent", nullable=False
        ),
        sa.Column(
            "consent_recorded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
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
            "enquiry_type IN ('general_enquiry', 'demo_request', 'follow_up_request', 'pricing_enquiry', 'other')",
            name=op.f("ck_leads_enquiry_type_valid"),
        ),
        sa.CheckConstraint(
            "interested_service IS NULL OR interested_service IN ('ai_voice_agents', 'ai_booking_agents', 'ai_workflow_agents', 'ai_document_processing', 'business_intelligence', 'custom_ai_software', 'not_sure')",
            name=op.f("ck_leads_interested_service_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('new', 'follow_up_required', 'demo_requested', 'qualified', 'closed')",
            name=op.f("ck_leads_status_valid"),
        ),
        sa.CheckConstraint(
            "enquiry_notes IS NULL OR length(enquiry_notes) <= 2000",
            name=op.f("ck_leads_enquiry_notes_length"),
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customers.id"],
            name=op.f("fk_leads_customer_id_customers"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_leads")),
        sa.UniqueConstraint("idempotency_key", name=op.f("uq_leads_idempotency_key")),
    )
    op.create_index("ix_leads_customer_id", "leads", ["customer_id"], unique=False)
    op.create_index(
        "ix_leads_status_created_at", "leads", ["status", "created_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_leads_status_created_at", table_name="leads")
    op.drop_index("ix_leads_customer_id", table_name="leads")
    op.drop_table("leads")
    op.drop_table("customers")
