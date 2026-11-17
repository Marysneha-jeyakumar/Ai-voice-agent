"""Database models: customers and their leads.

A customer is a person who agreed to be contacted. A lead is one enquiry from that
person. One customer can have many leads.

The database checks are written to work on PostgreSQL (production) and SQLite (fast
unit tests). Detailed validation, such as full phone-number checking, happens in the
application before anything is saved.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    false,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

LANGUAGES = ("en", "ta", "si")
ENQUIRY_TYPES = (
    "general_enquiry",
    "demo_request",
    "follow_up_request",
    "pricing_enquiry",
    "other",
)
INTERESTED_SERVICES = (
    "ai_voice_agents",
    "ai_booking_agents",
    "ai_workflow_agents",
    "ai_document_processing",
    "business_intelligence",
    "custom_ai_software",
    "not_sure",
)
# completed was added in step 9 (an employee finished handling the enquiry).
LEAD_STATUSES = (
    "new",
    "follow_up_required",
    "demo_requested",
    "qualified",
    "completed",
    "closed",
)


def utcnow() -> datetime:
    """The backend's own clock, in UTC."""

    return datetime.now(UTC)


def _one_of(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    full_name: Mapped[str] = mapped_column(String(200))
    # Stored lowercase / in E.164 form, so a unique index finds duplicates.
    email: Mapped[str | None] = mapped_column(String(254), unique=True)
    phone: Mapped[str | None] = mapped_column(String(16), unique=True)
    # True only when the customer confirmed the number after it was read back to them
    # (never an OTP or SMS check).
    phone_confirmed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    phone_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    company_name: Mapped[str | None] = mapped_column(String(200))
    preferred_language: Mapped[str | None] = mapped_column(String(2))
    contact_consent: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )

    leads: Mapped[list["Lead"]] = relationship(
        back_populates="customer", order_by="Lead.created_at"
    )

    __table_args__ = (
        CheckConstraint("length(trim(full_name)) >= 2", name="full_name_min_length"),
        CheckConstraint(
            "email IS NULL OR email = lower(email)", name="email_lowercase"
        ),
        CheckConstraint(
            "phone IS NULL OR (substr(phone, 1, 1) = '+' AND length(phone) >= 8)",
            name="phone_international",
        ),
        CheckConstraint(
            "email IS NOT NULL OR phone IS NOT NULL", name="contact_method_required"
        ),
        CheckConstraint(
            "preferred_language IS NULL OR " + _one_of("preferred_language", LANGUAGES),
            name="preferred_language_valid",
        ),
        CheckConstraint(
            "phone_confirmed = false OR phone IS NOT NULL",
            name="phone_confirmed_needs_phone",
        ),
    )


class Lead(Base):
    __tablename__ = "leads"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # RESTRICT: a customer who has leads cannot be deleted by accident.
    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("customers.id", ondelete="RESTRICT")
    )
    enquiry_type: Mapped[str] = mapped_column(String(30))
    interested_service: Mapped[str | None] = mapped_column(String(40))
    enquiry_notes: Mapped[str | None] = mapped_column(Text)
    # Written by employees only. Never overwrites enquiry_notes or a call summary.
    employee_notes: Mapped[str | None] = mapped_column(Text)
    demo_requested: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    follow_up_requested: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    status: Mapped[str] = mapped_column(String(20), default="new", server_default="new")
    source: Mapped[str] = mapped_column(
        String(30), default="voice_agent", server_default="voice_agent"
    )
    # When the backend recorded the customer's consent for THIS enquiry. Always the
    # backend's own UTC time, never a value supplied by the voice agent.
    consent_recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    # Lets the agent retry a request safely without creating a second lead.
    idempotency_key: Mapped[uuid.UUID] = mapped_column(Uuid, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )

    customer: Mapped[Customer] = relationship(back_populates="leads")

    __table_args__ = (
        CheckConstraint(
            _one_of("enquiry_type", ENQUIRY_TYPES), name="enquiry_type_valid"
        ),
        CheckConstraint(
            "interested_service IS NULL OR "
            + _one_of("interested_service", INTERESTED_SERVICES),
            name="interested_service_valid",
        ),
        CheckConstraint(_one_of("status", LEAD_STATUSES), name="status_valid"),
        CheckConstraint(
            "enquiry_notes IS NULL OR length(enquiry_notes) <= 2000",
            name="enquiry_notes_length",
        ),
        CheckConstraint(
            "employee_notes IS NULL OR length(employee_notes) <= 2000",
            name="employee_notes_length",
        ),
        Index("ix_leads_customer_id", "customer_id"),
        Index("ix_leads_status_created_at", "status", "created_at"),
    )


class User(Base):
    """A website account (Google sign-in). Employees are NOT stored here: they are
    recognised by a server-side allowlist. Not a customers duplicate: a customer record
    stays separate and is reached through the calls this user started."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    google_sub: Mapped[str] = mapped_column(String(64), unique=True)
    email: Mapped[str] = mapped_column(String(254))
    name: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    last_login_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )

    __table_args__ = (CheckConstraint("email = lower(email)", name="email_lowercase"),)


APPOINTMENT_STATUSES = ("pending", "confirmed", "failed")
INVITATION_STATUSES = ("pending", "sent", "failed")
NOTIFICATION_STATUSES = ("pending", "sending", "sent", "failed", "not_configured")
# Marked by an employee after the meeting. Separate from the booking status.
MEETING_STATUSES = ("scheduled", "done", "not_done")


class Appointment(Base):
    """One demonstration booked in Google Calendar.

    pending    reserved here; the Google event or its Meet link is not complete yet.
               Retrying with the same idempotency_key carries on with the same event.
    confirmed  the event exists, it has a real Meet link and the invitation was sent.
    failed     stopped for a reason that needs attention (see failure_reason). The same
               idempotency_key can be retried.
    Pending and confirmed appointments hold their time; failed ones do not.
    """

    __tablename__ = "appointments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("customers.id", ondelete="RESTRICT")
    )
    lead_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("leads.id", ondelete="RESTRICT")
    )
    # Chosen before Google is called and derived from idempotency_key, so a retry
    # always addresses the same event and can never create a second one.
    google_event_id: Mapped[str] = mapped_column(String(64), unique=True)
    idempotency_key: Mapped[uuid.UUID] = mapped_column(Uuid, unique=True)
    # Stored in UTC; `timezone` is the business timezone used to show the time.
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    timezone: Mapped[str] = mapped_column(String(64))
    meet_url: Mapped[str | None] = mapped_column(String(300))
    # The address chosen for the Google invitation when it is not the customer's own
    # email. Chosen on screen by the customer; not verified; never a login identity.
    invitation_email: Mapped[str | None] = mapped_column(String(254))
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending"
    )
    failure_reason: Mapped[str | None] = mapped_column(String(40))
    customer_invitation_status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending"
    )
    team_notification_status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending"
    )
    # Whether the meeting took place, set by hand by an employee (never by the booking).
    meeting_status: Mapped[str] = mapped_column(
        String(20), default="scheduled", server_default="scheduled"
    )
    meeting_marked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )

    customer: Mapped[Customer] = relationship()
    lead: Mapped[Lead | None] = relationship()

    __table_args__ = (
        CheckConstraint(_one_of("status", APPOINTMENT_STATUSES), name="status_valid"),
        CheckConstraint(
            _one_of("customer_invitation_status", INVITATION_STATUSES),
            name="customer_invitation_status_valid",
        ),
        CheckConstraint(
            _one_of("team_notification_status", NOTIFICATION_STATUSES),
            name="team_notification_status_valid",
        ),
        CheckConstraint(
            _one_of("meeting_status", MEETING_STATUSES), name="meeting_status_valid"
        ),
        CheckConstraint("end_at > start_at", name="ends_after_start"),
        CheckConstraint(
            "status <> 'confirmed' OR meet_url IS NOT NULL",
            name="confirmed_needs_meet_url",
        ),
        Index("ix_appointments_customer_id", "customer_id"),
        Index("ix_appointments_status_start_at", "status", "start_at"),
    )


CALL_STATUSES = ("in_progress", "completed", "disconnected", "failed")
# skipped: no summary was made (the caller declined it, or nothing was said).
SUMMARY_STATUSES = ("pending", "completed", "failed", "skipped")
CALL_OUTCOMES = (
    "general_enquiry",
    "demo_requested",
    "demo_booked",
    "follow_up_required",
    "no_action",
)
SENTIMENTS = ("positive", "neutral", "negative", "unknown")


class CallRecord(Base):
    """One customer call. Lifecycle (status), summary progress (summary_status) and the
    business result (outcome) are three separate things.

    Anonymous calls are normal: customer_id, lead_id and appointment_id stay empty unless
    the call really produced them. Only a short structured summary is stored, never the
    conversation text or any audio.
    """

    __tablename__ = "call_records"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # The agent's stable id for the call: repeating a request with it never duplicates.
    session_id: Mapped[str] = mapped_column(String(128), unique=True)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("customers.id", ondelete="RESTRICT")
    )
    lead_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("leads.id", ondelete="RESTRICT")
    )
    appointment_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("appointments.id", ondelete="RESTRICT")
    )
    # The signed-in website user who started this call (from the server-signed token),
    # which is what securely links a customer account to its appointments.
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="RESTRICT")
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_seconds: Mapped[int | None] = mapped_column(Integer)
    language: Mapped[str | None] = mapped_column(String(2))
    call_purpose: Mapped[str | None] = mapped_column(String(300))
    summary: Mapped[str | None] = mapped_column(Text)
    key_points: Mapped[list | None] = mapped_column(JSON)
    interested_service: Mapped[str | None] = mapped_column(String(40))
    sentiment: Mapped[str | None] = mapped_column(String(10))
    outcome: Mapped[str | None] = mapped_column(String(20))
    follow_up_required: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    next_action: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(
        String(20), default="in_progress", server_default="in_progress"
    )
    summary_status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint(_one_of("status", CALL_STATUSES), name="status_valid"),
        CheckConstraint(
            _one_of("summary_status", SUMMARY_STATUSES), name="summary_status_valid"
        ),
        CheckConstraint(
            "outcome IS NULL OR " + _one_of("outcome", CALL_OUTCOMES),
            name="outcome_valid",
        ),
        CheckConstraint(
            "sentiment IS NULL OR " + _one_of("sentiment", SENTIMENTS),
            name="sentiment_valid",
        ),
        CheckConstraint(
            "language IS NULL OR " + _one_of("language", LANGUAGES),
            name="language_valid",
        ),
        CheckConstraint(
            "interested_service IS NULL OR "
            + _one_of("interested_service", INTERESTED_SERVICES),
            name="interested_service_valid",
        ),
        CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds >= 0",
            name="duration_not_negative",
        ),
        CheckConstraint(
            "ended_at IS NULL OR ended_at >= started_at", name="ends_after_start"
        ),
        Index("ix_call_records_started_at", "started_at"),
        Index("ix_call_records_status_started_at", "status", "started_at"),
        Index("ix_call_records_customer_id", "customer_id"),
        Index("ix_call_records_user_id", "user_id"),
    )
