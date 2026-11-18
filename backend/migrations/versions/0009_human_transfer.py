"""human transfer, phase 1: employee presence, transfer requests, per-employee declines

Three NEW tables only. No existing table, record, call number or call finalization changes.

* employee_presence: what an employee chose (available / offline) and when they last checked in.
* human_transfer_requests: one row per request to hand a live call to a team member. Partial unique
  indexes make the database refuse a second active transfer for a call and a second active
  assignment for an employee.
* human_transfer_declines: which employee declined which request.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ACTIVE = "status IN ('waiting', 'accepted', 'connecting', 'connected')"
ASSIGNED = "status IN ('accepted', 'connecting', 'connected')"


def upgrade() -> None:
    op.create_table(
        "employee_presence",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("availability", sa.String(length=10), server_default="offline", nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "availability IN ('available', 'offline')",
            name=op.f("ck_employee_presence_availability_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"],
            name=op.f("fk_employee_presence_user_id_users"), ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_employee_presence")),
    )

    op.create_table(
        "human_transfer_requests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
        sa.Column("call_id", sa.Uuid(), nullable=False),
        sa.Column("assigned_employee_id", sa.Uuid(), nullable=True),
        sa.Column("reason", sa.String(length=300), nullable=False),
        sa.Column("handoff_summary", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="waiting", nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("connect_deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure_reason", sa.String(length=40), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('waiting', 'accepted', 'connecting', 'connected', 'completed', "
            "'cancelled', 'timed_out', 'failed', 'unavailable')",
            name=op.f("ck_human_transfer_requests_status_valid"),
        ),
        sa.CheckConstraint(
            f"NOT ({ASSIGNED}) OR assigned_employee_id IS NOT NULL",
            name=op.f("ck_human_transfer_requests_assigned_has_employee"),
        ),
        sa.CheckConstraint(
            "expires_at > requested_at",
            name=op.f("ck_human_transfer_requests_expires_after_request"),
        ),
        sa.CheckConstraint(
            "length(trim(reason)) >= 1",
            name=op.f("ck_human_transfer_requests_reason_not_blank"),
        ),
        sa.ForeignKeyConstraint(
            ["call_id"], ["call_records.id"],
            name=op.f("fk_human_transfer_requests_call_id_call_records"), ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["assigned_employee_id"], ["users.id"],
            name=op.f("fk_human_transfer_requests_assigned_employee_id_users"), ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_human_transfer_requests")),
        sa.UniqueConstraint("idempotency_key", name=op.f("uq_human_transfer_requests_idempotency_key")),
    )
    op.create_index(
        "uq_human_transfer_requests_active_call",
        "human_transfer_requests",
        ["call_id"],
        unique=True,
        postgresql_where=sa.text(ACTIVE),
    )
    op.create_index(
        "uq_human_transfer_requests_active_employee",
        "human_transfer_requests",
        ["assigned_employee_id"],
        unique=True,
        postgresql_where=sa.text(ASSIGNED),
    )
    op.create_index(
        "ix_human_transfer_requests_status_expires_at",
        "human_transfer_requests",
        ["status", "expires_at"],
    )

    op.create_table(
        "human_transfer_declines",
        sa.Column("transfer_id", sa.Uuid(), nullable=False),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("declined_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["transfer_id"], ["human_transfer_requests.id"],
            name=op.f("fk_human_transfer_declines_transfer_id_human_transfer_requests"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["employee_id"], ["users.id"],
            name=op.f("fk_human_transfer_declines_employee_id_users"), ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("transfer_id", "employee_id", name=op.f("pk_human_transfer_declines")),
    )


def downgrade() -> None:
    op.drop_table("human_transfer_declines")
    op.drop_index("ix_human_transfer_requests_status_expires_at", table_name="human_transfer_requests")
    op.drop_index("uq_human_transfer_requests_active_employee", table_name="human_transfer_requests")
    op.drop_index("uq_human_transfer_requests_active_call", table_name="human_transfer_requests")
    op.drop_table("human_transfer_requests")
    op.drop_table("employee_presence")
