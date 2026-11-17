"""Call history: /api/calls (start, update, list, read). For the voice agent and, later, the
employee dashboard's server side. Every route needs the X-Agent-API-Key, reads included,
because call records describe customers. The key must never reach a browser.

Rules the backend enforces itself, whatever the caller sends:
  * session_id identifies a call: starting it twice returns the same record.
  * customer, lead and appointment links are validated, set once and never changed.
  * Once a call is finished (status is not in_progress) its status, end time and
    duration never change, and a completed summary is never overwritten, so repeated
    "finalize" requests are harmless.
  * The outcome can never contradict the database: a call linked to a confirmed
    appointment is "demo_booked", and "demo_booked" is refused without one.
"""

import logging
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import (
    Appointment,
    CallRecord,
    Customer,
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
Status = Literal["in_progress", "completed", "disconnected", "failed"]
SummaryStatus = Literal["pending", "completed", "failed", "skipped"]
Outcome = Literal[
    "general_enquiry",
    "demo_requested",
    "demo_booked",
    "follow_up_required",
    "no_action",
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


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    session_id: str = Field(min_length=1, max_length=128, pattern=r"^[\w.:\-]+$")
    started_at: datetime | None = None
    language: Language | None = None
    # The signed-in website user (taken from the server-signed LiveKit token).
    user_id: uuid.UUID | None = None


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


class CallOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    session_id: str
    customer_id: uuid.UUID | None
    # For the dashboard only; filled in by the list and read routes.
    customer_name: str | None = None
    lead_id: uuid.UUID | None
    appointment_id: uuid.UUID | None
    started_at: datetime
    ended_at: datetime | None
    duration_seconds: int | None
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
    created_at: datetime
    updated_at: datetime

    @field_validator("started_at", "ended_at", "created_at", "updated_at")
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
    """Create the record for a call, or return the one that already exists (200)."""

    call = session.scalar(
        select(CallRecord).where(CallRecord.session_id == body.session_id)
    )
    if call is None:
        call = CallRecord(
            session_id=body.session_id,
            started_at=_utc(body.started_at) if body.started_at else datetime.now(UTC),
            language=body.language,
            user_id=body.user_id,
        )
        if body.user_id and session.get(User, body.user_id) is None:
            raise _bad("user_id", "That user was not found.")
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
    else:
        response.status_code = 200

    return CallResponse(call=_out(session, [call])[0])


# ---- update ----------------------------------------------------------------------------------


def _out(session: Session, calls: list[CallRecord]) -> list[CallOut]:
    ids = {c.customer_id for c in calls if c.customer_id}
    names = (
        dict(
            session.execute(
                select(Customer.id, Customer.full_name).where(Customer.id.in_(ids))
            ).all()
        )
        if ids
        else {}
    )
    outputs = []
    for call in calls:
        item = CallOut.model_validate(call)
        item.customer_name = names.get(call.customer_id)
        outputs.append(item)
    return outputs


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
    if new_status and new_status != "in_progress" and not finished_before:
        ended = _utc(data["ended_at"]) if "ended_at" in data else datetime.now(UTC)
        started = _utc(call.started_at)
        call.ended_at = max(ended, started)
        call.duration_seconds = int((call.ended_at - started).total_seconds())
        call.status = new_status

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
    return CallResponse(call=_out(session, [call])[0])


# ---- read ------------------------------------------------------------------------------------


@router.get("", response_model=CallListResponse)
def list_calls(
    session: Annotated[Session, Depends(get_session)],
    status: Status | None = None,
    outcome: Outcome | None = None,
    language: Language | None = None,
    follow_up_required: bool | None = None,
    started_from: datetime | None = None,
    started_to: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> CallListResponse:
    """Newest first. started_from / started_to are ISO times (no offset means UTC)."""

    query = select(CallRecord)
    for column, value in (
        (CallRecord.status, status),
        (CallRecord.outcome, outcome),
        (CallRecord.language, language),
        (CallRecord.follow_up_required, follow_up_required),
    ):
        if value is not None:
            query = query.where(column == value)
    if started_from is not None:
        query = query.where(CallRecord.started_at >= _utc(started_from))
    if started_to is not None:
        query = query.where(CallRecord.started_at <= _utc(started_to))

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


@router.get("/{call_id}", response_model=CallResponse)
def get_call(
    call_id: uuid.UUID, session: Annotated[Session, Depends(get_session)]
) -> CallResponse:
    return CallResponse(call=_out(session, [_load(session, call_id)])[0])
