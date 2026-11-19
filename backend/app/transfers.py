"""Human transfer, phase 1: who can take a call, and who has taken it.

Employees choose Available or Offline and send a heartbeat. The backend decides whether that
counts as online (the heartbeat must be recent) and whether they are busy (they hold an accepted
request). The browser never sets either.

A request to hand a live call to a person is one row that references the existing call record and
never changes it. One employee can take it: the assignment is a locked, conditional update, and
partial unique indexes make the database itself refuse a second active transfer for a call or a
second active assignment for an employee. Expiry is checked from the stored deadlines whenever these
operations run (no timer, no scheduler), so a closed browser or a lost connection cannot leave a
request or an employee stuck.

"accepted" is NOT "connected": joining the customer's audio belongs to the next phase.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import transfer_cleanup
from app.availability import WEEKDAYS
from app.config import settings
from app.db.models import (
    ASSIGNED_TRANSFER_STATUSES,
    EmployeePresence,
    HumanTransferDecline,
    HumanTransferRequest,
    Lead,
    User,
    CallRecord,
    Customer,
)
from app.errors import ApiError

logger = logging.getLogger("taskforce-ai-backend")

ASSIGNED = list(ASSIGNED_TRANSFER_STATUSES)


def utcnow() -> datetime:
    return datetime.now(UTC)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


# ---- support hours ----------------------------------------------------------------------------------------


def _parse_hhmm(value: str) -> time | None:
    try:
        hours, minutes = (int(part) for part in value.strip().split(":"))
        return time(hours, minutes)
    except (ValueError, TypeError, AttributeError):
        return None


def support_open(now: datetime) -> bool:
    """True when the configured human support schedule is open. The days are never assumed: with
    HUMAN_SUPPORT_DAYS empty or invalid, human support is closed."""

    days: set[int] = set()
    for name in (settings.human_support_days or "").split(","):
        name = name.strip().lower()
        if name:
            if name not in WEEKDAYS:
                return False
            days.add(WEEKDAYS[name])
    opens, closes = _parse_hhmm(settings.human_support_start), _parse_hhmm(settings.human_support_end)
    if not days or opens is None or closes is None:
        return False
    try:
        local = _utc(now).astimezone(ZoneInfo(settings.human_support_timezone))
    except Exception:
        return False
    return local.weekday() in days and opens <= local.time().replace(second=0, microsecond=0) < closes


# ---- presence ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PresenceView:
    availability: str  # what the employee chose
    status: str  # what the backend says: available | offline | busy
    last_seen_at: datetime | None


def require_employee(session: Session, employee_id: uuid.UUID) -> None:
    """The id comes from the website server's verified session. It must be a real account."""

    if session.get(User, employee_id) is None:
        raise ApiError(403, "unknown_employee", "That employee account was not found.")


def _assignment(session: Session, employee_id: uuid.UUID) -> HumanTransferRequest | None:
    return session.scalars(
        select(HumanTransferRequest).where(
            HumanTransferRequest.assigned_employee_id == employee_id,
            HumanTransferRequest.status.in_(ASSIGNED),
        )
    ).first()


def presence_for(session: Session, employee_id: uuid.UUID, now: datetime) -> PresenceView:
    row = session.get(EmployeePresence, employee_id)
    availability = row.availability if row else "offline"
    last_seen = _utc(row.last_seen_at) if row and row.last_seen_at else None
    fresh = last_seen is not None and now - last_seen <= timedelta(
        seconds=settings.employee_availability_expiry_seconds
    )
    if _assignment(session, employee_id) is not None:
        status = "busy"
    elif availability == "available" and fresh:
        status = "available"
    else:
        status = "offline"
    return PresenceView(availability, status, last_seen)


def _presence_row(session: Session, employee_id: uuid.UUID) -> EmployeePresence:
    row = session.get(EmployeePresence, employee_id)
    if row is None:
        row = EmployeePresence(user_id=employee_id, availability="offline")
        session.add(row)
        try:
            session.flush()
        except IntegrityError:  # two first heartbeats at once
            session.rollback()
            row = session.get(EmployeePresence, employee_id)
            assert row is not None
    return row


def set_availability(
    session: Session, employee_id: uuid.UUID, availability: str, now: datetime | None = None
) -> PresenceView:
    now = now or utcnow()
    require_employee(session, employee_id)
    sweep(session, now)
    row = _presence_row(session, employee_id)
    row.availability = availability
    if availability == "available":
        row.last_seen_at = now  # choosing Available counts as a first heartbeat
    session.commit()
    return presence_for(session, employee_id, now)


def heartbeat(session: Session, employee_id: uuid.UUID, now: datetime | None = None) -> PresenceView:
    now = now or utcnow()
    require_employee(session, employee_id)
    sweep(session, now)
    _presence_row(session, employee_id).last_seen_at = now
    session.commit()
    return presence_for(session, employee_id, now)


def eligible_employee_ids(session: Session, now: datetime) -> set[uuid.UUID]:
    """Employees who could accept right now: chose Available, heartbeat recent, not busy."""

    fresh_after = now - timedelta(seconds=settings.employee_availability_expiry_seconds)
    busy = select(HumanTransferRequest.assigned_employee_id).where(
        HumanTransferRequest.status.in_(ASSIGNED),
        HumanTransferRequest.assigned_employee_id.is_not(None),
    )
    return set(
        session.scalars(
            select(EmployeePresence.user_id).where(
                EmployeePresence.availability == "available",
                EmployeePresence.last_seen_at >= fresh_after,
                EmployeePresence.user_id.not_in(busy),
            )
        )
    )


# ---- expiry (database-backed; runs whenever transfers are used) -----------------------------------------------


def sweep(session: Session, now: datetime) -> None:
    """Close what has run out of time. A waiting request past its deadline stops being acceptable;
    an accepted request that never connected releases its employee."""

    waiting = session.execute(
        update(HumanTransferRequest)
        .where(HumanTransferRequest.status == "waiting", HumanTransferRequest.expires_at <= now)
        .values(status="timed_out", ended_at=now, failure_reason="no_answer", updated_at=now)
        .execution_options(synchronize_session=False)
    )
    stale = session.execute(
        update(HumanTransferRequest)
        .where(
            HumanTransferRequest.status.in_(["accepted", "connecting"]),
            HumanTransferRequest.connect_deadline_at <= now,
        )
        .values(status="failed", ended_at=now, failure_reason="not_connected_in_time", updated_at=now)
        .execution_options(synchronize_session=False)
    )
    lost = _close_lost_human_calls(session, now)
    if waiting.rowcount or stale.rowcount or lost:
        session.commit()
    else:
        session.rollback()
    # LiveKit must agree with the database: anything closed above (or earlier and not cleaned yet) is
    # finished here. Throttled, never raises, and a no-op until the backend has LiveKit credentials.
    transfer_cleanup.reconcile(session, now, force=bool(waiting.rowcount or stale.rowcount or lost))


# The human conversation has no deadline, so its recovery is the employee's heartbeat: a connected
# transfer whose employee has been silent this long is closed and the call is finished. The sweep
# runs when the transfer API is used, so cleanup can be later than this (it is not a scheduler).
HUMAN_CALL_SILENCE = timedelta(seconds=60)


def _finish_call(session: Session, call_id: uuid.UUID, status: str, end_reason: str, now: datetime) -> None:
    """End the original call record once (the human conversation is over). Idempotent: a call that
    is already finished is left alone."""

    call = session.get(CallRecord, call_id)
    if call is None or call.status in ("completed", "disconnected", "failed"):
        return
    started = _utc(call.started_at)
    began = _utc(call.connected_at) if call.connected_at else started
    if not started <= began <= now:
        began = started
    call.ended_at = max(now, started)
    call.duration_seconds = int((call.ended_at - began).total_seconds())
    call.status = status
    call.end_reason = end_reason


def _close_lost_human_calls(session: Session, now: datetime) -> int:
    """Connected transfers whose employee went silent. The rows are locked with SKIP LOCKED: one that a
    request is finishing right now is left to that request, so this can never overwrite a transfer that was
    just completed. Lock order everywhere is transfer row, then call row."""

    cutoff = now - HUMAN_CALL_SILENCE
    rows = session.execute(
        select(HumanTransferRequest, EmployeePresence.last_seen_at)
        .outerjoin(EmployeePresence, EmployeePresence.user_id == HumanTransferRequest.assigned_employee_id)
        .where(HumanTransferRequest.status == "connected")
        .with_for_update(of=HumanTransferRequest, skip_locked=True)
    ).all()
    closed = 0
    for transfer, last_seen in rows:
        if transfer.status != "connected":
            continue
        if last_seen is None or _utc(last_seen) < cutoff:
            transfer.status, transfer.ended_at, transfer.failure_reason = "failed", now, "employee_lost"
            _finish_call(session, transfer.call_id, "disconnected", "unknown", now)
            closed += 1
    return closed


def close_for_call(session: Session, call_id: uuid.UUID, now: datetime | None = None) -> None:
    """The call itself ended: a request still waiting or being connected can no longer happen.
    (A connected human conversation is finished by complete(), never from here.) The caller commits."""

    now = now or utcnow()
    session.execute(
        update(HumanTransferRequest)
        .where(
            HumanTransferRequest.call_id == call_id,
            HumanTransferRequest.status.in_(["waiting", "accepted", "connecting"]),
        )
        .values(status="cancelled", ended_at=now, failure_reason="call_ended", updated_at=now)
        .execution_options(synchronize_session=False)
    )


def lock_active_transfers(session: Session, call_id: uuid.UUID) -> list[HumanTransferRequest]:
    """Lock every transfer of this call that is in progress, so a finishing update from the AI side is
    decided one way or the other against `mark_connected` (it waits for the lock). All of them are locked,
    not only connected ones: a transfer that is "connecting" right now may be becoming "connected". Take
    this BEFORE anything on the call row is changed, so the lock order stays transfer, then call."""

    return list(
        session.scalars(
            select(HumanTransferRequest)
            .where(
                HumanTransferRequest.call_id == call_id,
                HumanTransferRequest.status.in_(["waiting", *ASSIGNED]),
            )
            .order_by(HumanTransferRequest.id)
            .with_for_update()
        )
    )


# ---- requesting -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RequestOutcome:
    transfer: HumanTransferRequest
    result: str  # requested | already_requested | no_employee_available | outside_support_hours
    created: bool


def _by_key(session: Session, key: uuid.UUID) -> HumanTransferRequest | None:
    return session.scalar(
        select(HumanTransferRequest).where(HumanTransferRequest.idempotency_key == key)
    )


def _result_of(transfer: HumanTransferRequest) -> str:
    if transfer.status == "unavailable":
        return (
            "outside_support_hours"
            if transfer.failure_reason == "outside_support_hours"
            else "no_employee_available"
        )
    return "already_requested"


def request_transfer(
    session: Session,
    *,
    call_id: uuid.UUID,
    reason: str,
    handoff_summary: str | None,
    idempotency_key: uuid.UUID,
    now: datetime | None = None,
) -> RequestOutcome:
    """Trusted agent only. Safe to repeat: the same key is the same request; a call never has two
    active transfers."""

    now = now or utcnow()
    sweep(session, now)

    existing = _by_key(session, idempotency_key)
    if existing is not None:
        if existing.call_id != call_id:
            raise ApiError(409, "idempotency_conflict", "That request key belongs to another call.")
        return RequestOutcome(existing, _result_of(existing), created=False)

    call = session.get(CallRecord, call_id)
    if call is None:
        raise ApiError(404, "call_not_found", "That call was not found.")
    if call.status != "in_progress":
        raise ApiError(409, "call_not_active", "Only a call in progress can be transferred.")

    active = session.scalar(
        select(HumanTransferRequest).where(
            HumanTransferRequest.call_id == call_id,
            HumanTransferRequest.status.in_(["waiting", *ASSIGNED]),
        )
    )
    if active is not None:
        return RequestOutcome(active, "already_requested", created=False)

    if not support_open(now):
        status, failure, result = "unavailable", "outside_support_hours", "outside_support_hours"
    elif not eligible_employee_ids(session, now):
        status, failure, result = "unavailable", "no_employee_available", "no_employee_available"
    else:
        status, failure, result = "waiting", None, "requested"

    transfer = HumanTransferRequest(
        idempotency_key=idempotency_key,
        call_id=call_id,
        reason=reason,
        handoff_summary=handoff_summary or None,
        status=status,
        requested_at=now,
        expires_at=now + timedelta(seconds=settings.transfer_waiting_timeout_seconds),
        ended_at=now if status == "unavailable" else None,
        failure_reason=failure,
    )
    session.add(transfer)
    try:
        session.commit()
    except IntegrityError:
        # The same call or key was requested at the same moment: return the one that won.
        session.rollback()
        winner = _by_key(session, idempotency_key) or session.scalar(
            select(HumanTransferRequest).where(
                HumanTransferRequest.call_id == call_id,
                HumanTransferRequest.status.in_(["waiting", *ASSIGNED]),
            )
        )
        if winner is None:
            raise ApiError(503, "busy", "Please try again.") from None
        return RequestOutcome(winner, _result_of(winner), created=False)

    return RequestOutcome(transfer, result, created=True)


# ---- what an employee sees -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class TransferInfo:
    transfer: HumanTransferRequest
    call_reference: str
    caller_name: str | None
    language: str | None
    interested_service: str | None


def describe(session: Session, transfers: list[HumanTransferRequest]) -> list[TransferInfo]:
    """The incoming-call details. Only what an employee needs to decide: the call reference, the saved
    customer's name when a profile is linked (otherwise none, shown as Anonymous), language, service.
    Never a phone number, an email address or the signed-in account."""

    calls = {
        c.id: c
        for c in session.scalars(
            select(CallRecord).where(CallRecord.id.in_({t.call_id for t in transfers}))
        )
    } if transfers else {}
    names = {
        i: n
        for i, n in session.execute(
            select(Customer.id, Customer.full_name).where(
                Customer.id.in_({c.customer_id for c in calls.values() if c.customer_id})
            )
        )
    } if calls else {}
    services = {
        i: s
        for i, s in session.execute(
            select(Lead.id, Lead.interested_service).where(
                Lead.id.in_({c.lead_id for c in calls.values() if c.lead_id})
            )
        )
    } if calls else {}

    infos = []
    for transfer in transfers:
        call = calls[transfer.call_id]
        infos.append(
            TransferInfo(
                transfer=transfer,
                call_reference=f"CALL-{call.call_number:06d}",
                caller_name=names.get(call.customer_id),
                language=call.language,
                interested_service=services.get(call.lead_id) or call.interested_service,
            )
        )
    return infos


@dataclass(frozen=True)
class Pending:
    presence: PresenceView
    incoming: list[TransferInfo]
    active: TransferInfo | None


def pending_for(session: Session, employee_id: uuid.UUID, now: datetime | None = None) -> Pending:
    """Requests this employee may accept now, plus their own active assignment. Read-only apart from
    closing expired requests."""

    now = now or utcnow()
    require_employee(session, employee_id)
    sweep(session, now)

    presence = presence_for(session, employee_id, now)
    assignment = _assignment(session, employee_id)
    incoming: list[HumanTransferRequest] = []
    if presence.status == "available":
        declined = select(HumanTransferDecline.transfer_id).where(
            HumanTransferDecline.employee_id == employee_id
        )
        incoming = list(
            session.scalars(
                select(HumanTransferRequest)
                .where(
                    HumanTransferRequest.status == "waiting",
                    HumanTransferRequest.expires_at > now,
                    HumanTransferRequest.id.not_in(declined),
                )
                .order_by(HumanTransferRequest.requested_at)
            )
        )

    infos = describe(session, incoming + ([assignment] if assignment else []))
    active = infos[-1] if assignment else None
    return Pending(presence, infos[: len(incoming)], active)


def get_for_employee(session: Session, transfer_id: uuid.UUID, employee_id: uuid.UUID, now: datetime | None = None) -> TransferInfo:
    now = now or utcnow()
    require_employee(session, employee_id)
    sweep(session, now)
    transfer = session.get(HumanTransferRequest, transfer_id)
    visible = transfer is not None and (
        transfer.assigned_employee_id == employee_id
        or (transfer.status == "waiting" and _utc(transfer.expires_at) > now)
    )
    if not visible:
        raise ApiError(404, "transfer_not_found", "That transfer request was not found.")
    return describe(session, [transfer])[0]


def get_for_agent(session: Session, transfer_id: uuid.UUID, call_id: uuid.UUID, now: datetime | None = None) -> TransferInfo:
    sweep(session, now or utcnow())
    transfer = session.get(HumanTransferRequest, transfer_id)
    if transfer is None or transfer.call_id != call_id:
        raise ApiError(404, "transfer_not_found", "That transfer request was not found.")
    return describe(session, [transfer])[0]


# ---- accepting, declining, cancelling --------------------------------------------------------------------------


def _locked(session: Session, transfer_id: uuid.UUID) -> HumanTransferRequest:
    """The transfer row, locked until this transaction ends (SELECT ... FOR UPDATE on PostgreSQL)."""

    transfer = session.scalar(
        select(HumanTransferRequest)
        .where(HumanTransferRequest.id == transfer_id)
        .with_for_update()
    )
    if transfer is None:
        session.rollback()
        raise ApiError(404, "transfer_not_found", "That transfer request was not found.")
    return transfer


def _closed_error(transfer: HumanTransferRequest) -> ApiError:
    if transfer.status == "cancelled":
        return ApiError(409, "request_cancelled", "The customer is no longer waiting.")
    if transfer.status in ("timed_out", "unavailable"):
        return ApiError(409, "request_expired", "This request has expired.")
    return ApiError(409, "request_closed", "This request is no longer available.")


@dataclass(frozen=True)
class AcceptOutcome:
    info: TransferInfo
    result: str  # accepted | already_accepted


def accept(session: Session, transfer_id: uuid.UUID, employee_id: uuid.UUID, now: datetime | None = None) -> AcceptOutcome:
    """One employee takes the request. Everything is decided inside one transaction on the locked row."""

    now = now or utcnow()
    require_employee(session, employee_id)
    sweep(session, now)

    transfer = _locked(session, transfer_id)

    if transfer.status in ASSIGNED:
        if transfer.assigned_employee_id == employee_id:  # a repeated Accept
            session.rollback()
            return AcceptOutcome(describe(session, [transfer])[0], "already_accepted")
        session.rollback()
        raise ApiError(409, "already_assigned", "This call has already been accepted by another team member.")

    if transfer.status != "waiting":
        session.rollback()
        raise _closed_error(transfer)

    if _utc(transfer.expires_at) <= now:
        transfer.status, transfer.ended_at, transfer.failure_reason = "timed_out", now, "no_answer"
        session.commit()
        raise ApiError(409, "request_expired", "This request has expired.")

    presence = presence_for(session, employee_id, now)
    if presence.status == "busy":
        session.rollback()
        raise ApiError(409, "employee_busy", "You already have an accepted call.")
    if presence.status != "available":
        session.rollback()
        raise ApiError(409, "employee_unavailable", "Set yourself Available to accept calls.")

    try:
        claimed = session.execute(
            update(HumanTransferRequest)
            .where(
                HumanTransferRequest.id == transfer_id,
                HumanTransferRequest.status == "waiting",
                HumanTransferRequest.expires_at > now,
            )
            .values(
                status="accepted",
                assigned_employee_id=employee_id,
                accepted_at=now,
                connect_deadline_at=now + timedelta(seconds=settings.transfer_connect_deadline_seconds),
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        if claimed.rowcount != 1:
            session.rollback()
            raise ApiError(409, "already_assigned", "This call is no longer available.")
        session.commit()
    except IntegrityError:
        # The database refused a second active assignment for this employee (it is checked when
        # the row is written, so this can surface on the UPDATE or on the commit).
        session.rollback()
        raise ApiError(409, "employee_busy", "You already have an accepted call.") from None

    session.refresh(transfer)
    return AcceptOutcome(describe(session, [transfer])[0], "accepted")


@dataclass(frozen=True)
class DeclineOutcome:
    result: str  # declined | closed_all_declined
    transfer_id: uuid.UUID


def decline(session: Session, transfer_id: uuid.UUID, employee_id: uuid.UUID, now: datetime | None = None) -> DeclineOutcome:
    """Hide the request from this employee only. If nobody who could still accept is left, close it
    now instead of making the customer wait out the full timeout."""

    now = now or utcnow()
    require_employee(session, employee_id)
    sweep(session, now)

    transfer = session.get(HumanTransferRequest, transfer_id)
    if transfer is None:
        raise ApiError(404, "transfer_not_found", "That transfer request was not found.")
    if transfer.status != "waiting":
        if transfer.status in ASSIGNED and transfer.assigned_employee_id == employee_id:
            raise ApiError(409, "already_accepted", "You have already accepted this call.")
        raise _closed_error(transfer) if transfer.status != "accepted" else ApiError(
            409, "already_assigned", "This call has already been accepted by another team member."
        )

    if session.get(HumanTransferDecline, (transfer_id, employee_id)) is None:
        session.add(HumanTransferDecline(transfer_id=transfer_id, employee_id=employee_id))
        try:
            session.commit()
        except IntegrityError:  # the same decline twice at once: it is already recorded
            session.rollback()

    # Re-check who can still accept, on the locked row, in one transaction.
    transfer = _locked(session, transfer_id)
    result = "declined"
    if transfer.status == "waiting":
        declined = set(
            session.scalars(
                select(HumanTransferDecline.employee_id).where(
                    HumanTransferDecline.transfer_id == transfer_id
                )
            )
        )
        if not (eligible_employee_ids(session, now) - declined):
            transfer.status, transfer.ended_at = "unavailable", now
            transfer.failure_reason = "all_declined"
            result = "closed_all_declined"
    session.commit()
    return DeclineOutcome(result, transfer_id)


@dataclass(frozen=True)
class CancelOutcome:
    transfer: HumanTransferRequest
    result: str  # cancelled | already_cancelled


def cancel(session: Session, transfer_id: uuid.UUID, call_id: uuid.UUID, now: datetime | None = None) -> CancelOutcome:
    """Trusted agent only: the customer no longer wants a person (or left). A waiting or accepted but
    not yet connected request is closed, which also frees an employee who had accepted it."""

    now = now or utcnow()
    sweep(session, now)
    transfer = _locked(session, transfer_id)
    if transfer.call_id != call_id:
        session.rollback()
        raise ApiError(404, "transfer_not_found", "That transfer request was not found.")

    if transfer.status == "cancelled":
        session.rollback()
        return CancelOutcome(transfer, "already_cancelled")
    if transfer.status not in ("waiting", "accepted", "connecting"):
        session.rollback()
        raise ApiError(409, "not_cancellable", "This transfer can no longer be cancelled.", status=transfer.status)

    transfer.status, transfer.ended_at, transfer.failure_reason = "cancelled", now, "cancelled_by_caller"
    session.commit()
    transfer_cleanup.reconcile(session, now, force=True)
    return CancelOutcome(transfer, "cancelled")


# ---- joining the customer's room, being connected, ending (phase 2) ---------------------------------------------


def _assigned_locked(session: Session, transfer_id: uuid.UUID, employee_id: uuid.UUID) -> HumanTransferRequest:
    transfer = _locked(session, transfer_id)
    if transfer.assigned_employee_id != employee_id:
        session.rollback()
        if transfer.status == "waiting" or transfer.assigned_employee_id is None:
            raise _closed_error(transfer) if transfer.status != "waiting" else ApiError(
                409, "not_accepted", "Accept the call first."
            )
        raise ApiError(403, "not_assigned", "This call is assigned to another team member.")
    return transfer


@dataclass(frozen=True)
class JoinInfo:
    transfer: HumanTransferRequest
    room: str  # the customer's existing LiveKit room (the call record's trusted session id)
    seconds_left: int  # how long a token for this join may live


def join(session: Session, transfer_id: uuid.UUID, employee_id: uuid.UUID, now: datetime | None = None) -> JoinInfo:
    """The assigned employee may enter the customer's room. Allowed only while the request is accepted
    or connecting, before its deadline, and while the original call is still running. Safe to repeat
    (a page reload re-joins); never after cancellation, expiry or someone else's assignment."""

    now = now or utcnow()
    require_employee(session, employee_id)
    sweep(session, now)
    transfer = _assigned_locked(session, transfer_id, employee_id)

    if transfer.status not in ("accepted", "connecting"):
        session.rollback()
        raise _closed_error(transfer) if transfer.status != "connected" else ApiError(
            409, "already_connected", "You are already connected to this call."
        )
    deadline = _utc(transfer.connect_deadline_at) if transfer.connect_deadline_at else now
    if deadline <= now:
        session.rollback()
        raise ApiError(409, "request_expired", "This request has expired.")
    call = session.get(CallRecord, transfer.call_id)
    if call is None or call.status != "in_progress":
        session.rollback()
        raise ApiError(409, "call_not_active", "The customer has already left.")

    transfer.status = "connecting"
    session.commit()
    return JoinInfo(transfer, call.session_id, max(1, int((deadline - now).total_seconds())))


def mark_connected(session: Session, transfer_id: uuid.UUID, employee_id: uuid.UUID, now: datetime | None = None) -> HumanTransferRequest:
    """Called by the website server AFTER it verified the employee in the LiveKit room (identity,
    active connection, published microphone, customer present). Idempotent."""

    now = now or utcnow()
    require_employee(session, employee_id)
    sweep(session, now)
    transfer = _assigned_locked(session, transfer_id, employee_id)

    if transfer.status == "connected":
        session.rollback()
        return transfer
    if transfer.status != "connecting":
        session.rollback()
        raise _closed_error(transfer) if transfer.status != "accepted" else ApiError(
            409, "not_joined", "Join the call first."
        )
    call = session.get(CallRecord, transfer.call_id)
    if call is None or call.status != "in_progress":
        session.rollback()
        raise ApiError(409, "call_not_active", "The customer has already left.")

    transfer.status, transfer.connected_at, transfer.connect_deadline_at = "connected", now, None
    session.commit()
    return transfer


def complete(session: Session, transfer_id: uuid.UUID, employee_id: uuid.UUID, reason: str, now: datetime | None = None) -> tuple[HumanTransferRequest, str]:
    """The human conversation is over: the employee ended it (employee_ended) or saw the customer leave
    (customer_left). Finishes the transfer and, once, the ORIGINAL call record. A request that was only
    accepted or joining closes as failed and leaves the call to the AI. Repeats are harmless."""

    now = now or utcnow()
    require_employee(session, employee_id)
    sweep(session, now)
    transfer = _assigned_locked(session, transfer_id, employee_id)

    if transfer.status in ("completed", "failed", "cancelled", "timed_out", "unavailable"):
        session.rollback()
        return transfer, "already_closed"

    if transfer.status == "connected":
        transfer.status, transfer.ended_at = "completed", now
        if reason == "customer_left":
            _finish_call(session, transfer.call_id, "disconnected", "participant_disconnected", now)
        else:
            _finish_call(session, transfer.call_id, "completed", "unknown", now)
        result = "completed"
    else:  # accepted or connecting: the employee never reached the customer
        transfer.status, transfer.ended_at, transfer.failure_reason = "failed", now, "employee_left"
        result = "released"
    session.commit()
    transfer_cleanup.reconcile(session, now, force=True)
    return transfer, result


# ---- the employee's resolution note (phase 3) --------------------------------------------------------------------


def save_resolution(
    session: Session,
    transfer_id: uuid.UUID,
    employee_id: uuid.UUID,
    status: str,
    summary: str | None,
    next_action: str | None,
    now: datetime | None = None,
) -> HumanTransferRequest:
    """The ASSIGNED employee records how the human conversation went. Human-authored and separate from the
    AI summary and the call's business outcome. Optional, repeatable (the same row is updated, never
    duplicated), allowed after the call has ended, and it touches nothing but the resolution columns: the
    call, the transfer's status and the call outcome stay exactly as they were."""

    now = now or utcnow()
    require_employee(session, employee_id)
    transfer = _locked(session, transfer_id)
    if transfer.assigned_employee_id != employee_id:
        session.rollback()
        raise ApiError(403, "not_assigned", "Only the team member who took this call can save its notes.")
    if transfer.connected_at is None:
        session.rollback()
        raise ApiError(409, "no_human_call", "Notes can only be added after a human conversation took place.")

    transfer.resolution_status = status
    transfer.resolution_summary = (summary or "").strip() or None
    transfer.resolution_next_action = (next_action or "").strip() or None
    transfer.resolution_by, transfer.resolution_at = employee_id, now
    session.commit()
    return transfer
