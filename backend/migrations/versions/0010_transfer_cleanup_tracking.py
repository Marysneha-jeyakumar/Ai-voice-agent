"""persistent LiveKit access cleanup tracking for human transfers

Additive only: six new columns on human_transfer_requests. No existing column, record, call outcome, customer
or appointment changes. Transfers that were already closed before this migration are marked "completed" (they
predate cleanup tracking and nothing is pending for them).

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "human_transfer_requests"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("cleanup_status", sa.String(length=10), server_default="none", nullable=False))
    op.add_column(TABLE, sa.Column("cleanup_remaining", sa.String(length=40), nullable=True))
    op.add_column(TABLE, sa.Column("cleanup_attempts", sa.Integer(), server_default="0", nullable=False))
    op.add_column(TABLE, sa.Column("cleanup_last_attempt_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(TABLE, sa.Column("cleanup_next_attempt_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(TABLE, sa.Column("cleanup_error", sa.String(length=200), nullable=True))
    op.create_check_constraint(
        op.f("ck_human_transfer_requests_cleanup_status_valid"),
        TABLE,
        "cleanup_status IN ('none', 'pending', 'completed', 'abandoned')",
    )
    op.create_index(
        "ix_human_transfer_requests_cleanup", TABLE, ["cleanup_status", "cleanup_next_attempt_at"]
    )
    op.execute(
        f"UPDATE {TABLE} SET cleanup_status = 'completed' "
        "WHERE status IN ('cancelled', 'failed', 'completed', 'timed_out', 'unavailable')"
    )


def downgrade() -> None:
    op.drop_index("ix_human_transfer_requests_cleanup", table_name=TABLE)
    op.drop_constraint(op.f("ck_human_transfer_requests_cleanup_status_valid"), TABLE, type_="check")
    for column in (
        "cleanup_error",
        "cleanup_next_attempt_at",
        "cleanup_last_attempt_at",
        "cleanup_attempts",
        "cleanup_remaining",
        "cleanup_status",
    ):
        op.drop_column(TABLE, column)
