"""Ending a team member's access to a customer's room, independent of the AI agent, with the work remembered
in the database.

Whenever a transfer that had an employee assigned has been closed (completed, cancelled, failed, timed out),
LiveKit must agree: the employee is removed from the room and their token revoked, and when a human
conversation really took place the room is closed and the customer's cached token revoked. A closed database
row is never taken as proof that LiveKit access ended.

* The work is persisted BEFORE any LiveKit call: a closed transfer is first marked `pending` with the list of
  operations still required (employee, room, customer), then attempted. After a restart the database still
  says what is outstanding. A transfer that was closed but never marked (a crash in between) is found by its
  closed state and marked on the next pass.
* An operation is removed from the list only when LiveKit confirmed it; `completed` is set only when the list
  is empty. A partial success keeps only the unfinished operations.
* Retries are bounded: exponential back-off (15 s up to 15 min), at most MAX_PER_PASS transfers per pass, and a
  last-resort `abandoned` after MAX_ATTEMPTS (logged as an error). Age alone never stops a retry.
* An attempt first claims the row (a short lease in `cleanup_next_attempt_at`, committed before the LiveKit
  calls, with SKIP LOCKED), so concurrent passes do not repeat each other's work; the operations are
  idempotent anyway.
* The revocation time is computed when each call is made (LiveKit requires it to be within 60 seconds of its
  own clock). The employee's participant identity is unique to the TRANSFER (employee-<transfer id>), so
  revoking it can never touch a newer assignment of the same employee, however late a retry runs.
* No credentials and no provider text are stored: only the operation name and a short category.
* There is no scheduler. The pass runs when the transfer or call APIs are used, so on a quiet system cleanup
  can be delayed until the next request.
"""

import logging
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import livekit_admin
from app.db.models import CallRecord, HumanTransferRequest

logger = logging.getLogger("taskforce-ai-backend")

CLOSED = ("cancelled", "failed", "completed", "timed_out")
FINISHED_CALLS = ("completed", "disconnected", "failed")
EMPLOYEE_PREFIX = "employee-"
SCAN_SECONDS = 5  # a non-forced pass runs at most this often per process
MAX_PER_PASS = 6
MAX_ATTEMPTS = 200
LEASE_SECONDS = 30
FIRST_RETRY_SECONDS = 15
MAX_RETRY_SECONDS = 900

_last_scan = 0.0


def reset_state() -> None:
    """For tests: forget only the in-process throttle (everything else is in the database)."""

    global _last_scan
    _last_scan = 0.0


def employee_identity(transfer_id) -> str:
    """The participant identity a team member joins with for ONE transfer."""

    return f"{EMPLOYEE_PREFIX}{transfer_id}"


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _customer_identity(room: str) -> str | None:
    return "web-" + room.removeprefix("call-") if room.startswith("call-") else None


def backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(FIRST_RETRY_SECONDS * 2 ** max(attempts - 1, 0), MAX_RETRY_SECONDS))


def _mark_pending(session: Session) -> None:
    """Closed transfers with an employee that have no cleanup recorded yet become `pending`, with the
    operations they need, and that is committed before anything is sent to LiveKit."""

    rows = session.scalars(
        select(HumanTransferRequest)
        .where(
            HumanTransferRequest.assigned_employee_id.is_not(None),
            HumanTransferRequest.status.in_(CLOSED),
            HumanTransferRequest.cleanup_status == "none",
        )
        .order_by(HumanTransferRequest.updated_at)
        .limit(MAX_PER_PASS * 2)
        .with_for_update(skip_locked=True)
    ).all()
    for transfer in rows:
        needs = ["employee"]
        if transfer.connected_at is not None:
            call = session.get(CallRecord, transfer.call_id)
            if call is None or call.status not in FINISHED_CALLS:
                continue  # the call is not finished yet: look again on a later pass
            needs += ["room", "customer"]
        transfer.cleanup_status, transfer.cleanup_remaining = "pending", ",".join(needs)
    session.commit()


def _claim(session: Session, now: datetime) -> list[tuple]:
    """Take the due pending rows: count the attempt and set a short lease, committed BEFORE any LiveKit
    call. Returns (transfer id, room, employee identity, remaining operations)."""

    rows = session.scalars(
        select(HumanTransferRequest)
        .where(
            HumanTransferRequest.cleanup_status == "pending",
            (HumanTransferRequest.cleanup_next_attempt_at.is_(None))
            | (HumanTransferRequest.cleanup_next_attempt_at <= now),
        )
        .order_by(HumanTransferRequest.updated_at)
        .limit(MAX_PER_PASS)
        .with_for_update(skip_locked=True)
    ).all()
    claimed = []
    for transfer in rows:
        if transfer.cleanup_attempts >= MAX_ATTEMPTS:
            transfer.cleanup_status = "abandoned"
            logger.error("LiveKit cleanup abandoned after %s attempts for transfer %s", MAX_ATTEMPTS, transfer.id)
            continue
        call = session.get(CallRecord, transfer.call_id)
        if call is None:
            continue
        transfer.cleanup_attempts += 1
        transfer.cleanup_last_attempt_at = now
        transfer.cleanup_next_attempt_at = now + timedelta(seconds=LEASE_SECONDS)
        claimed.append(
            (
                transfer.id,
                call.session_id,
                employee_identity(transfer.id),
                [op for op in (transfer.cleanup_remaining or "").split(",") if op],
            )
        )
    session.commit()
    return claimed


def _perform(room: str, employee: str, remaining: list[str]) -> tuple[list[str], str | None]:
    """Run each outstanding operation; return what is still outstanding and a short sanitized reason."""

    left, reason = list(remaining), None
    actions = {
        "employee": lambda: livekit_admin.remove_participant(room, employee),
        "room": lambda: livekit_admin.delete_room(room),
        "customer": lambda: livekit_admin.remove_participant(room, _customer_identity(room) or ""),
    }
    for op in remaining:
        if op == "customer" and _customer_identity(room) is None:
            left.remove(op)  # a room without the website's naming has no customer token to revoke
            continue
        try:
            actions[op]()
        except livekit_admin.LiveKitAdminError as error:
            reason = f"{op}: {error}"[:200]
        else:
            left.remove(op)
    return left, reason


def _record(session: Session, transfer_id, left: list[str], reason: str | None, now: datetime) -> None:
    transfer = session.scalar(
        select(HumanTransferRequest).where(HumanTransferRequest.id == transfer_id).with_for_update()
    )
    if transfer is None:
        session.rollback()
        return
    if not left:
        transfer.cleanup_status, transfer.cleanup_remaining = "completed", None
        transfer.cleanup_error, transfer.cleanup_next_attempt_at = None, None
    else:
        transfer.cleanup_remaining = ",".join(left)
        transfer.cleanup_error = reason
        transfer.cleanup_next_attempt_at = now + backoff(transfer.cleanup_attempts)
    session.commit()


def reconcile(session: Session, now: datetime | None = None, *, force: bool = False) -> int:
    """Do what is outstanding. Returns the number of transfers attempted. Never raises."""

    global _last_scan
    if not livekit_admin.configured():
        return 0
    if not force and time.monotonic() - _last_scan < SCAN_SECONDS:
        return 0
    _last_scan = time.monotonic()

    try:
        _mark_pending(session)
        claimed = _claim(session, now or datetime.now(UTC))
        for transfer_id, room, employee, remaining in claimed:
            left, reason = _perform(room, employee, remaining)
            _record(session, transfer_id, left, reason, datetime.now(UTC))
            if left:
                logger.warning("LiveKit cleanup incomplete for transfer %s (%s), will retry", transfer_id, reason)
        return len(claimed)
    except Exception:
        session.rollback()
        logger.error("LiveKit cleanup pass failed", exc_info=True)
        return 0
