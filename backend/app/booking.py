"""Book a demonstration: a Google Calendar event with a Google Meet link.

The order of work, and why a retry is always safe:

  1. Check the customer, the lead and that the customer has an email address.
  2. If this idempotency_key was seen before, carry on with THAT appointment.
  3. Otherwise ask Google again whether the slot is free (the same rules as the
     availability API), then reserve it in the database as "pending". Reserving takes a
     database lock, so two requests cannot both take overlapping times.
  4. Create the event in Google under an id derived from the idempotency key. If a
     previous attempt already created it (for example it timed out), that event is
     found and reused, so a second event can never appear.
  5. Wait for Google to produce the Meet link and read it from the event. It is never
     invented.
  6. Add the customer as a guest with sendUpdates=all: Google's own invitation (with the
     Meet link) is the customer's confirmation. No second email is sent.
  7. Mark the appointment "confirmed", then send the internal team email once.

A failed team email never undoes the appointment. A failure before step 7 leaves the
appointment "pending" or "failed", never "confirmed".
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import google_calendar as gcal
from app import notifications
from app.availability import (
    AvailabilityConfig,
    BusyProvider,
    check_slot,
)
from app.db.models import Appointment, Customer, Lead
from app.errors import ApiError

logger = logging.getLogger("taskforce-ai-backend")

EVENT_TITLE = "TaskForce AI – Product Demonstration"  # noqa: RUF001  (the en dash is the required title)
# One lock number for "changing the set of reserved times" on PostgreSQL.
BOOKING_LOCK_KEY = 6_020_001
HOLDING = ("pending", "confirmed")  # statuses that hold their time


@dataclass(frozen=True)
class BookingRequest:
    customer_id: uuid.UUID
    lead_id: uuid.UUID | None
    selected_start: datetime  # timezone-aware
    duration_minutes: int | None
    idempotency_key: uuid.UUID
    # Where the Google invitation goes, if the customer chose an address other than their
    # own. It is only ever a recipient: it never changes who the customer is.
    invitation_email: str | None = None


@dataclass(frozen=True)
class BookingResult:
    appointment: Appointment
    replayed: bool
    customer: Customer


def event_id_for(key: uuid.UUID) -> str:
    """A valid Google event id (letters a-v and digits) that always maps to this key."""

    return "tf" + key.hex


def as_utc(value: datetime) -> datetime:
    """SQLite returns naive datetimes; everything stored here is UTC."""

    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def invitation_recipient(appointment: Appointment, customer: Customer) -> str:
    """Who receives the Google invitation: the chosen address, else the customer's own."""

    return (appointment.invitation_email or customer.email or "").lower()


def when_text(appointment: Appointment) -> str:
    zone = ZoneInfo(appointment.timezone)
    start = as_utc(appointment.start_at).astimezone(zone)
    end = as_utc(appointment.end_at).astimezone(zone)

    return (
        f"{start:%A} {start.day} {start:%B %Y}, {start:%H:%M} to {end:%H:%M} "
        f"({appointment.timezone})"
    )


# ---- the main entry point --------------------------------------------------------------------


def book_appointment(
    session: Session,
    request: BookingRequest,
    *,
    config: AvailabilityConfig | None = None,
    now: datetime | None = None,
    google_session: requests.Session | None = None,
) -> BookingResult:
    """Book (or safely resume) one demonstration. Raises ApiError for every failure."""

    config = config or AvailabilityConfig.from_settings()

    customer = session.get(Customer, request.customer_id)
    if customer is None:
        raise ApiError(404, "customer_not_found", "That customer was not found.")

    lead = None
    if request.lead_id is not None:
        lead = session.get(Lead, request.lead_id)
        if lead is None or lead.customer_id != customer.id:
            raise ApiError(404, "lead_not_found", "That enquiry was not found.")

    if not (customer.email or request.invitation_email):
        raise ApiError(
            422,
            "email_required",
            "An email address is needed to send the meeting invitation. Ask the "
            "customer for it and save it first.",
        )

    start = as_utc(request.selected_start)
    duration = request.duration_minutes or config.default_duration_minutes
    end = start + timedelta(minutes=duration)

    appointment = session.scalar(
        select(Appointment).where(
            Appointment.idempotency_key == request.idempotency_key
        )
    )

    if appointment is not None:
        if (
            appointment.customer_id != customer.id
            or as_utc(appointment.start_at) != start
        ):
            raise ApiError(
                409,
                "idempotency_conflict",
                "That booking reference was already used for a different booking.",
            )
        replayed = appointment.status == "confirmed"
    else:
        replayed = False
        try:
            google_session = google_session or gcal._open_session(None)
            appointment = _check_and_reserve(
                session, request, customer, lead, start, end, duration, config, now,
                google_session,
            )  # fmt: skip
        except gcal.CalendarError as error:
            raise _google_error(error, None) from None

    if appointment.status != "confirmed":
        _complete(session, appointment, customer, lead, config, google_session)

    _notify_team(session, appointment, customer, lead)
    _notify_customer(session, appointment, customer)

    return BookingResult(appointment=appointment, replayed=replayed, customer=customer)


# ---- step 3: slot check and reservation -----------------------------------------------------


def _check_and_reserve(
    session: Session,
    request: BookingRequest,
    customer: Customer,
    lead: Lead | None,
    start: datetime,
    end: datetime,
    duration: int,
    config: AvailabilityConfig,
    now: datetime | None,
    google_session: requests.Session,
) -> Appointment:
    busy: BusyProvider = lambda s, e: gcal.get_busy_periods(  # noqa: E731
        s, e, calendar_id=config.calendar_id, session=google_session
    )
    free, reason = check_slot(
        start, duration, now=now, config=config, busy_provider=busy
    )
    if not free:
        raise ApiError(
            409,
            "slot_unavailable",
            "That time is no longer available. Offer the customer other times.",
            reason=reason,
        )

    for _attempt in range(3):
        try:
            if session.get_bind().dialect.name == "postgresql":
                session.execute(
                    text("SELECT pg_advisory_xact_lock(:key)"),
                    {"key": BOOKING_LOCK_KEY},
                )

            clash = session.scalar(
                select(Appointment.id)
                .where(
                    Appointment.status.in_(HOLDING),
                    Appointment.start_at < end,
                    Appointment.end_at > start,
                )
                .limit(1)
            )
            if clash is not None:
                session.rollback()
                raise ApiError(
                    409,
                    "slot_unavailable",
                    "That time was just taken. Offer the customer other times.",
                    reason="slot_unavailable",
                )

            appointment = Appointment(
                customer_id=customer.id,
                lead_id=lead.id if lead else None,
                google_event_id=event_id_for(request.idempotency_key),
                idempotency_key=request.idempotency_key,
                start_at=start,
                end_at=end,
                timezone=str(config.timezone),
                invitation_email=request.invitation_email,
            )
            session.add(appointment)
            session.commit()
            return appointment
        except IntegrityError:
            session.rollback()
            # The same key arrived at the same moment: use the winner's appointment.
            existing = session.scalar(
                select(Appointment).where(
                    Appointment.idempotency_key == request.idempotency_key
                )
            )
            if existing is not None:
                return existing

    raise ApiError(503, "busy", "The system is busy. Please try again.")


# ---- steps 4 to 7: Google event, Meet link, invitation --------------------------------------


def _description(
    customer: Customer, lead: Lead | None, appointment: Appointment
) -> str:
    start = as_utc(appointment.start_at).astimezone(ZoneInfo(appointment.timezone))
    minutes = int(
        (as_utc(appointment.end_at) - as_utc(appointment.start_at)).total_seconds()
        // 60
    )
    lines = [
        f"Customer: {customer.full_name}",
        f"Email: {invitation_recipient(appointment, customer)}",
        f"Date and time: {start:%A %d %B %Y, %H:%M} ({appointment.timezone})",
        f"Duration: {minutes} minutes",
    ]
    if lead and lead.interested_service:
        lines.append(f"Interested in: {lead.interested_service.replace('_', ' ')}")
    if lead and lead.enquiry_notes:
        lines.append(f"Enquiry: {lead.enquiry_notes[:300]}")

    return "\n".join(lines)


def _event_body(
    customer: Customer, lead: Lead | None, appointment: Appointment
) -> dict:
    zone = ZoneInfo(appointment.timezone)
    start = as_utc(appointment.start_at).astimezone(zone)
    end = as_utc(appointment.end_at).astimezone(zone)

    return {
        "id": appointment.google_event_id,
        "summary": EVENT_TITLE,
        "description": _description(customer, lead, appointment),
        "start": {"dateTime": start.isoformat(), "timeZone": appointment.timezone},
        "end": {"dateTime": end.isoformat(), "timeZone": appointment.timezone},
        "conferenceData": _meet_request(appointment),
    }


def _meet_request(appointment: Appointment) -> dict:
    return {
        "createRequest": {
            # Unique for every new Meet conference.
            "requestId": f"tf-{appointment.id.hex}-{uuid.uuid4().hex[:12]}",
            "conferenceSolutionKey": {"type": "hangoutsMeet"},
        }
    }


def _complete(
    session: Session,
    appointment: Appointment,
    customer: Customer,
    lead: Lead | None,
    config: AvailabilityConfig,
    google_session: requests.Session | None,
) -> None:
    """Carry the appointment from "pending"/"failed" to "confirmed", or raise ApiError."""

    stage = "event"
    calendar_id = config.calendar_id
    event_id = appointment.google_event_id

    try:
        google_session = google_session or gcal._open_session(None)
        options = {"calendar_id": calendar_id, "session": google_session}

        event = gcal.get_event(event_id, **options)
        if event is None:
            event = gcal.insert_event(
                _event_body(customer, lead, appointment), **options
            )

        stage = "meet"
        if gcal.meet_state(event)[0] == "none":
            event = gcal.patch_event(
                event_id, {"conferenceData": _meet_request(appointment)}, **options
            )
        event, meet_url = gcal.wait_for_meet(event, **options)

        appointment.meet_url = meet_url
        appointment.failure_reason = None
        session.commit()

        stage = "invitation"
        recipient = invitation_recipient(appointment, customer)
        organizer = ((event.get("organizer") or {}).get("email") or "").lower()
        attendees = [a for a in (event.get("attendees") or []) if isinstance(a, dict)]
        chosen = (appointment.invitation_email or "").lower()
        profile_email = (customer.email or "").lower()

        def known_wrong(guest: dict) -> bool:
            """Only the customer's own profile address, and only when the customer confirmed a
            different one for this meeting. Employees, the organizer and any other guest stay."""

            email = (guest.get("email") or "").lower()
            return bool(
                chosen
                and profile_email
                and chosen != profile_email
                and email == profile_email
                and email != organizer
                and not guest.get("organizer")
            )

        kept = [a for a in attendees if not known_wrong(a)]
        present = {(a.get("email") or "").lower() for a in kept}
        # Google sends no email to the owner of the calendar about their own event, so when the
        # customer IS the owner the meeting is simply on their calendar.
        owner_is_customer = bool(recipient and recipient == organizer)
        added = (
            []
            if owner_is_customer or recipient in present
            else [{"email": recipient, "displayName": customer.full_name}]
        )
        if added or len(kept) != len(attendees):
            gcal.patch_event(
                event_id,
                {"attendees": [*kept, *added]},
                send_updates="all",
                **options,
            )

        # "sent" means Google accepted the invitation request. It is not proof of inbox delivery.
        appointment.customer_invitation_status = (
            "on_calendar" if owner_is_customer else "sent"
        )
        if (
            appointment.customer_email_status == "disabled"
            and notifications.customer_email_enabled()
        ):
            appointment.customer_email_status = "pending"
        appointment.status = "confirmed"
        appointment.failure_reason = None
        session.commit()
        logger.info("Appointment confirmed: %s", appointment.id)

    except gcal.CalendarError as error:
        session.rollback()
        _record_failure(session, appointment, error, stage)
        raise _google_error(error, appointment) from None


def _record_failure(
    session: Session, appointment: Appointment, error: Exception, stage: str
) -> None:
    if isinstance(error, gcal.MeetCreationError):
        appointment.status, appointment.failure_reason = "failed", "meet_failed"
    elif isinstance(error, gcal.CalendarNotAuthorizedError):
        appointment.status, appointment.failure_reason = "failed", "not_authorized"
    else:
        # Possibly temporary (or a timeout after Google acted): a retry with the same
        # key resumes the same event.
        appointment.status, appointment.failure_reason = (
            "pending",
            f"{stage}_incomplete",
        )

    if stage == "invitation":
        appointment.customer_invitation_status = "failed"

    session.commit()
    logger.warning(
        "Appointment %s is %s (%s)",
        appointment.id,
        appointment.status,
        appointment.failure_reason,
    )


def _google_error(error: Exception, appointment: Appointment | None) -> ApiError:
    """A safe ApiError for a Google problem: no raw Google text reaches the caller."""

    extra: dict = {}
    if appointment is not None:
        extra = {
            "appointment_id": str(appointment.id),
            "booking_status": appointment.status,
        }

    if isinstance(error, gcal.CalendarNotAuthorizedError):
        logger.warning("Calendar needs authorizing: %s", error)
        return ApiError(
            503,
            "calendar_not_authorized",
            "The calendar connection needs to be authorized again, so the booking "
            "could not be completed.",
            **extra,
        )
    if isinstance(error, gcal.MeetCreationError):
        return ApiError(
            502,
            "meet_failed",
            "The meeting link could not be created, so the booking is not confirmed.",
            **extra,
        )

    logger.warning("Calendar problem during booking: %s", error)
    return ApiError(
        503,
        "calendar_unavailable",
        "The booking could not be completed right now. Trying again with the same "
        "booking reference is safe.",
        **extra,
    )


# ---- the internal team email ---------------------------------------------------------------
#
# team_notification_status is independent of the appointment's status:
#   pending / not_configured  not sent yet
#   sending                   one request holds the claim (stale after STALE_SENDING)
#   sent                      Resend ACCEPTED the email. That is not proof of inbox delivery.
#   failed                    not accepted (or no answer). Retry with retry_team_notification.
# Every send of one appointment carries the same Resend Idempotency-Key and the same
# content, so repeating an uncertain send within Resend's 24 hours cannot send it twice.
# After that window an uncertain email needs a person to check (manual reconciliation).

STALE_SENDING = timedelta(minutes=5)
IDEMPOTENCY_WINDOW = timedelta(hours=24)


def _claim_notification(
    session: Session, appointment: Appointment, now: datetime | None = None
) -> str:
    """Try to take the right to send. Returns one of:

    claimed, already_sent, in_progress, manual_reconciliation, not_configured.
    Only one concurrent caller can get "claimed" (an atomic database update).
    """

    now = now or datetime.now(UTC)
    session.refresh(appointment)
    state = appointment.team_notification_status
    age = now - as_utc(appointment.updated_at)

    if state == "sent":
        return "already_sent"
    if not notifications.is_configured():
        if state == "pending":
            appointment.team_notification_status = "not_configured"
            session.commit()
        return "not_configured"
    if state == "sending" and age < STALE_SENDING:
        return "in_progress"
    if state in ("failed", "sending") and age > IDEMPOTENCY_WINDOW:
        return "manual_reconciliation"

    claimed = session.execute(
        update(Appointment)
        .where(
            Appointment.id == appointment.id,
            Appointment.team_notification_status == state,
            Appointment.updated_at == appointment.updated_at,
        )
        .values(team_notification_status="sending")
    )
    session.commit()
    if claimed.rowcount != 1:
        session.refresh(appointment)
        return "in_progress"

    return "claimed"


def _send_claimed(
    session: Session, appointment: Appointment, customer: Customer, lead: Lead | None
) -> None:
    """Send after a successful claim. A failure is recorded, never raised."""

    zone = ZoneInfo(appointment.timezone)
    start = as_utc(appointment.start_at).astimezone(zone)
    end = as_utc(appointment.end_at).astimezone(zone)
    notice = notifications.BookingNotice(
        appointment_id=str(appointment.id),
        customer_name=customer.full_name,
        customer_email=customer.email,
        invitation_email=appointment.invitation_email,
        customer_phone=customer.phone,
        company_name=customer.company_name,
        interested_service=lead.interested_service if lead else None,
        date_text=f"{start:%A} {start.day} {start:%B %Y}",
        time_text=f"{start:%H:%M} to {end:%H:%M} ({appointment.timezone})",
        meet_url=appointment.meet_url or "",
        status=appointment.status,
    )

    try:
        notifications.send_booking_notice(notice)
        outcome = "sent"
    except notifications.NotificationError:
        outcome = "failed"
    except Exception:
        logger.error("The team notification failed unexpectedly", exc_info=True)
        outcome = "failed"

    appointment.team_notification_status = outcome
    session.commit()


def _notify_team(
    session: Session,
    appointment: Appointment,
    customer: Customer,
    lead: Lead | None,
) -> None:
    """Part of booking: send the internal email once. Never raises, never touches Google."""

    if appointment.status != "confirmed" or appointment.meet_url is None:
        return

    if _claim_notification(session, appointment) == "claimed":
        _send_claimed(session, appointment, customer, lead)


@dataclass(frozen=True)
class RetryResult:
    appointment: Appointment
    result: str  # already_sent | sent | failed


def retry_team_notification(session: Session, appointment_id: uuid.UUID) -> RetryResult:
    """Retry ONLY the internal email of a confirmed appointment.

    Creates no customer, lead, appointment, event or Meet link, and sends no calendar
    invitation. Raises ApiError when the retry cannot or should not be done.
    """

    appointment = session.get(Appointment, appointment_id)
    if appointment is None:
        raise ApiError(404, "appointment_not_found", "That appointment was not found.")

    if appointment.status != "confirmed" or appointment.meet_url is None:
        raise ApiError(
            409,
            "not_confirmed",
            "Only a confirmed appointment has a notification to retry.",
            booking_status=appointment.status,
        )

    outcome = _claim_notification(session, appointment)
    extra = {
        "appointment_id": str(appointment.id),
        "booking_status": appointment.status,
        "team_notification_status": appointment.team_notification_status,
    }

    if outcome == "already_sent":
        return RetryResult(appointment, "already_sent")
    if outcome == "in_progress":
        raise ApiError(
            409, "in_progress", "A notification is being sent right now.", **extra
        )
    if outcome == "not_configured":
        raise ApiError(
            503, "email_not_configured", "Internal email is not configured.", **extra
        )
    if outcome == "manual_reconciliation":
        raise ApiError(
            409,
            "manual_reconciliation_required",
            "The earlier send is more than 24 hours old and may or may not have been "
            "delivered. Check the team inbox and the Resend dashboard before sending "
            "again by hand.",
            **extra,
        )

    customer = session.get(Customer, appointment.customer_id)
    lead = session.get(Lead, appointment.lead_id) if appointment.lead_id else None
    assert customer is not None  # The foreign key guarantees it.
    _send_claimed(session, appointment, customer, lead)

    return RetryResult(
        appointment,
        "sent" if appointment.team_notification_status == "sent" else "failed",
    )


# ---- the direct confirmation email to the customer ---------------------------------------------------------------
#
# Tracked in customer_email_status, apart from the Calendar invitation and the team email. It only
# runs when the feature is switched on with a verified sending domain, and only for appointments
# confirmed AFTER that (older ones stay "disabled"). The same claim-then-send pattern as the team
# email makes sure one appointment never gets two emails.


def _notify_customer(
    session: Session, appointment: Appointment, customer: Customer
) -> None:
    """Send the confirmation to the confirmed invitation address once. Never raises."""

    if appointment.status != "confirmed" or not appointment.meet_url:
        return
    if not notifications.customer_email_enabled():
        return

    session.refresh(appointment)
    state = appointment.customer_email_status
    age = datetime.now(UTC) - as_utc(appointment.updated_at)
    recipient = invitation_recipient(appointment, customer)

    if state in ("disabled", "sent") or not recipient:
        return
    if state == "sending" and age < STALE_SENDING:
        return
    if state in ("failed", "sending") and age > IDEMPOTENCY_WINDOW:
        return  # possibly delivered earlier: a person has to check

    claimed = session.execute(
        update(Appointment)
        .where(
            Appointment.id == appointment.id,
            Appointment.customer_email_status == state,
            Appointment.updated_at == appointment.updated_at,
        )
        .values(customer_email_status="sending")
    )
    session.commit()
    if claimed.rowcount != 1:
        session.refresh(appointment)
        return

    zone = ZoneInfo(appointment.timezone)
    start = as_utc(appointment.start_at).astimezone(zone)
    end = as_utc(appointment.end_at).astimezone(zone)
    notice = notifications.CustomerNotice(
        appointment_id=str(appointment.id),
        customer_name=customer.full_name,
        to_email=recipient,
        date_text=f"{start:%A} {start.day} {start:%B %Y}",
        time_text=f"{start:%H:%M} to {end:%H:%M} ({appointment.timezone})",
        meet_url=appointment.meet_url or "",
    )

    try:
        notifications.send_customer_confirmation(notice)
        outcome = "sent"
    except notifications.NotificationError:
        outcome = "failed"
    except Exception:
        logger.error(
            "The customer confirmation email failed unexpectedly", exc_info=True
        )
        outcome = "failed"

    appointment.customer_email_status = outcome
    session.commit()
