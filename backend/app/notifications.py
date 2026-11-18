"""The internal "new demonstration booked" email to the TaskForce AI team.

Sent through Resend's HTTP API. This is only for the company's own notification: the
customer's invitation is the Google Calendar invitation. Nothing here is a customer email.

The addresses and the key come from settings (RESEND_API_KEY, RESEND_FROM_EMAIL and
TASKFORCE_NOTIFICATION_EMAIL). A failure raises NotificationError with a message that
holds no key and no response text.
"""

import html
import logging
from dataclasses import dataclass

import requests

from app.config import settings

logger = logging.getLogger("taskforce-ai-backend")

RESEND_URL = "https://api.resend.com/emails"
TIMEOUT_SECONDS = 10


class NotificationError(Exception):
    """The email could not be sent."""


@dataclass(frozen=True)
class BookingNotice:
    appointment_id: str
    customer_name: str
    customer_email: str | None
    invitation_email: str | None  # only set when it differs from the customer's own
    customer_phone: str | None
    company_name: str | None
    interested_service: str | None
    date_text: str  # e.g. "Monday 23 November 2026"
    time_text: str  # e.g. "14:00 to 14:30 (Asia/Colombo)"
    meet_url: str
    status: str


def is_configured() -> bool:
    return bool(
        settings.resend_api_key
        and settings.resend_api_key.get_secret_value().strip()
        and (settings.resend_from_email or "").strip()
        and (settings.taskforce_notification_email or "").strip()
    )


SUBJECT = "New Demo Booking – TaskForce AI"  # noqa: RUF001  (en dash, as requested)


def _rows(notice: BookingNotice) -> list[tuple[str, str]]:
    return [
        ("Customer", notice.customer_name),
        ("Email", notice.customer_email or "not given"),
        (
            "Invitation sent to",
            notice.invitation_email or notice.customer_email or "not given",
        ),
        ("Phone", notice.customer_phone or "not given"),
        ("Company", notice.company_name or "not given"),
        ("Interested in", (notice.interested_service or "not given").replace("_", " ")),
        ("Date", notice.date_text),
        ("Time", notice.time_text),
        ("Google Meet", notice.meet_url),
        ("Booking status", notice.status),
        ("Reference", notice.appointment_id),
    ]


def _text(notice: BookingNotice) -> str:
    lines = ["A TaskForce AI product demonstration has been booked.", ""]
    lines += [f"{label}: {value}" for label, value in _rows(notice)]

    return "\n".join(lines)


def _html(notice: BookingNotice) -> str:
    """Customer-provided values are escaped, so they cannot inject markup."""

    rows = "".join(
        f'<tr><td style="padding:2px 12px 2px 0;color:#555">{html.escape(label)}</td>'
        f'<td style="padding:2px 0">{html.escape(value)}</td></tr>'
        for label, value in _rows(notice)
    )

    return (
        '<div style="font-family:Arial,sans-serif;font-size:14px">'
        "<p>A TaskForce AI product demonstration has been booked.</p>"
        f"<table>{rows}</table></div>"
    )


def send_booking_notice(notice: BookingNotice) -> str | None:
    """Send the email. Returns Resend's email id (logged, not stored).

    The Idempotency-Key depends only on the appointment, and the content depends only
    on the appointment, so repeating an uncertain send within Resend's 24 hours sends
    nothing twice. A successful answer means Resend ACCEPTED the email for sending; it
    is not proof that it reached an inbox.
    """

    if not is_configured():
        raise NotificationError("Email is not configured.")

    assert settings.resend_api_key is not None  # is_configured() checked it.

    try:
        response = requests.post(
            RESEND_URL,
            headers={
                "Authorization": f"Bearer {settings.resend_api_key.get_secret_value()}",
                "Idempotency-Key": f"booking-{notice.appointment_id}",
            },
            json={
                "from": settings.resend_from_email,
                "to": [settings.taskforce_notification_email],
                "subject": SUBJECT,
                "text": _text(notice),
                "html": _html(notice),
            },
            timeout=TIMEOUT_SECONDS,
        )
    except requests.RequestException:
        logger.warning("The team notification email could not be sent: no answer")
        raise NotificationError("The email service could not be reached.") from None

    if response.status_code not in (200, 201):
        logger.warning(
            "The team notification email was refused: HTTP %s", response.status_code
        )
        raise NotificationError("The email service refused the message.")

    try:
        email_id = response.json().get("id")
    except (ValueError, AttributeError):
        email_id = None

    logger.info(
        "Team notification accepted by Resend: appointment=%s email=%s",
        notice.appointment_id,
        email_id,
    )

    return email_id if isinstance(email_id, str) else None


# ---- the direct booking-confirmation email to the customer ----------------------------------------------------
#
# Separate from the Google Calendar invitation and from the internal email above. It stays OFF
# until CUSTOMER_CONFIRMATION_EMAIL_ENABLED=true AND CUSTOMER_CONFIRMATION_FROM_EMAIL is an address
# on a domain verified in Resend. Resend's test sender (resend.dev) can only reach your own account,
# so it is refused here and an external customer is never emailed from it.


@dataclass(frozen=True)
class CustomerNotice:
    appointment_id: str
    customer_name: str
    to_email: str  # the confirmed invitation address, never an older profile email
    date_text: str
    time_text: str  # includes the timezone
    meet_url: str


def _from_domain(address: str | None) -> str:
    return (address or "").rsplit("@", 1)[-1].strip(" >").lower()


def customer_email_enabled() -> bool:
    """True only when the switch is on, a key exists, and the sender is on a real (not resend.dev) domain."""

    sender = (settings.customer_confirmation_from_email or "").strip()
    domain = _from_domain(sender)
    return bool(
        settings.customer_confirmation_email_enabled
        and settings.resend_api_key
        and settings.resend_api_key.get_secret_value().strip()
        and "@" in sender
        and domain
        and domain != "resend.dev"
        and not domain.endswith(".resend.dev")
    )


CUSTOMER_SUBJECT = "Your TaskForce AI demonstration is booked"


def _customer_rows(notice: CustomerNotice) -> list[tuple[str, str]]:
    return [
        ("Reference", notice.appointment_id),
        ("Date", notice.date_text),
        ("Time", notice.time_text),
        ("Google Meet", notice.meet_url),
    ]


def _customer_text(notice: CustomerNotice) -> str:
    lines = [
        f"Hello {notice.customer_name},",
        "",
        "Your TaskForce AI product demonstration is booked.",
        "",
    ]
    lines += [f"{label}: {value}" for label, value in _customer_rows(notice)]
    lines += [
        "",
        "Please keep this email. Join the meeting with the Google Meet link above.",
    ]

    return "\n".join(lines)


def _customer_html(notice: CustomerNotice) -> str:
    rows = "".join(
        f'<tr><td style="padding:2px 12px 2px 0;color:#555">{html.escape(label)}</td>'
        f'<td style="padding:2px 0">{html.escape(value)}</td></tr>'
        for label, value in _customer_rows(notice)
    )

    return (
        '<div style="font-family:Arial,sans-serif;font-size:14px">'
        f"<p>Hello {html.escape(notice.customer_name)},</p>"
        "<p>Your TaskForce AI product demonstration is booked.</p>"
        f"<table>{rows}</table>"
        "<p>Please keep this email. Join the meeting with the Google Meet link above.</p></div>"
    )


def send_customer_confirmation(notice: CustomerNotice) -> str | None:
    """Send the confirmation to the customer. Raises NotificationError if it is off or fails.

    The Idempotency-Key depends only on the appointment, so repeating an uncertain send within
    Resend's 24 hours cannot deliver two emails.
    """

    if not customer_email_enabled():
        raise NotificationError("Customer confirmation emails are not enabled.")

    assert settings.resend_api_key is not None  # customer_email_enabled() checked it.

    try:
        response = requests.post(
            RESEND_URL,
            headers={
                "Authorization": f"Bearer {settings.resend_api_key.get_secret_value()}",
                "Idempotency-Key": f"customer-booking-{notice.appointment_id}",
            },
            json={
                "from": settings.customer_confirmation_from_email,
                "to": [notice.to_email],
                "subject": CUSTOMER_SUBJECT,
                "text": _customer_text(notice),
                "html": _customer_html(notice),
            },
            timeout=TIMEOUT_SECONDS,
        )
    except requests.RequestException:
        logger.warning("The customer confirmation email could not be sent: no answer")
        raise NotificationError("The email service could not be reached.") from None

    if response.status_code not in (200, 201):
        logger.warning(
            "The customer confirmation email was refused: HTTP %s", response.status_code
        )
        raise NotificationError("The email service refused the message.")

    try:
        email_id = response.json().get("id")
    except (ValueError, AttributeError):
        email_id = None

    logger.info(
        "Customer confirmation accepted by Resend: appointment=%s email=%s",
        notice.appointment_id,
        email_id,
    )

    return email_id if isinstance(email_id, str) else None
