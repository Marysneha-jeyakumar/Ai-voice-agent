"""Call history: /api/calls (start, update, list, read). For the voice agent and, later, the
employee dashboard's server side. Every route needs the X-Agent-API-Key, reads included,
because call records describe customers. The key must never reach a browser.

Rules the backend enforces itself, whatever the caller sends:
  * session_id identifies a call (the LiveKit room name): starting it twice returns the same
    record. The website creates it as "connecting" when it accepts the call; the agent's own
    start moves that same record to "in_progress" and never creates a second one.
  * customer, lead and appointment links are validated, set once and never changed.
  * Once a call is finished (completed, disconnected or failed) its status, end time and
    duration never change, and a completed summary is never overwritten, so repeated
    "finalize" requests are harmless. A call stuck in "connecting" is closed as failed when
    the history is read (see expire_stale_connections); no end time is invented for it.
  * The outcome can never contradict the database: a call linked to a confirmed
    appointment is "demo_booked", and "demo_booked" is refused without one.
"""

import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import call_timeline, transfers
from app.db.models import (
    Appointment,
    CallRecord,
    Customer,
    HumanTransferRequest,
    Lead,
    User,
)
from app.db.session import get_session
from app.errors import ApiError
from app.routers.leads import SafeValidationRoute
from app.security import require_agent_api_key

logger = logging.getLogger("taskforce-ai-backend")

router = APIRouter(
    prefix="/api/calls",
    tags=["calls"],
    route_class=SafeValidationRoute,
    dependencies=[Depends(require_agent_api_key)],
)

Language = Literal["en", "ta", "si"]
Status = Literal["connecting", "in_progress", "completed", "disconnected", "failed"]
EndReason = Literal[
    "user_ended",
    "participant_disconnected",
    "network_error",
    "connection_failed",
    "agent_unavailable",
    "inactivity_timeout",
    "maximum_duration",
    "agent_error",
    "unknown",
]
SummaryStatus = Literal["pending", "completed", "failed", "skipped"]
Outcome = Literal[
    "no_conversation",
    "general_enquiry",
    "service_interest",
    "demo_requested",
    "demo_booked",
    "follow_up_required",
    "no_action",
    "unknown",
]
Sentiment = Literal["positive", "neutral", "negative", "unknown"]
Service = Literal[
    "ai_voice_agents",
    "ai_booking_agents",
    "ai_workflow_agents",
    "ai_document_processing",
    "business_intelligence",
    "custom_ai_software",
    "not_sure",
]
FINISHED = ("completed", "disconnected", "failed")
# The website's join token lasts 2 minutes, so a call still "connecting" after this never joined.
STALE_CONNECTING = timedelta(minutes=5)
NEVER_CONNECTED_SUMMARY = "Voice session failed to connect. No conversation occurred."
CALL_REFERENCE = re.compile(r"^(?:CALL-?)?0*(\d+)$", re.IGNORECASE)


def call_reference(number: int) -> str:
    return f"CALL-{number:06d}"


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    session_id: str = Field(min_length=1, max_length=128, pattern=r"^[\w.:\-]+$")
    started_at: datetime | None = None
    language: Language | None = None
    # The signed-in website user (taken from the server-signed LiveKit token).
    user_id: uuid.UUID | None = None
    # The website creates the record as "connecting"; the voice agent starts it "in_progress".
    status: Literal["connecting", "in_progress"] = "in_progress"


class UpdateRequest(BaseModel):
    """Only these fields can change. Identifiers and the session id cannot."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    language: Language | None = None
    customer_id: uuid.UUID | None = None
    lead_id: uuid.UUID | None = None
    appointment_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    status: Status | None = None
    ended_at: datetime | None = None
    end_reason: EndReason | None = None
    user_turn_count: int | None = Field(default=None, ge=0, le=10_000)
    call_purpose: str | None = Field(default=None, max_length=300)
    summary: str | None = Field(default=None, max_length=4000)
    key_points: list[Annotated[str, Field(max_length=300)]] | None = Field(
        default=None, max_length=10
    )
    interested_service: Service | None = None
    sentiment: Sentiment | None = None
    outcome: Outcome | None = None
    follow_up_required: bool | None = None
    next_action: str | None = Field(default=None, max_length=500)
    summary_status: SummaryStatus | None = None

    @field_validator("call_purpose", "summary", "next_action")
    @classmethod
    def blank_is_none(cls, value: str | None) -> str | None:
        return value or None


class TransferSummary(BaseModel):
    """One human-assistance attempt on a call (human_transfer_requests is the authoritative record)."""

    transfer_id: uuid.UUID
    status: str
    reason: str
    handoff_summary: str | None
    requested_at: datetime
    accepted_at: datetime | None
    connected_at: datetime | None
    ended_at: datetime | None
    failure_reason: str | None
    assigned_employee_id: uuid.UUID | None  # for the website server's own checks; never shown as an id
    assigned_employee_name: str | None
    resolution_status: str | None
    resolution_summary: str | None
    resolution_next_action: str | None
    resolution_by_name: str | None
    resolution_at: datetime | None
    # A small operational indicator only: never LiveKit details, errors or credentials.
    cleanup_notice: str | None


class HumanDetails(BaseModel):
    attempts: list[TransferSummary]
    durations: dict[str, Any]


def cleanup_notice(transfer: HumanTransferRequest) -> str | None:
    if transfer.cleanup_status == "abandoned":
        return "Call cleanup requires technical attention."
    if transfer.cleanup_status == "pending":
        return "Call cleanup pending."
    return None


class CallOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    session_id: str
    call_number: int
    # CALL-000001: the readable reference. It names the interaction, not a person.
    call_reference: str = ""
    customer_id: uuid.UUID | None
    # For the dashboard only; filled in by the list and read routes.
    customer_name: str | None = None
    # guest: nobody was signed in. registered: a signed-in website account made the call.
    caller_type: str = "guest"
    # The signed-in account (from the trusted token), shown only to employees. This is not a
    # customer profile: a registered caller may have none.
    account_name: str | None = None
    account_email: str | None = None
    lead_id: uuid.UUID | None
    lead_status: str | None = None
    appointment_id: uuid.UUID | None
    appointment_start_at: datetime | None = None
    appointment_end_at: datetime | None = None
    appointment_timezone: str | None = None
    appointment_status: str | None = None
    meet_url: str | None = None
    started_at: datetime
    connected_at: datetime | None = None
    ended_at: datetime | None
    duration_seconds: int | None
    end_reason: str | None = None
    user_turn_count: int | None = None
    # None = not known (calls from before this was tracked).
    customer_spoke: bool | None = None
    language: str | None
    call_purpose: str | None
    summary: str | None
    key_points: list[str] | None
    interested_service: str | None
    sentiment: str | None
    outcome: str | None
    follow_up_required: bool
    next_action: str | None
    status: str
    summary_status: str
    # AI only, or AI + Human: only an actual human connection counts, never a request that failed.
    handling_type: str = "ai_only"
    human_requested: bool = False
    human: HumanDetails | None = None  # the single-call view only
    created_at: datetime
    updated_at: datetime

    @field_validator(
        "started_at",
        "connected_at",
        "ended_at",
        "created_at",
        "updated_at",
        "appointment_start_at",
        "appointment_end_at",
    )
    @classmethod
    def aware(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _utc(value)


class CallResponse(BaseModel):
    success: bool = True
    call: CallOut


class CallListResponse(BaseModel):
    success: bool = True
    total: int
    limit: int
    offset: int
    items: list[CallOut]


# ---- start -----------------------------------------------------------------------------------


@router.post("/start", response_model=CallResponse, status_code=201)
def start_call(
    body: StartRequest,
    response: Response,
    session: Annotated[Session, Depends(get_session)],
) -> CallResponse:
    """Create the record for a call, or return the one that already exists (200).

    Starting "in_progress" (the voice agent joined) on a record that is still "connecting"
    moves that same record forward and notes the connection time. Nothing else ever moves a
    call backwards, so a late or repeated start cannot undo a finished call."""

    call = session.scalar(
        select(CallRecord).where(CallRecord.session_id == body.session_id)
    )
    if call is None:
        if body.user_id and session.get(User, body.user_id) is None:
            raise _bad("user_id", "That user was not found.")
        now = datetime.now(UTC)
        call = CallRecord(
            session_id=body.session_id,
            started_at=_utc(body.started_at) if body.started_at else now,
            connected_at=now if body.status == "in_progress" else None,
            status=body.status,
            language=body.language,
            user_id=body.user_id,
        )
        session.add(call)
        try:
            session.commit()
        except IntegrityError:  # The same call started twice at the same moment.
            session.rollback()
            call = session.scalar(
                select(CallRecord).where(CallRecord.session_id == body.session_id)
            )
            if call is None:
                raise ApiError(503, "busy", "Please try again.") from None
            response.status_code = 200
            _connect_if_waiting(session, call, body)
    else:
        response.status_code = 200
        _connect_if_waiting(session, call, body)

    return CallResponse(call=_out(session, [call])[0])


def _connect_if_waiting(session: Session, call: CallRecord, body: StartRequest) -> None:
    """The agent joined a call the website had accepted: connecting -> in_progress, once."""

    if body.status == "in_progress" and call.status == "connecting":
        call.status = "in_progress"
        call.connected_at = datetime.now(UTC)
        if body.language and call.language is None:
            call.language = body.language
        session.commit()


# ---- update ----------------------------------------------------------------------------------


def _out(session: Session, calls: list[CallRecord], *, detail: bool = False) -> list[CallOut]:
    """The API shape. Related records are looked up in bulk and are all optional, so a call with
    no customer, lead, appointment or account (an anonymous or failed call) is returned as is."""

    def lookup(model, ids, *columns):
        ids = {i for i in ids if i}
        if not ids:
            return {}
        rows = session.execute(select(model.id, *columns).where(model.id.in_(ids))).all()
        return {row[0]: row[1:] for row in rows}

    customers = lookup(Customer, (c.customer_id for c in calls), Customer.full_name)
    users = lookup(User, (c.user_id for c in calls), User.name, User.email)
    leads = lookup(Lead, (c.lead_id for c in calls), Lead.status)
    appointments = lookup(
        Appointment,
        (c.appointment_id for c in calls),
        Appointment.start_at,
        Appointment.end_at,
        Appointment.timezone,
        Appointment.status,
        Appointment.meet_url,
    )

    transfers_by_call: dict[uuid.UUID, list[HumanTransferRequest]] = {}
    if calls:
        for transfer in session.scalars(
            select(HumanTransferRequest)
            .where(HumanTransferRequest.call_id.in_([c.id for c in calls]))
            .order_by(HumanTransferRequest.requested_at)
        ):
            transfers_by_call.setdefault(transfer.call_id, []).append(transfer)
    people = lookup(
        User,
        {t.assigned_employee_id for ts in transfers_by_call.values() for t in ts}
        | {t.resolution_by for ts in transfers_by_call.values() for t in ts},
        User.name,
        User.email,
    ) if detail and transfers_by_call else {}

    def who(user_id):
        name, email = people.get(user_id, (None, None))
        return name or email

    outputs = []
    for call in calls:
        item = CallOut.model_validate(call)
        attempts = transfers_by_call.get(call.id, [])
        item.human_requested = bool(attempts)
        item.handling_type = "ai_human" if call_timeline.human_connection(attempts) else "ai_only"
        if detail:
            item.human = HumanDetails(
                attempts=[
                    TransferSummary(
                        transfer_id=t.id,
                        status=t.status,
                        reason=t.reason,
                        handoff_summary=t.handoff_summary,
                        requested_at=_utc(t.requested_at),
                        accepted_at=_utc(t.accepted_at) if t.accepted_at else None,
                        connected_at=_utc(t.connected_at) if t.connected_at else None,
                        ended_at=_utc(t.ended_at) if t.ended_at else None,
                        failure_reason=t.failure_reason,
                        assigned_employee_id=t.assigned_employee_id,
                        assigned_employee_name=who(t.assigned_employee_id),
                        resolution_status=t.resolution_status,
                        resolution_summary=t.resolution_summary,
                        resolution_next_action=t.resolution_next_action,
                        resolution_by_name=who(t.resolution_by),
                        resolution_at=_utc(t.resolution_at) if t.resolution_at else None,
                        cleanup_notice=cleanup_notice(t),
                    )
                    for t in attempts
                ],
                durations=call_timeline.durations(call, attempts),
            ) if attempts else None
        item.call_reference = call_reference(call.call_number)
        item.caller_type = "registered" if call.user_id else "guest"
        item.customer_spoke = (
            None if call.user_turn_count is None else call.user_turn_count > 0
        )
        if call.customer_id in customers:
            item.customer_name = customers[call.customer_id][0]
        if call.user_id in users:
            item.account_name, item.account_email = users[call.user_id]
        if call.lead_id in leads:
            item.lead_status = leads[call.lead_id][0]
        if call.appointment_id in appointments:
            (
                item.appointment_start_at,
                item.appointment_end_at,
                item.appointment_timezone,
                item.appointment_status,
                item.meet_url,
            ) = appointments[call.appointment_id]
        outputs.append(item)
    return outputs


def expire_stale_connections(session: Session) -> None:
    """A call the website accepted that never reached the voice agent within the join window
    is closed as failed, so "connecting" never lingers. This runs when the history is read
    (no background worker). No end time or duration is invented: nobody was ever connected."""

    cutoff = datetime.now(UTC) - STALE_CONNECTING
    result = session.execute(
        update(CallRecord)
        .where(CallRecord.status == "connecting", CallRecord.started_at < cutoff)
        .values(
            status="failed",
            end_reason="connection_failed",
            outcome="unknown",
            summary=NEVER_CONNECTED_SUMMARY,
            summary_status="skipped",
            follow_up_required=False,
            updated_at=datetime.now(UTC),
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount:
        session.commit()
    else:
        session.rollback()


def _load(session: Session, call_id: uuid.UUID) -> CallRecord:
    call = session.get(CallRecord, call_id)
    if call is None:
        raise ApiError(404, "call_not_found", "That call was not found.")
    return call


def _bad(field: str, message: str) -> ApiError:
    return ApiError(
        422,
        "validation_error",
        "Some details are not valid. See errors.",
        errors=[{"field": field, "message": message}],
    )


def _link(session: Session, call: CallRecord, data: dict[str, Any]) -> None:
    """Validate and apply customer, lead and appointment links (set once, never changed)."""

    for field, model in (
        ("customer_id", Customer),
        ("lead_id", Lead),
        ("appointment_id", Appointment),
    ):
        value = data.get(field)
        current = getattr(call, field)
        if value is None or value == current:
            continue
        if current is not None:
            raise ApiError(
                409, "link_conflict", f"{field} is already set and cannot change."
            )
        if session.get(model, value) is None:
            raise _bad(field, "That record was not found.")

    customer_id = data.get("customer_id") or call.customer_id
    lead_id = data.get("lead_id") or call.lead_id
    appointment_id = data.get("appointment_id") or call.appointment_id

    if lead_id and customer_id:
        lead = session.get(Lead, lead_id)
        if lead is not None and lead.customer_id != customer_id:
            raise _bad("lead_id", "That enquiry belongs to another customer.")
    if appointment_id:
        appointment = session.get(Appointment, appointment_id)
        if appointment is not None:
            if appointment.status != "confirmed":
                raise ApiError(
                    409,
                    "appointment_not_confirmed",
                    "Only a confirmed appointment can be linked.",
                )
            if customer_id and appointment.customer_id != customer_id:
                raise _bad(
                    "appointment_id", "That appointment belongs to another customer."
                )
            if not customer_id:  # A booked call has a customer by definition.
                data["customer_id"] = appointment.customer_id

    for field in ("customer_id", "lead_id", "appointment_id"):
        if data.get(field) is not None and getattr(call, field) is None:
            setattr(call, field, data[field])


def _outcome_from_facts(
    session: Session, call: CallRecord, wanted: str | None
) -> str | None:
    """The outcome, never contradicting what is really in the database."""

    if call.appointment_id:
        return "demo_booked"
    if wanted == "demo_booked":
        lead = session.get(Lead, call.lead_id) if call.lead_id else None
        return "demo_requested" if lead and lead.demo_requested else "general_enquiry"
    return wanted


@router.patch("/{call_id}", response_model=CallResponse)
def update_call(
    call_id: uuid.UUID,
    body: UpdateRequest,
    session: Annotated[Session, Depends(get_session)],
) -> CallResponse:
    """Checkpoint, link records, finish the call or add the summary. Safe to repeat."""

    call = _load(session, call_id)
    data = body.model_dump(exclude_unset=True, exclude_none=False)
    data = {k: v for k, v in data.items() if v is not None}

    # A finishing update first locks the call's transfers in progress (before any change to the call, so
    # the lock order is transfer then call), which settles it against a team member becoming connected.
    finishing = data.get("status") in FINISHED
    active_transfers = transfers.lock_active_transfers(session, call.id) if finishing else []

    if "language" in data and call.status == "in_progress":
        call.language = data["language"]

    if data.get("user_id") and data["user_id"] != call.user_id:
        if call.user_id is not None:
            raise ApiError(
                409, "link_conflict", "user_id is already set and cannot change."
            )
        if session.get(User, data["user_id"]) is None:
            raise _bad("user_id", "That user was not found.")
        call.user_id = data["user_id"]

    _link(session, call, data)

    finished_before = call.status in FINISHED
    new_status = data.get("status")
    # While a team member is connected the call goes on, so a finishing status from the AI side (its
    # session closing after the handoff) is ignored. The human conversation ends the call itself.
    if new_status in FINISHED and not finished_before and any(t.status == "connected" for t in active_transfers):
        data.pop("status", None)
        new_status = None
    elif new_status in FINISHED and not finished_before:
        transfers.close_for_call(session, call.id)  # a request still waiting can no longer happen
    # Only a finishing status is accepted here. "connecting" and "in_progress" are set by
    # /start, so a stale callback can never move a call backwards.
    if new_status in FINISHED and not finished_before:
        ended = _utc(data["ended_at"]) if "ended_at" in data else datetime.now(UTC)
        started = _utc(call.started_at)
        call.ended_at = max(ended, started)
        # Time spent actually connected when known, otherwise since the call began.
        began = _utc(call.connected_at) if call.connected_at else started
        if not started <= began <= call.ended_at:
            began = started
        call.duration_seconds = int((call.ended_at - began).total_seconds())
        call.status = new_status
        if data.get("end_reason"):
            call.end_reason = data["end_reason"]
    if not finished_before or call.user_turn_count is None:
        if "user_turn_count" in data:
            call.user_turn_count = data["user_turn_count"]

    summary_fields = (
        "call_purpose", "summary", "key_points", "interested_service",
        "sentiment", "follow_up_required", "next_action",
    )  # fmt: skip
    if call.summary_status != "completed":
        for field in summary_fields:
            if field in data:
                setattr(call, field, data[field])
        if "summary_status" in data:
            if data["summary_status"] == "completed" and not (
                data.get("summary") or call.summary
            ):
                raise _bad("summary", "A completed summary needs the summary text.")
            call.summary_status = data["summary_status"]
        if "outcome" in data:
            call.outcome = data["outcome"]

    wanted = call.outcome
    call.outcome = _outcome_from_facts(session, call, wanted)

    session.commit()
    if finishing and not finished_before:
        transfers.transfer_cleanup.reconcile(session, force=True)  # a request cancelled above: free the employee
    return CallResponse(call=_out(session, [call])[0])


# ---- read ------------------------------------------------------------------------------------


def _like(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
    return f"%{escaped}%"


@router.get("", response_model=CallListResponse)
def list_calls(
    session: Annotated[Session, Depends(get_session)],
    status: Status | None = None,
    outcome: Outcome | None = None,
    language: Language | None = None,
    follow_up_required: bool | None = None,
    caller_type: Literal["guest", "registered"] | None = None,
    # A call reference (CALL-000012 or 12) or part of a customer or account name.
    search: Annotated[str | None, Query(max_length=100)] = None,
    started_from: datetime | None = None,
    started_to: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> CallListResponse:
    """Every call, newest first, whether or not it has a customer, lead, appointment or
    account (nothing is joined in a way that could drop an anonymous or failed call).
    started_from / started_to are ISO times (no offset means UTC)."""

    expire_stale_connections(session)

    query = select(CallRecord)
    for column, value in (
        (CallRecord.status, status),
        (CallRecord.outcome, outcome),
        (CallRecord.language, language),
        (CallRecord.follow_up_required, follow_up_required),
    ):
        if value is not None:
            query = query.where(column == value)
    if caller_type == "guest":
        query = query.where(CallRecord.user_id.is_(None))
    elif caller_type == "registered":
        query = query.where(CallRecord.user_id.is_not(None))
    if started_from is not None:
        query = query.where(CallRecord.started_at >= _utc(started_from))
    if started_to is not None:
        query = query.where(CallRecord.started_at <= _utc(started_to))

    term = (search or "").strip()
    if term:
        like = _like(term)
        matches = [
            CallRecord.customer_id.in_(
                select(Customer.id).where(Customer.full_name.ilike(like, escape="\\"))
            ),
            CallRecord.user_id.in_(
                select(User.id).where(
                    or_(
                        User.name.ilike(like, escape="\\"),
                        User.email.ilike(like, escape="\\"),
                    )
                )
            ),
        ]
        reference = CALL_REFERENCE.match(term)
        if reference:
            matches.append(CallRecord.call_number == int(reference.group(1)))
        query = query.where(or_(*matches))

    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = session.scalars(
        query.order_by(CallRecord.started_at.desc(), CallRecord.id)
        .limit(limit)
        .offset(offset)
    ).all()

    return CallListResponse(
        total=total,
        limit=limit,
        offset=offset,
        items=_out(session, list(rows)),
    )


class CallStats(BaseModel):
    success: bool = True
    total_calls: int
    connected_calls: int
    meaningful_conversations: int
    calls_without_conversation: int
    failed_connections: int
    demo_bookings: int


@router.get("/stats", response_model=CallStats)
def call_stats(session: Annotated[Session, Depends(get_session)]) -> CallStats:
    """Simple counts over every call, from the database (declared before /{call_id})."""

    expire_stale_connections(session)

    row = session.execute(
        select(
            func.count(),
            func.count().filter(CallRecord.connected_at.is_not(None)),
            func.count().filter(CallRecord.user_turn_count > 0),
            func.count().filter(CallRecord.outcome == "no_conversation"),
            func.count().filter(
                CallRecord.status == "failed", CallRecord.connected_at.is_(None)
            ),
            func.count().filter(CallRecord.outcome == "demo_booked"),
        )
    ).one()

    return CallStats(
        total_calls=row[0],
        connected_calls=row[1],
        meaningful_conversations=row[2],
        calls_without_conversation=row[3],
        failed_connections=row[4],
        demo_bookings=row[5],
    )


@router.get("/{call_id}", response_model=CallResponse)
def get_call(
    call_id: uuid.UUID, session: Annotated[Session, Depends(get_session)]
) -> CallResponse:
    return CallResponse(call=_out(session, [_load(session, call_id)], detail=True)[0])
