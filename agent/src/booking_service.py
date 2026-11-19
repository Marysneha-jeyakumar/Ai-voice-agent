"""Demonstration availability and booking through the backend.

No LiveKit imports. The backend creates the Google Calendar event and its Meet link; this module
asks for free times, requests a booking and turns every answer into guidance for Claude that never
carries raw backend text. BookingFlow holds the rules the agent owns (explicit confirmation,
details saved first, no duplicate bookings)."""

import logging
import uuid
from collections.abc import Callable
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from backend_config import (
    AGENT_API_KEY_VARIABLE,
    BACKEND_API_URL_VARIABLE,
    agent_api_key,
    backend_api_url,
)
from lead_service import one_of

logger = logging.getLogger("taskforce-ai-agent")

AVAILABILITY_ENDPOINT = "/api/calendar/availability"
AVAILABILITY_TIMEOUT = httpx.Timeout(10.0, connect=3.0)
BUSINESS_TIMEZONE = "Asia/Colombo"
DAY_PERIODS = ("morning", "afternoon", "evening")


def business_today() -> date:
    """Today's date in Sri Lanka, from the real clock (never a fixed date)."""

    return datetime.now(ZoneInfo(BUSINESS_TIMEZONE)).date()


def spoken_time(hhmm: str) -> str:
    """'13:30' -> '1:30 PM', for the customer to hear."""

    hour, minute = (int(part) for part in hhmm.split(":"))
    suffix = "AM" if hour < 12 else "PM"

    return f"{hour % 12 or 12}:{minute:02d} {suffix}"


def availability_failed(reason: str) -> str:
    return (
        f"NOT AVAILABLE: {reason} Apologise briefly, without technical details. "
        "Do NOT suggest, guess or invent any times, and never say a time is free. "
        "Offer to try again in a moment."
    )


async def fetch_availability(
    base_url: str, api_key: str, requested_date: str, preferred_period: str | None
) -> str:
    """Ask the backend for free times and turn the answer into guidance for Claude."""

    payload: dict = {"requested_date": requested_date}
    if preferred_period:
        payload["preferred_period"] = preferred_period

    try:
        async with httpx.AsyncClient(timeout=AVAILABILITY_TIMEOUT) as client:
            response = await client.post(
                f"{base_url}{AVAILABILITY_ENDPOINT}",
                json=payload,
                headers={"X-Agent-API-Key": api_key},
            )
    except httpx.TimeoutException:
        logger.warning("Availability check timed out")
        return availability_failed("the calendar did not answer in time.")
    except httpx.HTTPError as error:
        logger.warning("Availability check could not reach the backend: %s", type(error).__name__)
        return availability_failed("the calendar could not be checked right now.")

    try:
        body = response.json()
        if not isinstance(body, dict):
            raise ValueError
    except ValueError:
        body = {}

    if response.status_code != 200 or body.get("success") is not True:
        error = body.get("error") if isinstance(body.get("error"), str) else "unknown"
        logger.warning("Availability check failed: HTTP %s (%s)", response.status_code, error)
        if response.status_code in (401, 403):
            logger.error("The backend rejected the agent key; check %s", AGENT_API_KEY_VARIABLE)
        if response.status_code == 422:
            return availability_failed("the date was not accepted. Ask the customer to repeat the date.")
        return availability_failed("the calendar could not be checked right now.")

    day = f"{body.get('weekday', '')} {body.get('requested_date', requested_date)}".strip()
    slots = body.get("slots")
    if not isinstance(slots, list):
        return availability_failed("the calendar answer could not be understood.")

    times = [
        f"{spoken_time(s['start_time'])} to {spoken_time(s['end_time'])}"
        for s in slots
        if isinstance(s, dict) and isinstance(s.get("start_time"), str) and isinstance(s.get("end_time"), str)
    ]

    if times:
        logger.info("Availability check: %d slots", len(times))
        return (
            f"FREE TIMES on {day} (Sri Lanka time): " + "; ".join(times) + ". "
            "Offer these naturally in the customer's language, at most three, with the "
            "weekday and date. They are only free right now: NOTHING is booked, held or "
            "reserved, and you cannot book. If the customer likes one, say the team will "
            "confirm; to pass it on, follow CUSTOMER DETAILS AND FOLLOW-UP and put the "
            "preferred time in enquiry_notes."
        )

    reason = body.get("reason")
    if reason == "past_date":
        why = "that date has already passed. Ask for a date from today onwards."
    elif reason == "not_working_day":
        why = "that is not a day demonstrations are held. Ask for another date."
    else:
        why = "there are no free times then. Ask for another date or another part of the day."

    return f"NO FREE TIMES on {day}: {why} Never invent times."


BOOKING_ENDPOINT = "/api/calendar/book"
# Creating the event and its Meet link can take several seconds.
BOOKING_TIMEOUT = httpx.Timeout(40.0, connect=3.0)


def not_booked(reason: str) -> str:
    return (
        f"NOT BOOKED: {reason} Never say or imply that the demonstration is booked "
        "or that an invitation or email was sent."
    )


def booking_unconfirmed() -> str:
    return not_booked(
        "the booking could not be completed right now, and it is not certain whether "
        "it went through. Apologise briefly, without technical details, and offer to "
        "try again. Trying again with the same date and time is safe and will not "
        "create a duplicate."
    )


def booking_guidance(status: int, body: dict) -> str:
    """Turn the backend's answer into what Claude may say. Never passes raw text on."""

    error = body.get("error") if isinstance(body.get("error"), str) else "unknown"

    if status in (200, 201) and body.get("success") is True:
        if body.get("booking_status") != "confirmed":
            return booking_unconfirmed()

        try:
            day = date.fromisoformat(str(body["appointment_date"]))
            when = (
                f"{day:%A} {day.isoformat()} from {spoken_time(body['start_time'])} "
                f"to {spoken_time(body['end_time'])} (Sri Lanka time)"
            )
        except (KeyError, ValueError, TypeError):
            return booking_unconfirmed()

        invitation = body.get("customer_invitation_status")
        team = body.get("team_notification_status") == "sent"
        confirmation_email = body.get("customer_email_status") == "sent"

        if invitation == "sent":
            invite_text = (
                "Google Calendar accepted a request to send the invitation with the Google "
                "Meet link to the customer's invitation email address. Say that an "
                "invitation was requested, never that it arrived in their inbox, and "
                "suggest checking the spam folder if it does not appear. The meeting "
                "link is also shown on screen. "
            )
        elif invitation == "on_calendar":
            invite_text = (
                "The meeting is on the customer's own Google Calendar and no separate "
                "email is sent. Do NOT say an email or invitation was sent. Say it is "
                "in their Google Calendar and that the Meet link is shown on screen. "
            )
        else:
            invite_text = "Do NOT say an invitation or email was sent. "

        return (
            f"BOOKED: the TaskForce AI demonstration is booked for {when}. "
            + invite_text
            + (
                "A confirmation email with the details was also sent to the customer; "
                "you may say so. "
                if confirmation_email
                else ""
            )
            + (
                "The TaskForce AI team has been notified; you may say so. "
                if team
                else "Do NOT say the team was notified. "
            )
            + "Do not read out the meeting link or any technical details. Tell the "
            "customer, in their language, the exact date and time and where to find "
            "the meeting details, as described above. Then ask if there is anything else."
        )

    logger.warning("Booking not completed: HTTP %s (%s)", status, error)

    if status == 409 and error == "slot_unavailable":
        return not_booked(
            "that time is no longer available. Apologise briefly, then use "
            "check_demo_availability to offer other times (the same day or another "
            "date). Book only after the customer chooses and confirms a new time."
        )
    if status == 422 and error == "email_required":
        return not_booked(
            "no email address is saved for this customer, and the invitation needs "
            "one. Ask for it, read it back and get confirmation, then call "
            "capture_customer_lead again including the email. If the result says the "
            "existing contact details were not changed, apologise: you cannot take a "
            "new email by voice for this customer, so the booking cannot be made "
            "here. Do not try again."
        )
    if status == 422:
        return not_booked(
            "the date or time was not accepted. Ask the customer to confirm the "
            "date and time again."
        )
    if status in (500, 502, 503, 504) or error in ("meet_failed", "busy"):
        return booking_unconfirmed()
    if status in (401, 403):
        logger.error("The backend rejected the agent key; check %s", AGENT_API_KEY_VARIABLE)

    return not_booked(
        "the system could not make the booking right now. Apologise briefly, "
        "without technical details."
    )


async def post_booking(
    base_url: str, api_key: str, payload: dict, record: dict | None = None
) -> str:
    try:
        async with httpx.AsyncClient(timeout=BOOKING_TIMEOUT) as client:
            response = await client.post(
                f"{base_url}{BOOKING_ENDPOINT}",
                json=payload,
                headers={"X-Agent-API-Key": api_key},
            )
    except httpx.TimeoutException:
        logger.warning("Booking timed out")
        return booking_unconfirmed()
    except httpx.HTTPError as error:
        logger.warning("Booking could not reach the backend: %s", type(error).__name__)
        return not_booked(
            "the booking system could not be reached right now. Apologise briefly, "
            "without technical details, and offer to try again."
        )

    try:
        body = response.json()
        if not isinstance(body, dict):
            raise ValueError
    except ValueError:
        body = {}

    guidance = booking_guidance(response.status_code, body)
    # Only the tool's own confirmed result counts as a booking, never the conversation.
    if record is not None and guidance.startswith("BOOKED") and isinstance(body.get("appointment_id"), str):
        record["appointment_id"] = body["appointment_id"]
        record["body"] = body  # the real result, for the on-screen confirmation card

    return guidance


class BookingFlow:
    """The booking rules for ONE call, with no LiveKit dependency.

    Checking free times is read-only. Booking needs the customer's explicit yes, details already saved in
    this call (and confirmed on screen on a website call), and never duplicates a booking: the same date
    and time always carry the same idempotency key. What the call needs from outside is passed in, so the
    rules can be tested without a voice session.
    """

    def __init__(
        self,
        *,
        lead: Any,
        contact: Any,
        tracker: Callable[[], Any],
        today: Callable[[], date],
    ) -> None:
        self._lead = lead  # LeadCapture: where this call's saved customer and lead live
        self._contact = contact  # ContactSession: the on-screen confirmation and booking card
        self._tracker = tracker
        self._today = today  # the business date, a function so a test can fix the clock

        # (date, time) -> idempotency key, so a retried booking is never duplicated.
        self.keys: dict[tuple[str, str], uuid.UUID] = {}

    async def availability(self, requested_date: str, preferred_period: str | None) -> str:
        """Free times on one date. Books nothing."""

        text = (requested_date or "").strip()
        try:
            date.fromisoformat(text)
            if len(text) != 10:
                raise ValueError
        except ValueError:
            return availability_failed(
                "the date was not clear. Ask the customer which date they mean."
            )

        base_url, key = backend_api_url(), agent_api_key()
        if not base_url or not key:
            logger.error("Availability needs %s and %s", BACKEND_API_URL_VARIABLE, AGENT_API_KEY_VARIABLE)
            return availability_failed("the calendar could not be checked right now.")

        return await fetch_availability(base_url, key, text, one_of(preferred_period, DAY_PERIODS))

    async def book(
        self,
        requested_date: str,
        start_time: str,
        customer_confirmed_booking: bool,
        protect: Callable[[], None],
    ) -> str:
        """Book the chosen time. protect() makes the turn uninterruptible just before the write starts
        (a LiveKit detail supplied by the caller)."""

        if not customer_confirmed_booking:
            return not_booked(
                "the customer has not explicitly confirmed. Say the exact date and "
                "time and ask: shall I confirm the booking? Call this again only "
                "after they say yes."
            )

        try:
            day = date.fromisoformat((requested_date or "").strip())
            hour, minute = (int(part) for part in (start_time or "").strip().split(":"))
            if not (0 <= hour < 24 and 0 <= minute < 60) or day < self._today():
                raise ValueError
        except ValueError:
            return not_booked(
                "the date or time is not clear or is in the past. Ask the customer "
                "to confirm the date and time."
            )

        if not (self._lead.customer_id and self._lead.lead_id):
            return not_booked(
                "the customer's details have not been saved in this call. Follow "
                "CUSTOMER DETAILS AND FOLLOW-UP (name, email, phone, permission, "
                "read-back), call capture_customer_lead with demo_requested true, and "
                "then call this again."
            )

        contact = self._contact
        if contact.web and contact.confirmed is None:
            return not_booked(
                "the customer has not confirmed their contact details on screen. Call "
                "confirm_contact_on_screen, wait for them to confirm, then try again."
            )

        base_url, key = backend_api_url(), agent_api_key()
        if not base_url or not key:
            logger.error("Booking needs %s and %s", BACKEND_API_URL_VARIABLE, AGENT_API_KEY_VARIABLE)
            return not_booked("the booking system is not available right now. Apologise briefly.")

        # The request below creates the event: an interruption must not cancel it half-way. What the
        # customer says meanwhile is kept and answered after the real result is known.
        protect()

        slot = (day.isoformat(), f"{hour:02d}:{minute:02d}")
        # The same date and time always carry the same key, so a retry cannot duplicate it.
        idempotency_key = self.keys.setdefault(slot, uuid.uuid4())

        record: dict = {}
        result = await post_booking(
            base_url,
            key,
            {
                "customer_id": self._lead.customer_id,
                "lead_id": self._lead.lead_id,
                "selected_start": f"{slot[0]}T{slot[1]}:00",
                "timezone": BUSINESS_TIMEZONE,
                "idempotency_key": str(idempotency_key),
                # Always the address the customer confirmed on screen (from this call's trusted state,
                # never from Claude), so the invitation can never fall back to an older address stored
                # on a reused customer record.
                **(
                    {"invitation_email": contact.confirmed.invitation_email or contact.confirmed.email}
                    if contact.confirmed
                    else {}
                ),
            },
            record,
        )
        tracker = self._tracker()
        if record.get("appointment_id") and tracker:
            tracker.booked(record["appointment_id"])
        if record.get("appointment_id") and contact.web:
            await contact.show_booking(record, service=contact.interested_service)

        return result
