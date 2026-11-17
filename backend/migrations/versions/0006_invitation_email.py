"""invitation email

The address a customer chose on screen for the Google Calendar invitation, when it is
not their own email. One nullable column on the existing appointments table.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "appointments",
        sa.Column("invitation_email", sa.String(length=254), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("appointments", "invitation_email")
