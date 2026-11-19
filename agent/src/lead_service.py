"""Saving a customer's details and enquiry through the backend.

No LiveKit imports. The voice agent never touches the database: it sends what the customer agreed to
share to the FastAPI backend, which validates and stores it. LeadCapture holds the rules the agent
owns (permission, confirmation, no duplicates); the backend owns everything stored."""

import hashlib
import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from backend_config import (
    AGENT_API_KEY_VARIABLE,
    BACKEND_API_URL_VARIABLE,
    agent_api_key,
    backend_api_url,
    fallback_contact,
)

logger = logging.getLogger("taskforce-ai-agent")

LEAD_ENDPOINT = "/api/leads/capture"

# Saving takes a moment at most. A caller on the phone should not wait longer.
LEAD_TIMEOUT = httpx.Timeout(10.0, connect=3.0)

# The allowed choices are checked in code, NOT declared as enums in the tool schema.
# LiveKit sends every optional parameter to Claude as a nullable type, and Claude's
# API rejects an enum on a nullable type ("Enum value ... does not match declared
# type ['string', 'null']"). That made EVERY Claude turn fail, not just this tool.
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
CONTACT_CHOICES = ("email", "phone")


def one_of(value: str | None, allowed: tuple[str, ...]) -> str | None:
    """The value if it is one of the allowed choices (any case or spacing), else None.

    An unrecognised value is treated as "not given". The backend then picks a sensible
    default, or asks again, so a slightly wrong word never loses a customer's details.
    """

    cleaned = "_".join((value or "").strip().lower().split())

    return cleaned if cleaned in allowed else None

# Backend field -> what Claude should do. The backend's own wording is never passed
# on, so raw error text cannot reach the customer.
FIELD_GUIDANCE = {
    "full_name": "the name was not accepted. Ask the customer for their full name again.",
    "email": (
        "the email address does not look valid. Ask the customer to say or spell it "
        "again, read it back and confirm it."
    ),
    "phone": (
        "the phone number does not look valid. Ask the customer to repeat it, "
        "including the country code if it is not a Sri Lankan number, read it back "
        "and confirm it."
    ),
    "request": "an email address or a phone number is needed. Ask for one.",
}

NOTICE_GUIDANCE = {
    "existing_contact_not_changed": (
        " Also tell the customer that the contact details already on file were not "
        "changed, and that updating contact details needs a separate verification "
        "process."
    ),
}


@dataclass(frozen=True)
class LeadOutcome:
    """The result of one attempt to save a lead."""

    saved: bool
    code: str  # A short label for logs and tests. Never contains customer data.
    guidance: str  # What Claude is told. Never contains raw backend text.
    customer_id: str | None = None  # Kept in memory so a booking can use them.
    lead_id: str | None = None


def _fallback_contact_advice() -> str:
    contact = fallback_contact()

    if not contact:
        return ""

    return (
        " If the customer prefers, you may give them this alternative approved by "
        f"the company: {contact}"
    )


def not_saved(code: str, reason: str) -> LeadOutcome:
    return LeadOutcome(
        saved=False,
        code=code,
        guidance=(
            f"NOT SAVED: {reason} Never say or imply that the enquiry was saved."
        ),
    )


def lead_unavailable() -> LeadOutcome:
    return not_saved(
        "unavailable",
        "the system could not record the enquiry right now. Apologise briefly, "
        "without technical details, and offer to try again."
        + _fallback_contact_advice(),
    )


def lead_unconfirmed() -> LeadOutcome:
    return not_saved(
        "unconfirmed",
        "the system did not answer in time, so it is not known whether the "
        "enquiry was recorded. Apologise briefly and offer to try again. Trying "
        "again with exactly the same details is safe and will not create a "
        "duplicate." + _fallback_contact_advice(),
    )


def lead_saved(
    replayed: bool,
    notices: list[str],
    customer_id: str | None = None,
    lead_id: str | None = None,
) -> LeadOutcome:
    extra = "".join(NOTICE_GUIDANCE.get(notice, "") for notice in notices)

    return LeadOutcome(
        saved=True,
        code="already_recorded" if replayed else "recorded",
        customer_id=customer_id,
        lead_id=lead_id,
        guidance=(
            "SAVED: the customer's enquiry has been recorded for the team. Tell "
            "the customer, in their language, that their enquiry has been recorded. "
            "Do NOT say or imply that a demonstration, appointment or meeting is "
            "booked, that an email or message was sent, that anyone has been "
            "contacted, or when the team will respond."
            + extra
            + " Then ask whether there is anything else you can help with."
        ),
    )


def lead_fingerprint(payload: dict) -> str:
    """Identify one enquiry by its content, so a repeat is recognised.

    Spelling and spacing differences do not matter. Only a hash is kept.
    """

    def tidy(name: str, value: object) -> object:
        if not isinstance(value, str):
            return value
        if name == "phone":
            return "".join(char for char in value if char.isdigit() or char == "+")
        return " ".join(value.casefold().split())

    names = (
        "full_name",
        "email",
        "phone",
        "phone_confirmed",
        "company_name",
        "preferred_language",
        "enquiry_type",
        "interested_service",
        "enquiry_notes",
        "demo_requested",
        "follow_up_requested",
        "contact_choice",
    )
    canonical = {name: tidy(name, payload.get(name)) for name in names}
    text = json.dumps(canonical, sort_keys=True, ensure_ascii=False)

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def post_lead(base_url: str, api_key: str, payload: dict) -> LeadOutcome:
    """Send one lead to the backend and turn the answer into guidance for Claude."""

    try:
        async with httpx.AsyncClient(timeout=LEAD_TIMEOUT) as client:
            response = await client.post(
                f"{base_url}{LEAD_ENDPOINT}",
                json=payload,
                headers={"X-Agent-API-Key": api_key},
            )

    except httpx.TimeoutException:
        logger.warning("Lead capture timed out")
        return lead_unconfirmed()

    except httpx.HTTPError as error:
        # Only the kind of failure is logged: never the address, key or details.
        logger.warning("Lead capture could not reach the backend: %s", type(error).__name__)
        return lead_unavailable()

    status = response.status_code

    try:
        body = response.json()
        if not isinstance(body, dict):
            raise ValueError
    except ValueError:
        body = {}

    if status in (200, 201) and body.get("success") is True:
        outcome = lead_saved(
            replayed=status == 200,
            notices=[n for n in body.get("notices", []) if isinstance(n, str)],
            customer_id=body.get("customer_id") if isinstance(body.get("customer_id"), str) else None,
            lead_id=body.get("lead_id") if isinstance(body.get("lead_id"), str) else None,
        )
        logger.info("Lead capture result: %s", outcome.code)
        return outcome

    error = body.get("error") if isinstance(body.get("error"), str) else "unknown"
    logger.warning("Lead capture not saved: HTTP %s (%s)", status, error)

    if status == 409 and error == "identity_conflict":
        return not_saved(
            "identity_conflict",
            "the email address and the phone number cannot be used together. Ask "
            "the customer which one they want the team to use, then call "
            "capture_customer_lead again with the same details and contact_choice "
            "set to email or phone. Do not say why, and do not mention any other "
            "record.",
        )

    if status == 422 and error == "validation_error":
        fields = [
            item.get("field")
            for item in body.get("errors", [])
            if isinstance(item, dict) and isinstance(item.get("field"), str)
        ]
        problems = [
            FIELD_GUIDANCE.get(
                field, f"a detail ({field}) was not accepted. Ask the customer to confirm it again."
            )
            for field in fields
        ]
        if fields == ["contact_consent"]:
            return not_saved(
                "no_permission",
                "permission to save the details was not given. Do not ask again.",
            )
        return not_saved(
            "invalid",
            "the system did not accept the details: " + " ".join(problems or ["check the details."])
            + " Then, once the customer has confirmed the corrected details, call "
            "capture_customer_lead again.",
        )

    if status in (401, 403):
        logger.error("The backend rejected the agent key; check %s", AGENT_API_KEY_VARIABLE)

    return lead_unavailable()


class ContactState(Protocol):
    """What LeadCapture needs from the on-screen contact confirmation (contact_confirmation.py)."""

    web: bool
    interested_service: str | None

    def values_for_capture(self) -> dict[str, Any] | None: ...

    async def save_to_account(self, *, permission: bool) -> Any: ...


class LeadCapture:
    """The lead-saving rules for ONE call, with no LiveKit dependency.

    Claude decides when the conversation has reached this point; the checks here make sure nothing is
    sent without permission and confirmation, and that the same enquiry is never saved twice. What the
    call needs from outside is passed in: the on-screen contact state, the conversation language and the
    call tracker (the last two are functions because they change during the call).
    """

    def __init__(
        self,
        *,
        contact: ContactState,
        language: Callable[[], str],
        tracker: Callable[[], Any],
    ) -> None:
        self._contact = contact
        self._language = language
        self._tracker = tracker

        # Fingerprint (a hash, never the details) -> idempotency key. A retry of the same details
        # reuses the key, so a save that timed out cannot be duplicated. Kept only in memory.
        self.keys: dict[str, uuid.UUID] = {}
        # Fingerprints already saved during this call.
        self.saved: set[str] = set()
        # The customer and lead saved in this call, used when booking.
        self.customer_id: str | None = None
        self.lead_id: str | None = None

    async def capture(
        self,
        *,
        full_name: str,
        permission: bool,
        confirmed: bool,
        email: str | None,
        phone: str | None,
        company_name: str | None,
        enquiry_type: str | None,
        interested_service: str | None,
        enquiry_notes: str | None,
        demo_requested: bool,
        follow_up_requested: bool,
        contact_choice: str | None,
        phone_confirmed: bool = False,
    ) -> str:
        """Check the rules this code owns, then save through the backend. Returns what Claude is told."""

        # No permission, no request: nothing is sent and nothing is kept.
        if not permission:
            return not_saved(
                "no_permission",
                "the customer has not given permission. Do not ask again; keep "
                "helping them.",
            ).guidance

        if not confirmed:
            return not_saved(
                "not_confirmed",
                "the customer has not confirmed the details. Read the name and "
                "contact details back, ask if they are correct, and call this "
                "again only after they say yes.",
            ).guidance

        # On a website call the details come from what the customer confirmed on screen, never
        # from what Claude remembers. Without that confirmation nothing is saved.
        if self._contact.web:
            trusted = self._contact.values_for_capture()
            if trusted is None:
                return not_saved(
                    "contact_not_confirmed",
                    "the customer has not confirmed their contact details on screen. Call "
                    "confirm_contact_on_screen, wait for them to confirm, then call this again.",
                ).guidance
            full_name, email, phone = trusted["full_name"], trusted["email"], trusted["phone"]
            company_name, phone_confirmed, confirmed = trusted["company_name"], trusted["phone_confirmed"], True
            self._contact.interested_service = interested_service

        # Blank values mean "not given".
        full_name = (full_name or "").strip()
        email = (email or "").strip() or None
        phone = (phone or "").strip() or None

        if len(full_name) < 2:
            return not_saved("missing_name", "the customer's name is missing. Ask for it.").guidance

        if email is None and phone is None:
            return not_saved(
                "missing_contact",
                "an email address or a phone number is needed. Ask for one.",
            ).guidance

        payload: dict = {
            "full_name": full_name,
            "email": email,
            "phone": phone,
            # Only "True" is ever sent, and only with a number: the customer heard it
            # read back and said it is right. This is not an OTP check.
            "phone_confirmed": True if (phone and phone_confirmed) else None,
            "company_name": (company_name or "").strip() or None,
            # The language of this conversation, not something the customer is asked.
            "preferred_language": self._language(),
            "contact_consent": True,
            "enquiry_type": enquiry_type,
            "interested_service": interested_service,
            "enquiry_notes": (enquiry_notes or "").strip() or None,
            "demo_requested": bool(demo_requested),
            "follow_up_requested": bool(follow_up_requested),
            "source": "voice_agent",
            "contact_choice": contact_choice,
        }
        payload = {name: value for name, value in payload.items() if value is not None}

        fingerprint = lead_fingerprint(payload)

        if fingerprint in self.saved:
            return LeadOutcome(
                saved=True,
                code="already_recorded",
                guidance=(
                    "SAVED: this enquiry was already recorded earlier in this "
                    "call. Do not save it again; tell the customer it is already "
                    "recorded."
                ),
            ).guidance

        base_url, api_key = backend_api_url(), agent_api_key()

        if base_url is None or api_key is None:
            logger.error(
                "%s and %s must be set to save customer enquiries",
                BACKEND_API_URL_VARIABLE,
                AGENT_API_KEY_VARIABLE,
            )
            return lead_unavailable().guidance

        # The same details always carry the same key, so a retry after a timeout
        # cannot create a second lead.
        payload["idempotency_key"] = str(self.keys.setdefault(fingerprint, uuid.uuid4()))

        outcome = await post_lead(base_url, api_key, payload)

        if outcome.saved:
            self.saved.add(fingerprint)
            self.keys.pop(fingerprint, None)
            if outcome.customer_id and outcome.lead_id:
                self.customer_id, self.lead_id = outcome.customer_id, outcome.lead_id
                tracker = self._tracker()
                if tracker:
                    tracker.customer_saved(outcome.customer_id, outcome.lead_id)
            await self._contact.save_to_account(permission=permission)

        return outcome.guidance
