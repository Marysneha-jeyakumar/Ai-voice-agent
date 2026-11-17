"""web app: users, employee notes, completed lead status, call user link

Adds the users table (website sign-ins), leads.employee_notes, the new lead status
"completed", and call_records.user_id (which call a signed-in user started). Existing
rows and workflows are not changed.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "status IN ('new', 'follow_up_required', 'demo_requested', 'qualified', 'closed')"
NEW = "status IN ('new', 'follow_up_required', 'demo_requested', 'qualified', 'completed', 'closed')"


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("google_sub", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "last_login_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "email = lower(email)", name=op.f("ck_users_email_lowercase")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("google_sub", name=op.f("uq_users_google_sub")),
    )

    op.add_column("leads", sa.Column("employee_notes", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_leads_employee_notes_length"),
        "leads",
        "employee_notes IS NULL OR length(employee_notes) <= 2000",
    )
    op.drop_constraint(op.f("ck_leads_status_valid"), "leads", type_="check")
    op.create_check_constraint(op.f("ck_leads_status_valid"), "leads", NEW)

    op.add_column("call_records", sa.Column("user_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_call_records_user_id_users"),
        "call_records",
        "users",
        ["user_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_call_records_user_id", "call_records", ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_call_records_user_id", table_name="call_records")
    op.drop_constraint(
        op.f("fk_call_records_user_id_users"), "call_records", type_="foreignkey"
    )
    op.drop_column("call_records", "user_id")

    op.execute("UPDATE leads SET status = 'closed' WHERE status = 'completed'")
    op.drop_constraint(op.f("ck_leads_status_valid"), "leads", type_="check")
    op.create_check_constraint(op.f("ck_leads_status_valid"), "leads", OLD)
    op.drop_constraint(op.f("ck_leads_employee_notes_length"), "leads", type_="check")
    op.drop_column("leads", "employee_notes")

    op.drop_table("users")
