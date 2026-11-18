"""On-screen contact confirmation for website calls, and the signed-in customer's profile.

One ContactSession exists per call (it lives on that call's Assistant), so nothing is shared
between calls.

How it works (LiveKit RPC, no other channel):
  agent -> browser   contact.show     sent to THIS call's web participant only, with a fresh
                                      confirmation_id and the details to review.
  browser -> agent   contact.submit   "confirm" (with the edited values) or "cancel".
  agent -> browser   booking.show     the real booking result, after a confirmed booking.

The agent accepts contact.submit only from the call's own web participant (LiveKit sets the
caller identity; the browser cannot choose it), only for the pending confirmation_id, and only
once. Values are checked by the backend (the same rules as lead capture) before they are kept.
The kept values are the ONLY ones used to save the customer and to book: what Claude remembers
is never used for them.

Identity: the signed-in user id arrives in the participant attributes of the token the website
signed. The profile is fetched from the backend with that id. A spoken email or phone is never
used to look anyone up.
"""

import asyncio
import json
import logging
import os
import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from livekit import rtc

logger = logging.getLogger("taskforce-ai-agent")

CALL_TIMEOUT = httpx.Timeout(8.0, connect=3.0)
RPC_TIMEOUT_SECONDS = 10.0
# A confirmation left open this long is dropped (the customer can ask for it again).
PENDING_SECONDS = 300.0

SHOW_METHOD = "contact.show"
SUBMIT_METHOD = "contact.submit"
CLOSE_METHOD = "contact.close"
BOOKING_METHOD = "booking.show"


@dataclass(frozen=True)
class Confirmed:
    """What the customer confirmed on screen. The only values used to save and to book."""

    confirmation_id: str
    full_name: str
    email: (
        str  # who the customer is: their account email, or the email a guest confirmed
    )
    invitation_email: str | None  # only set when the customer chose a different address
    phone: str | None
    company_name: str | None


@dataclass
class Pending:
    confirmation_id: str
    account_email: str | None
    timer: asyncio.Task | None = None


@dataclass
class Profile:
    user_id: str
    name: str | None
    email: str
    customer_id: str | None = None
    phone: str | None = None
    company_name: str | None = None


def last_digits(phone: str | None, count: int = 4) -> str | None:
    digits = "".join(char for char in (phone or "") if char.isdigit())
    return digits[-count:] if len(digits) >= count else None


class ContactSession:
    def __init__(self) -> None:
        self.web = False
        self.user_id: str | None = None
        self.profile: Profile | None = None
        self.confirmed: Confirmed | None = None
        self.pending: Pending | None = None
        self.interested_service: str | None = None
        self._room: rtc.Room | None = None
        self._identity: str | None = None
        self._session: Any = None
        self._answered: dict[
            str, str
        ] = {}  # confirmation_id -> confirmed | cancelled | expired

    # ---- setup (once per call) -------------------------------------------------------------

    async def attach(
        self,
        *,
        room: Any,
        participant: Any,
        attributes: dict[str, str],
        session: Any,
        assistant: Any,
    ) -> None:
        """Called once the web participant has joined. Only a website call (token attribute
        client=web) gets the on-screen flow; without it nothing here is active."""

        if attributes.get("client") != "web" or participant is None:
            return

        self.web = True
        self._room, self._identity, self._session = room, participant.identity, session
        room.local_participant.register_rpc_method(SUBMIT_METHOD, self._on_submit)
        room.on("participant_disconnected", self._on_disconnected)

        user_id = attributes.get("user_id")
        try:
            self.user_id = str(uuid.UUID(user_id)) if user_id else None
        except ValueError:
            self.user_id = None
        await self.load_profile()
        await self._tell_assistant(assistant)

    async def _tell_assistant(self, assistant: Any) -> None:
        """Tell Claude whether the caller is signed in, without putting contact details in."""

        if self.profile is None:
            return
        first = (self.profile.name or "").split(" ")[0] or "the customer"
        phone_hint = last_digits(self.profile.phone)
        text = (
            "\n\nSIGNED-IN CUSTOMER (verified by the website, not by anything said):\n"
            f"The caller is signed in as {first}. Their account has an email address on file: "
            "never ask them to spell it and never read it out unless they ask. For a demonstration "
            "ask: 'Would you like me to use the email address associated with your TaskForce AI "
            "account?' and, if yes, pass use_account_email true to confirm_contact_on_screen. "
        )
        if phone_hint:
            text += (
                f"They have a confirmed phone number ending in {phone_hint}: ask 'Is your phone "
                "number ending in "
                f"{phone_hint} still correct?' and, if yes, pass use_saved_phone true. "
            )
        else:
            text += "No phone number is saved: ask for one. "
        text += "Ask only for what is missing or out of date."
        try:
            await assistant.update_instructions(assistant.instructions + text)
        except Exception:
            logger.warning("Could not add the signed-in notes to the instructions")

    # ---- backend ------------------------------------------------------------------------------

    @staticmethod
    def _backend() -> tuple[str, str] | None:
        url = os.getenv("BACKEND_API_URL", "").strip().rstrip("/")
        key = os.getenv("AGENT_API_KEY", "").strip()
        return (url, key) if url.startswith(("http://", "https://")) and key else None

    async def _call(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        body: dict | None = None,
    ) -> tuple[int, dict]:
        config = self._backend()
        if config is None:
            return 0, {}
        try:
            async with httpx.AsyncClient(timeout=CALL_TIMEOUT) as client:
                response = await client.request(
                    method,
                    f"{config[0]}{path}",
                    params=params,
                    json=body,
                    headers={"X-Agent-API-Key": config[1]},
                )
            data = response.json()
        except (httpx.HTTPError, ValueError):
            return 0, {}
        return response.status_code, data if isinstance(data, dict) else {}

    async def load_profile(self) -> None:
        if not self.user_id:
            return
        status, data = await self._call(
            "GET", "/api/portal/profile", params={"user_id": self.user_id}
        )
        if status != 200 or not isinstance(data.get("email"), str):
            logger.warning("The signed-in profile could not be loaded")
            self.profile = None
            return
        customer = data.get("customer") or {}
        self.profile = Profile(
            user_id=self.user_id,
            name=data.get("name"),
            email=data["email"].lower(),
            customer_id=customer.get("customer_id"),
            phone=customer.get("phone"),
            company_name=customer.get("company_name"),
        )

    async def _validate(
        self, values: dict[str, str | None]
    ) -> tuple[dict[str, str], dict[str, str]]:
        status, data = await self._call(
            "POST",
            "/api/contacts/validate",
            body={k: v for k, v in values.items() if v},
        )
        if status != 200:
            return {}, {
                "form": "The details could not be checked right now. Please try again."
            }
        return data.get("values", {}), data.get("errors", {})

    # ---- agent -> browser ---------------------------------------------------------------------

    async def _rpc(self, method: str, payload: dict) -> bool:
        if self._room is None or self._identity is None:
            return False
        try:
            await self._room.local_participant.perform_rpc(
                destination_identity=self._identity,  # only this customer's browser
                method=method,
                payload=json.dumps(payload),
                response_timeout=RPC_TIMEOUT_SECONDS,
            )
            return True
        except Exception as error:
            logger.warning(
                "Could not reach the customer's screen (%s): %s",
                method,
                type(error).__name__,
            )
            return False

    async def request(
        self,
        *,
        full_name: str | None,
        email: str | None,
        phone: str | None,
        company_name: str | None,
        use_account_email: bool | None,
        use_saved_phone: bool | None,
    ) -> str:
        """Put the details on the customer's screen for review. Returns guidance for Claude."""

        if not self.web:
            return (
                "NOT SHOWN: this call has no screen. Collect the details by voice, read them back "
                "and get a clear yes, as described in CUSTOMER DETAILS AND FOLLOW-UP."
            )

        profile = self.profile
        spoken_email = (email or "").strip().lower() or None
        account_email = profile.email if profile else None
        mismatch = bool(
            account_email
            and spoken_email
            and spoken_email != account_email
            and not use_account_email
        )

        if account_email and (use_account_email or not spoken_email):
            email_prefill = account_email  # the signed-in customer's own address
        else:
            email_prefill = (
                spoken_email or ""
            )  # a guest's, or a different one to choose between

        prefill = {
            "full_name": (full_name or "").strip()
            or (profile.name if profile else None)
            or "",
            "email": email_prefill,
            "phone": (
                profile.phone
                if (use_saved_phone and profile and profile.phone)
                else (phone or "").strip()
            )
            or "",
            "company_name": (company_name or "").strip()
            or (profile.company_name if profile else None)
            or "",
        }

        await self._drop_pending("replaced")
        self.confirmed = None  # anything shown again has to be confirmed again
        pending = Pending(confirmation_id=uuid.uuid4().hex, account_email=account_email)
        self.pending = pending

        shown = await self._rpc(
            SHOW_METHOD,
            {
                "confirmation_id": pending.confirmation_id,
                "prefill": prefill,
                "account_email": account_email,
                "email_differs": mismatch,
            },
        )
        if not shown:
            self.pending = None
            return (
                "NOT SHOWN: the confirmation card could not be sent to the customer's screen. Do NOT "
                "save or book anything. Apologise briefly, ask the customer to check their "
                "connection, and try showing it once more."
            )

        pending.timer = asyncio.get_running_loop().create_task(
            self._expire(pending.confirmation_id)
        )
        extra = (
            " The email they said differs from their account email: ask which address they want for "
            "the meeting invitation; the card shows both."
            if mismatch
            else ""
        )
        return (
            "SHOWN: the contact confirmation card is now on the customer's screen. Tell them, in their "
            "language, that you have displayed their contact information and ask them to check the "
            "email address and phone number and press Confirm details. Do NOT ask them to repeat or "
            "spell anything, and do not read the details out."
            + extra
            + " Keep answering their other "
            "questions while they check. You will be told when they confirm. Do not save or book until then."
        )

    async def show_booking(self, record: dict, *, service: str | None) -> None:
        """Show the real booking result on screen. Failure here never affects the booking."""

        body = record.get("body") or {}
        await self._rpc(
            BOOKING_METHOD,
            {
                "appointment_id": body.get("appointment_id"),
                "booking_status": body.get("booking_status"),
                "appointment_date": body.get("appointment_date"),
                "start_time": body.get("start_time"),
                "end_time": body.get("end_time"),
                "timezone": body.get("timezone"),
                "interested_service": service,
                "invitation_email": body.get("invitation_email"),
                "meet_url": body.get("meet_url"),
                "customer_invitation_status": body.get("customer_invitation_status"),
                "team_notification_status": body.get("team_notification_status"),
                "customer_email_status": body.get("customer_email_status"),
                "signed_in": self.profile is not None,
            },
        )

    # ---- browser -> agent -----------------------------------------------------------------------

    async def _on_submit(self, data: rtc.RpcInvocationData) -> str:
        try:
            return json.dumps(await self._handle_submit(data))
        except Exception:
            logger.error("Contact confirmation failed unexpectedly", exc_info=True)
            return json.dumps({"ok": False, "error": "failed"})

    async def _handle_submit(self, data: rtc.RpcInvocationData) -> dict:
        # LiveKit sets the caller; only this call's own web participant may answer.
        if data.caller_identity != self._identity:
            return {"ok": False, "error": "not_allowed"}
        try:
            payload = json.loads(data.payload)
            confirmation_id = str(payload["confirmation_id"])
        except (ValueError, KeyError, TypeError):
            return {"ok": False, "error": "bad_request"}

        if confirmation_id in self._answered:  # a repeat of an answer already handled
            return {
                "ok": True,
                "status": self._answered[confirmation_id],
                "repeat": True,
            }

        pending = self.pending
        if pending is None or pending.confirmation_id != confirmation_id:
            return {"ok": False, "error": "stale"}

        if payload.get("action") == "cancel":
            await self._close(pending, "cancelled")
            self._reply(
                "The customer closed the contact confirmation card without confirming. Ask what they would like to change. Do not save or book anything."
            )
            return {"ok": True, "status": "cancelled"}

        if (
            payload.get("action") != "confirm"
            or payload.get("details_correct") is not True
        ):
            return {
                "ok": False,
                "errors": {
                    "details_correct": "Tick the box to confirm your details are correct."
                },
            }

        full_name = str(payload.get("full_name") or "")
        other_email = str(payload.get("email") or "")
        use_account = (
            payload.get("email_choice") == "account"
            and pending.account_email is not None
        )
        chosen_email = pending.account_email if use_account else other_email

        values, errors = await self._validate(
            {
                "full_name": full_name,
                "email": chosen_email,
                "phone": str(payload.get("phone") or ""),
                "company_name": str(payload.get("company_name") or ""),
            }
        )
        if not full_name.strip():
            errors.setdefault("full_name", "Enter your full name.")
        if not chosen_email or not chosen_email.strip():
            errors.setdefault(
                "email", "An email address is needed for the meeting invitation."
            )
        if errors:
            return {"ok": False, "errors": errors}

        email = values["email"]
        # A signed-in customer stays identified by their account email; a different address is only
        # where the invitation goes.
        identity_email = pending.account_email or email
        invitation = email if email != identity_email else None
        self.confirmed = Confirmed(
            confirmation_id=confirmation_id,
            full_name=values["full_name"],
            email=identity_email,
            invitation_email=invitation,
            phone=values.get("phone"),
            company_name=values.get("company_name"),
        )
        await self._close(pending, "confirmed")
        self._reply(
            "The customer has confirmed their contact details on screen. Do NOT ask them to repeat, "
            "spell or re-confirm anything. Say so briefly in their language. Contact confirmation is "
            "not permission to store their details and not a booking: next, if you have not already, "
            "ask clearly whether they agree to you saving their contact details and sharing them with "
            "the team. Once they agree, call capture_customer_lead (their confirmed details are filled "
            "in for you), then check availability and ask for explicit confirmation of the time."
        )
        return {"ok": True, "status": "confirmed"}

    # ---- clean-up --------------------------------------------------------------------------------

    async def _close(self, pending: Pending, outcome: str) -> None:
        self._answered[pending.confirmation_id] = outcome
        if pending.timer:
            pending.timer.cancel()
        if self.pending is pending:
            self.pending = None

    async def _drop_pending(self, outcome: str) -> None:
        pending = self.pending
        if pending is None:
            return
        await self._close(pending, outcome)
        await self._rpc(CLOSE_METHOD, {"confirmation_id": pending.confirmation_id})

    async def _expire(self, confirmation_id: str) -> None:
        await asyncio.sleep(PENDING_SECONDS)
        pending = self.pending
        if pending is not None and pending.confirmation_id == confirmation_id:
            await self._close(pending, "expired")
            await self._rpc(CLOSE_METHOD, {"confirmation_id": confirmation_id})
            self._reply(
                "The contact confirmation card timed out without an answer. Ask whether the customer still wants to book a demonstration. Do not save or book anything."
            )

    def _on_disconnected(self, participant: Any) -> None:
        """The customer left: forget everything pending or confirmed for this call."""

        if getattr(participant, "identity", None) != self._identity:
            return
        pending = self.pending
        if pending is not None:
            self._answered[pending.confirmation_id] = "expired"
            if pending.timer:
                pending.timer.cancel()
        self.pending = None
        self.confirmed = None

    def _reply(self, instructions: str) -> None:
        try:
            if self._session is not None:
                self._session.generate_reply(instructions=instructions)
        except Exception:
            logger.warning("Could not continue the conversation after the confirmation")

    # ---- values used by the existing tools ------------------------------------------------------------

    def values_for_capture(self) -> dict[str, Any] | None:
        confirmed = self.confirmed
        if confirmed is None:
            return None
        return {
            "full_name": confirmed.full_name,
            "email": confirmed.email,
            "phone": confirmed.phone,
            "company_name": confirmed.company_name,
            "phone_confirmed": bool(confirmed.phone),
        }

    async def save_to_account(self, *, permission: bool) -> None:
        """After a lead is saved for a signed-in customer: store a new or changed phone and the
        company on THEIR linked customer. Never touches the login email, never throws."""

        confirmed, profile = self.confirmed, self.profile
        if not (self.web and confirmed and profile and permission and self.user_id):
            return
        body: dict[str, Any] = {"user_id": self.user_id, "contact_consent": True}
        if profile.customer_id:
            if confirmed.phone and confirmed.phone != profile.phone:
                body.update(phone=confirmed.phone, phone_confirmed=True)
            if (
                confirmed.company_name
                and confirmed.company_name != profile.company_name
            ):
                body["company_name"] = confirmed.company_name
            if len(body) > 2:
                status, _ = await self._call("POST", "/api/portal/contact", body=body)
                if status != 200:
                    logger.warning(
                        "The signed-in customer's details could not be updated (HTTP %s)",
                        status,
                    )
        await (
            self.load_profile()
        )  # a first booking has just created the linked customer
