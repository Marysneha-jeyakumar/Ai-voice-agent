"""universal call logging: readable call numbers, connection tracking, end reasons

* call_records.call_number: CALL-000001 style reference from a PostgreSQL sequence (never COUNT
  or MAX + 1). Existing calls are numbered once, oldest first, ties broken by their UUID.
* call_records.connected_at: when the voice agent joined. Existing calls were created by the
  agent when it joined, so their start is their connection time.
* call_records.end_reason and user_turn_count: new, NULL for existing calls (not known).
* status gains "connecting"; outcome gains "no_conversation", "service_interest", "unknown".

No rows are deleted or recreated, and no customer or lead is created.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SEQUENCE = "call_records_call_number_seq"

OLD_STATUS = "status IN ('in_progress', 'completed', 'disconnected', 'failed')"
NEW_STATUS = (
    "status IN ('connecting', 'in_progress', 'completed', 'disconnected', 'failed')"
)
OLD_OUTCOME = (
    "outcome IS NULL OR outcome IN ('general_enquiry', 'demo_requested', "
    "'demo_booked', 'follow_up_required', 'no_action')"
)
NEW_OUTCOME = (
    "outcome IS NULL OR outcome IN ('no_conversation', 'general_enquiry', "
    "'service_interest', 'demo_requested', 'demo_booked', 'follow_up_required', "
    "'no_action', 'unknown')"
)
END_REASON = (
    "end_reason IS NULL OR end_reason IN ('user_ended', 'participant_disconnected', "
    "'network_error', 'connection_failed', 'agent_unavailable', 'inactivity_timeout', "
    "'maximum_duration', 'agent_error', 'unknown')"
)


def _replace_check(name: str, expression: str) -> None:
    op.drop_constraint(op.f(f"ck_call_records_{name}"), "call_records", type_="check")
    op.create_check_constraint(op.f(f"ck_call_records_{name}"), "call_records", expression)


def upgrade() -> None:
    op.add_column("call_records", sa.Column("connected_at", sa.DateTime(timezone=True)))
    op.add_column("call_records", sa.Column("end_reason", sa.String(length=30)))
    op.add_column("call_records", sa.Column("user_turn_count", sa.Integer()))
    op.add_column("call_records", sa.Column("call_number", sa.Integer()))

    # Existing calls were created by the agent when it joined the room.
    op.execute("UPDATE call_records SET connected_at = started_at")

    # Number the existing calls oldest first (the UUID breaks ties), then continue the sequence.
    op.execute(f"CREATE SEQUENCE {SEQUENCE}")
    op.execute(
        "WITH ordered AS ("
        "  SELECT id, row_number() OVER (ORDER BY started_at, id) AS n FROM call_records"
        ") UPDATE call_records AS c SET call_number = ordered.n "
        "FROM ordered WHERE c.id = ordered.id"
    )
    op.execute(
        f"SELECT setval('{SEQUENCE}', "
        "COALESCE((SELECT MAX(call_number) FROM call_records), 0) + 1, false)"
    )
    op.execute(
        f"ALTER TABLE call_records ALTER COLUMN call_number "
        f"SET DEFAULT nextval('{SEQUENCE}')"
    )
    op.execute(f"ALTER SEQUENCE {SEQUENCE} OWNED BY call_records.call_number")
    op.alter_column("call_records", "call_number", nullable=False)
    op.create_unique_constraint(
        op.f("uq_call_records_call_number"), "call_records", ["call_number"]
    )

    _replace_check("status_valid", NEW_STATUS)
    _replace_check("outcome_valid", NEW_OUTCOME)
    op.create_check_constraint(
        op.f("ck_call_records_end_reason_valid"), "call_records", END_REASON
    )
    op.create_check_constraint(
        op.f("ck_call_records_user_turn_count_not_negative"),
        "call_records",
        "user_turn_count IS NULL OR user_turn_count >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_call_records_user_turn_count_not_negative"), "call_records", type_="check"
    )
    op.drop_constraint(op.f("ck_call_records_end_reason_valid"), "call_records", type_="check")

    # The older vocabulary cannot hold the new values: map them to the nearest old meaning.
    op.execute("UPDATE call_records SET status = 'failed' WHERE status = 'connecting'")
    op.execute(
        "UPDATE call_records SET outcome = 'no_action' "
        "WHERE outcome IN ('no_conversation', 'unknown')"
    )
    op.execute(
        "UPDATE call_records SET outcome = 'general_enquiry' "
        "WHERE outcome = 'service_interest'"
    )
    _replace_check("outcome_valid", OLD_OUTCOME)
    _replace_check("status_valid", OLD_STATUS)

    op.drop_constraint(op.f("uq_call_records_call_number"), "call_records", type_="unique")
    op.drop_column("call_records", "call_number")
    op.execute(f"DROP SEQUENCE IF EXISTS {SEQUENCE}")
    op.drop_column("call_records", "user_turn_count")
    op.drop_column("call_records", "end_reason")
    op.drop_column("call_records", "connected_at")
