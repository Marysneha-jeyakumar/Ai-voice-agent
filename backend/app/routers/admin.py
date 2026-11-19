"""Employee dashboard data: /api/admin (statistics, enquiries, appointments, status, notes).

Protected by the same X-Agent-API-Key as the other internal routes. Only the website's
SERVER may hold that key; it checks the employee's session before it ever calls these
routes. Call history is NOT here: the existing /api/calls routes are reused.

The dashboard shows one status per enquiry (lead), derived from the stored lead status and
the appointments, so the Step 4 to 8 workflows are untouched:

    stored status        confirmed appointment?   shown as
    closed               any                      Closed
    completed            any                      Completed
    follow_up_required   any                      Needs follow-up
    qualified            no                       Approved
    new / demo_requested no                       Pending
    new / demo_requested / qualified   yes        Demo booked   (never set by hand)

Appointment, call and notification statuses stay in their own tables.
"""

import logging
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session

from app.db.models import Appointment, CallRecord, Customer, HumanTransferRequest, Lead
from app.db.session import get_session
from app.errors import ApiError
from app.routers.leads import SafeValidationRoute
from app.security import require_agent_api_key

logger = logging.getLogger("taskforce-ai-backend")

router = APIRouter(
    prefix="/api/admin",
    tags=["admin"],
    route_class=SafeValidationRoute,
    dependencies=[Depends(require_agent_api_key)],
)

DisplayStatus = Literal[
    "pending", "approved", "demo_booked", "follow_up", "completed", "closed"
]
# What an employee may choose. "demo_booked" is derived from a real appointment.
SettableStatus = Literal["pending", "approved", "follow_up", "completed", "closed"]
STORED_FOR = {
    "pending": "new",
    "approved": "qualified",
    "follow_up": "follow_up_required",
    "completed": "completed",
    "closed": "closed",
}
OPEN_STATUSES = ("new", "demo_requested", "qualified")


def display_status(stored: str, has_confirmed_appointment: bool) -> str:
    if stored == "closed":
        return "closed"
    if stored == "completed":
        return "completed"
    if stored == "follow_up_required":
        return "follow_up"
    if has_confirmed_appointment:
        return "demo_booked"
    return "approved" if stored == "qualified" else "pending"


def _confirmed_appointment() -> object:
    return exists().where(
        Appointment.lead_id == Lead.id, Appointment.status == "confirmed"
    )


def _status_condition(wanted: str) -> object:
    booked = _confirmed_appointment()
    return {
        "closed": Lead.status == "closed",
        "completed": Lead.status == "completed",
        "follow_up": Lead.status == "follow_up_required",
        "demo_booked": and_(Lead.status.in_(OPEN_STATUSES), booked),
        "approved": and_(Lead.status == "qualified", ~booked),
        "pending": and_(Lead.status.in_(("new", "demo_requested")), ~booked),
    }[wanted]


# ---- output shapes ---------------------------------------------------------------------------


class LeadItem(BaseModel):
    lead_id: uuid.UUID
    customer_id: uuid.UUID
    customer_name: str
    email: str | None
    phone: str | None
    phone_confirmed: bool
    company_name: str | None
    interested_service: str | None
    status: str
    follow_up_required: bool
    has_appointment: bool
    created_at: datetime


class LeadList(BaseModel):
    success: bool = True
    total: int
    limit: int
    offset: int
    items: list[LeadItem]


class AppointmentItem(BaseModel):
    appointment_id: uuid.UUID
    customer_id: uuid.UUID
    lead_id: uuid.UUID | None
    customer_name: str
    email: str | None
    interested_service: str | None
    start_at: datetime
    end_at: datetime
    timezone: str
    status: str
    meet_url: str | None
    customer_invitation_status: str
    team_notification_status: str
    customer_email_status: str
    meeting_status: str
    meeting_marked_at: datetime | None
    # Where the Google invitation goes. Differs from `email` when the customer record holds another address.
    invitation_email: str | None


class AppointmentList(BaseModel):
    success: bool = True
    total: int
    limit: int
    offset: int
    items: list[AppointmentItem]


class HumanTransferInfo(BaseModel):
    """The latest request for a team member on this enquiry's call (the follow-up offered when nobody could
    be connected is the lead itself, linked to that call)."""

    transfer_id: uuid.UUID
    status: str
    reason: str
    requested_at: datetime
    call_reference: str


class LatestCall(BaseModel):
    call_id: uuid.UUID
    started_at: datetime
    status: str
    summary_status: str
    call_purpose: str | None
    summary: str | None
    key_points: list[str] | None
    sentiment: str | None
    outcome: str | None


class LeadDetail(LeadItem):
    preferred_language: str | None
    enquiry_type: str
    enquiry_notes: str | None
    demo_requested: bool
    follow_up_requested: bool
    employee_notes: str | None
    appointment: AppointmentItem | None
    latest_call: LatestCall | None
    human_transfer: HumanTransferInfo | None = None


class LeadDetailResponse(BaseModel):
    success: bool = True
    lead: LeadDetail


class Stats(BaseModel):
    success: bool = True
    total_customers: int
    pending_enquiries: int
    confirmed_demonstrations: int
    needs_follow_up: int
    recent_enquiries: list[LeadItem]


def _lead_item(lead: Lead, customer: Customer, booked: bool) -> LeadItem:
    return LeadItem(
        lead_id=lead.id,
        customer_id=customer.id,
        customer_name=customer.full_name,
        email=customer.email,
        phone=customer.phone,
        phone_confirmed=customer.phone_confirmed,
        company_name=customer.company_name,
        interested_service=lead.interested_service,
        status=display_status(lead.status, booked),
        follow_up_required=lead.status == "follow_up_required",
        has_appointment=booked,
        created_at=lead.created_at,
    )


def _appointment_item(
    appointment: Appointment, customer: Customer, lead: Lead | None
) -> AppointmentItem:
    return AppointmentItem(
        appointment_id=appointment.id,
        customer_id=customer.id,
        lead_id=appointment.lead_id,
        customer_name=customer.full_name,
        email=customer.email,
        interested_service=lead.interested_service if lead else None,
        start_at=appointment.start_at,
        end_at=appointment.end_at,
        timezone=appointment.timezone,
        status=appointment.status,
        meet_url=appointment.meet_url,
        customer_invitation_status=appointment.customer_invitation_status,
        team_notification_status=appointment.team_notification_status,
        customer_email_status=appointment.customer_email_status,
        meeting_status=appointment.meeting_status,
        meeting_marked_at=appointment.meeting_marked_at,
        invitation_email=(appointment.invitation_email or customer.email),
    )


def _booked_ids(session: Session, lead_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    if not lead_ids:
        return set()
    return set(
        session.scalars(
            select(Appointment.lead_id).where(
                Appointment.lead_id.in_(lead_ids), Appointment.status == "confirmed"
            )
        )
    )


def _lead_page(
    session: Session, *, search: str | None, status: str | None, limit: int, offset: int
) -> LeadList:
    query = select(Lead, Customer).join(Customer, Customer.id == Lead.customer_id)

    if status:
        query = query.where(_status_condition(status))
    if search and search.strip():
        like = f"%{search.strip().lower()}%"
        query = query.where(
            or_(
                func.lower(Customer.full_name).like(like),
                func.lower(func.coalesce(Customer.email, "")).like(like),
                func.coalesce(Customer.phone, "").like(like),
                func.lower(func.coalesce(Customer.company_name, "")).like(like),
            )
        )

    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = session.execute(
        query.order_by(Lead.created_at.desc(), Lead.id).limit(limit).offset(offset)
    ).all()
    booked = _booked_ids(session, [lead.id for lead, _ in rows])

    return LeadList(
        total=total,
        limit=limit,
        offset=offset,
        items=[
            _lead_item(lead, customer, lead.id in booked) for lead, customer in rows
        ],
    )


# ---- routes ----------------------------------------------------------------------------------


@router.get("/stats", response_model=Stats)
def stats(session: Annotated[Session, Depends(get_session)]) -> Stats:
    return Stats(
        total_customers=session.scalar(select(func.count()).select_from(Customer)) or 0,
        pending_enquiries=session.scalar(
            select(func.count()).select_from(Lead).where(_status_condition("pending"))
        )
        or 0,
        confirmed_demonstrations=session.scalar(
            select(func.count())
            .select_from(Appointment)
            .where(Appointment.status == "confirmed")
        )
        or 0,
        needs_follow_up=session.scalar(
            select(func.count())
            .select_from(Lead)
            .where(Lead.status == "follow_up_required")
        )
        or 0,
        recent_enquiries=_lead_page(
            session, search=None, status=None, limit=5, offset=0
        ).items,
    )


@router.get("/leads", response_model=LeadList)
def list_leads(
    session: Annotated[Session, Depends(get_session)],
    search: Annotated[str | None, Query(max_length=100)] = None,
    status: DisplayStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> LeadList:
    """Enquiries with their customer, newest first. One row per enquiry."""

    return _lead_page(session, search=search, status=status, limit=limit, offset=offset)


@router.get("/leads/{lead_id}", response_model=LeadDetailResponse)
def lead_detail(
    lead_id: uuid.UUID, session: Annotated[Session, Depends(get_session)]
) -> LeadDetailResponse:
    return LeadDetailResponse(lead=_detail(session, lead_id))


def _detail(session: Session, lead_id: uuid.UUID) -> LeadDetail:
    lead = session.get(Lead, lead_id)
    if lead is None:
        raise ApiError(404, "lead_not_found", "That enquiry was not found.")
    customer = session.get(Customer, lead.customer_id)
    assert customer is not None

    appointments = session.scalars(
        select(Appointment)
        .where(Appointment.lead_id == lead.id)
        .order_by(
            (Appointment.status == "confirmed").desc(), Appointment.start_at.desc()
        )
    ).all()
    appointment = appointments[0] if appointments else None
    booked = any(a.status == "confirmed" for a in appointments)

    call = session.scalar(
        select(CallRecord)
        .where(CallRecord.lead_id == lead.id)
        .order_by(CallRecord.started_at.desc())
        .limit(1)
    )

    transfer = (
        session.scalar(
            select(HumanTransferRequest)
            .where(HumanTransferRequest.call_id == call.id)
            .order_by(HumanTransferRequest.requested_at.desc())
            .limit(1)
        )
        if call
        else None
    )

    base = _lead_item(lead, customer, booked)
    return LeadDetail(
        **base.model_dump(),
        preferred_language=customer.preferred_language,
        enquiry_type=lead.enquiry_type,
        enquiry_notes=lead.enquiry_notes,
        demo_requested=lead.demo_requested,
        follow_up_requested=lead.follow_up_requested,
        employee_notes=lead.employee_notes,
        appointment=_appointment_item(appointment, customer, lead)
        if appointment
        else None,
        human_transfer=(
            HumanTransferInfo(
                transfer_id=transfer.id,
                status=transfer.status,
                reason=transfer.reason,
                requested_at=transfer.requested_at,
                call_reference=f"CALL-{call.call_number:06d}",
            )
            if transfer and call
            else None
        ),
        latest_call=(
            LatestCall(
                call_id=call.id,
                started_at=call.started_at,
                status=call.status,
                summary_status=call.summary_status,
                call_purpose=call.call_purpose,
                summary=call.summary,
                key_points=call.key_points,
                sentiment=call.sentiment,
                outcome=call.outcome,
            )
            if call
            else None
        ),
    )


class LeadUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    status: SettableStatus | None = None
    # Only the employee's own note. null or "" clears it.
    employee_notes: str | None = Field(default=None, max_length=2000)

    @field_validator("employee_notes")
    @classmethod
    def blank_clears(cls, value: str | None) -> str | None:
        return value or None


@router.patch("/leads/{lead_id}", response_model=LeadDetailResponse)
def update_lead(
    lead_id: uuid.UUID,
    body: LeadUpdate,
    session: Annotated[Session, Depends(get_session)],
) -> LeadDetailResponse:
    """Change ONE enquiry's status and/or its employee note."""

    fields = body.model_fields_set
    if not fields & {"status", "employee_notes"} or (
        "status" in fields and body.status is None and "employee_notes" not in fields
    ):
        raise ApiError(
            422,
            "validation_error",
            "Send a status or employee_notes.",
            errors=[{"field": "request", "message": "Nothing to update."}],
        )

    lead = session.get(Lead, lead_id)
    if lead is None:
        raise ApiError(404, "lead_not_found", "That enquiry was not found.")

    if body.status is not None:
        lead.status = STORED_FOR[body.status]
    if "employee_notes" in fields:
        lead.employee_notes = body.employee_notes
    session.commit()
    logger.info("Enquiry %s updated by an employee", lead.id)

    return LeadDetailResponse(lead=_detail(session, lead_id))


@router.get("/appointments", response_model=AppointmentList)
def list_appointments(
    session: Annotated[Session, Depends(get_session)],
    status: Literal["pending", "confirmed", "failed"] | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> AppointmentList:
    query = (
        select(Appointment, Customer, Lead)
        .join(Customer, Customer.id == Appointment.customer_id)
        .outerjoin(Lead, Lead.id == Appointment.lead_id)
    )
    if status:
        query = query.where(Appointment.status == status)

    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = session.execute(
        query.order_by(Appointment.start_at.desc(), Appointment.id)
        .limit(limit)
        .offset(offset)
    ).all()

    return AppointmentList(
        total=total,
        limit=limit,
        offset=offset,
        items=[_appointment_item(a, c, lead) for a, c, lead in rows],
    )


class MeetingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    meeting_status: Literal["scheduled", "done", "not_done"]


class AppointmentResponse(BaseModel):
    success: bool = True
    appointment: AppointmentItem


@router.patch("/appointments/{appointment_id}", response_model=AppointmentResponse)
def update_meeting(
    appointment_id: uuid.UUID,
    body: MeetingUpdate,
    session: Annotated[Session, Depends(get_session)],
) -> AppointmentResponse:
    """Record by hand whether the meeting was held. Touches nothing else.

    Only a confirmed appointment has a meeting. "done" and "not_done" are accepted only
    once the meeting's start time has passed; "scheduled" (undo) is always accepted.
    """

    appointment = session.get(Appointment, appointment_id)
    if appointment is None:
        raise ApiError(404, "appointment_not_found", "That appointment was not found.")

    if appointment.status != "confirmed":
        raise ApiError(
            409,
            "not_confirmed",
            "Only a confirmed appointment has a meeting to mark.",
            booking_status=appointment.status,
        )

    started = appointment.start_at
    started = started.replace(tzinfo=UTC) if started.tzinfo is None else started
    if body.meeting_status != "scheduled" and started > datetime.now(UTC):
        raise ApiError(
            409,
            "meeting_not_started",
            "The meeting has not started yet, so it cannot be marked done or not done.",
        )

    appointment.meeting_status = body.meeting_status
    appointment.meeting_marked_at = (
        None if body.meeting_status == "scheduled" else datetime.now(UTC)
    )
    session.commit()
    logger.info(
        "Meeting for appointment %s marked %s", appointment.id, body.meeting_status
    )

    customer = session.get(Customer, appointment.customer_id)
    lead = session.get(Lead, appointment.lead_id) if appointment.lead_id else None
    assert customer is not None
    return AppointmentResponse(
        appointment=_appointment_item(appointment, customer, lead)
    )
