"""employee resolution notes for human transfers

Additive only: five nullable columns on human_transfer_requests. Existing rows keep NULL (nothing is invented
for historical transfers). No call outcome, customer, lead or appointment changes.

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "human_transfer_requests"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("resolution_status", sa.String(length=20), nullable=True))
    op.add_column(TABLE, sa.Column("resolution_summary", sa.Text(), nullable=True))
    op.add_column(TABLE, sa.Column("resolution_next_action", sa.String(length=500), nullable=True))
    op.add_column(TABLE, sa.Column("resolution_by", sa.Uuid(), nullable=True))
    op.add_column(TABLE, sa.Column("resolution_at", sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key(
        op.f("fk_human_transfer_requests_resolution_by_users"), TABLE, "users", ["resolution_by"], ["id"], ondelete="RESTRICT"
    )
    op.create_check_constraint(
        op.f("ck_human_transfer_requests_resolution_status_valid"),
        TABLE,
        "resolution_status IS NULL OR resolution_status IN ('resolved', 'follow_up_required', 'unresolved')",
    )
    op.create_check_constraint(
        op.f("ck_human_transfer_requests_resolution_summary_length"),
        TABLE,
        "resolution_summary IS NULL OR length(resolution_summary) <= 2000",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_human_transfer_requests_resolution_summary_length"), TABLE, type_="check")
    op.drop_constraint(op.f("ck_human_transfer_requests_resolution_status_valid"), TABLE, type_="check")
    op.drop_constraint(op.f("fk_human_transfer_requests_resolution_by_users"), TABLE, type_="foreignkey")
    for column in ("resolution_at", "resolution_by", "resolution_next_action", "resolution_summary", "resolution_status"):
        op.drop_column(TABLE, column)
