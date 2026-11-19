"""On-screen contact confirmation, the signed-in profile and the booking card.

LiveKit is replaced by a fake room that records every RPC the agent sends and lets a test play
the browser; the backend is a stub. Nothing here touches a network, Google or a real customer.
"""

import asyncio
import json
import uuid
from datetime import date
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

import agent
import booking_service
import contact_confirmation as cc

KEY = "agent-key-for-tests-0123456789"
WEB = "web-1"
USER = str(uuid.uuid4())
ACCOUNT_EMAIL = "john.smith@gmail.com"
TODAY = date(2026, 11, 16)
BOOKED = {
    "success": True,
    "appointment_id": str(uuid.uuid4()),
    "booking_status": "confirmed",
    "appointment_date": "2026-11-17",
    "start_time": "14:00",
    "end_time": "14:30",
    "timezone": "Asia/Colombo",
    "google_event_id": "tfabc",
    "meet_url": "https://meet.google.com/aaa-bbbb-ccc",
    "customer_invitation_status": "sent",
    "team_notification_status": "sent",
    "invitation_email": None,
}
SAVE = {
    "full_name": "WRONG NAME",
    "permission_to_save_and_share": True,
    "details_confirmed_by_customer": True,
    "email": "wrong@example.com",
    "phone": "0000000000",
    "demo_requested": True,
}
BOOK = {
    "requested_date": "2026-11-17",
    "start_time": "14:00",
    "customer_confirmed_booking": True,
}


# ---- fakes ----------------------------------------------------------------------------------------------


class FakeLocalParticipant:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.handlers: dict[str, object] = {}
        self.fail = False

    async def perform_rpc(
        self, *, destination_identity, method, payload, response_timeout=None
    ):
        if self.fail:
            raise RuntimeError("unreachable")
        self.sent.append(
            {
                "to": destination_identity,
                "method": method,
                "payload": json.loads(payload),
            }
        )
        return "ok"

    def register_rpc_method(self, method, handler):
        self.handlers[method] = handler


class FakeRoom:
    def __init__(self) -> None:
        self.local_participant = FakeLocalParticipant()
        self.listeners: dict[str, list] = {}

    def on(self, event, callback):
        self.listeners.setdefault(event, []).append(callback)

    def emit(self, event, *args):
        for callback in self.listeners.get(event, []):
            callback(*args)


class FakeSession:
    def __init__(self) -> None:
        self.replies: list[str] = []

    def generate_reply(self, *, instructions):
        self.replies.append(instructions)


class FakeBrief:
    def __init__(self) -> None:
        self.instructions = "BASE"

    async def update_instructions(self, text):
        self.instructions = text


class Stub:
    def __init__(self) -> None:
        self.leads: list[dict] = []
        self.bookings: list[dict] = []
        self.contact_updates: list[dict] = []
        self.profile_requests: list[str] = []
        self.profile: dict | None = None
        self.book_body: dict = dict(BOOKED)
        self.validate_down = False


def normalise_phone(value: str):
    digits = "".join(c for c in value if c.isdigit())
    if value.strip().startswith("+") and len(digits) >= 8:
        return "+" + digits
    if digits.startswith("0") and len(digits) == 10:
        return "+94" + digits[1:]
    return None


@pytest.fixture
async def backend(monkeypatch):
    stub = Stub()

    async def validate(request: web.Request) -> web.Response:
        if stub.validate_down:
            return web.Response(status=503)
        body, values, errors = await request.json(), {}, {}
        if body.get("full_name"):
            values["full_name"] = " ".join(body["full_name"].split())
        if body.get("email"):
            e = body["email"].strip().lower()
            if "@" not in e or "." not in e.split("@")[-1] or e.startswith("@"):
                errors["email"] = "Enter a valid email address."
            else:
                values["email"] = e
        if body.get("phone"):
            p = normalise_phone(body["phone"])
            if p:
                values["phone"] = p
            else:
                errors["phone"] = "Enter a valid phone number."
        if body.get("company_name"):
            values["company_name"] = body["company_name"].strip()
        return web.json_response(
            {"success": True, "valid": not errors, "values": values, "errors": errors}
        )

    async def profile(request: web.Request) -> web.Response:
        stub.profile_requests.append(request.query["user_id"])
        if stub.profile is None:
            return web.json_response({"error": "user_not_found"}, status=404)
        return web.json_response(stub.profile)

    async def contact(request: web.Request) -> web.Response:
        stub.contact_updates.append(await request.json())
        return web.json_response({"success": True})

    async def lead(request: web.Request) -> web.Response:
        stub.leads.append(await request.json())
        return web.json_response(
            {
                "success": True,
                "customer_id": str(uuid.uuid4()),
                "lead_id": str(uuid.uuid4()),
                "lead_status": "demo_requested",
                "message": "ok",
                "notices": [],
            },
            status=201,
        )

    async def book(request: web.Request) -> web.Response:
        stub.bookings.append(await request.json())
        return web.json_response(stub.book_body, status=201)

    app = web.Application()
    app.router.add_post("/api/contacts/validate", validate)
    app.router.add_get("/api/portal/profile", profile)
    app.router.add_post("/api/portal/contact", contact)
    app.router.add_post("/api/leads/capture", lead)
    app.router.add_post("/api/calendar/book", book)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setenv(
        agent.BACKEND_API_URL_VARIABLE, str(server.make_url("")).rstrip("/")
    )
    monkeypatch.setenv(agent.AGENT_API_KEY_VARIABLE, KEY)
    monkeypatch.setattr(agent, "business_today", lambda: TODAY)
    yield stub
    await server.close()


class Call:
    """One call: an Assistant plus the fake room, session and browser."""

    def __init__(self, assistant, room, session, brief):
        self.assistant, self.room, self.session, self.brief = (
            assistant,
            room,
            session,
            brief,
        )
        self.contact = assistant.contact

    @property
    def sent(self):
        return self.room.local_participant.sent

    def shown(self):
        return [m for m in self.sent if m["method"] == "contact.show"]

    async def browser(self, caller=WEB, **payload):
        handler = self.room.local_participant.handlers["contact.submit"]
        reply = await handler(
            SimpleNamespace(caller_identity=caller, payload=json.dumps(payload))
        )
        return json.loads(reply)

    async def tool(self, name, **kwargs):
        if (
            name == "confirm_contact_on_screen"
        ):  # every parameter is required: empty means "not said"
            blank = {
                "full_name": "",
                "email": "",
                "phone": "",
                "company_name": "",
                "use_account_email": False,
                "use_saved_phone": False,
            }
            kwargs = {**blank, **kwargs}
        return await next(t for t in self.assistant.tools if t.id == name)(
            None, **kwargs
        )

    async def answer(self, **values):
        """The customer presses Confirm details with these values."""

        body = {
            "action": "confirm",
            "confirmation_id": self.contact.pending.confirmation_id,
            "details_correct": True,
        }
        body.update(values)
        return await self.browser(**body)


async def start_call(*, web_call=True, user_id=None, stub=None, profile=None):
    if stub is not None and profile is not None:
        stub.profile = profile
    assistant, room, session, brief = (
        agent.Assistant(),
        FakeRoom(),
        FakeSession(),
        FakeBrief(),
    )
    attributes = {"language": "en"}
    if web_call:
        attributes["client"] = "web"
    if user_id:
        attributes["user_id"] = user_id
    await assistant.contact.attach(
        room=room,
        participant=SimpleNamespace(identity=WEB),
        attributes=attributes,
        session=session,
        assistant=brief,
    )
    return Call(assistant, room, session, brief)


def account(phone=None, customer=True):
    return {
        "success": True,
        "user_id": USER,
        "name": "John Smith",
        "email": ACCOUNT_EMAIL,
        "email_verified": True,
        "customer": {
            "customer_id": str(uuid.uuid4()),
            "full_name": "John Smith",
            "phone": phone,
            "phone_confirmed": bool(phone),
            "company_name": "Smith Hotels",
        }
        if customer
        else None,
    }


async def confirm_as_guest(call):
    await call.tool(
        "confirm_contact_on_screen",
        full_name="John Smith",
        email="john@example.com",
        phone="077 123 4567",
    )
    return await call.answer(
        full_name="John Smith",
        email="john@example.com",
        phone="077 123 4567",
        company_name="",
    )


# ---- 1 to 4. a guest confirms, corrects and is rejected ------------------------------------------------------------


async def test_a_guest_sees_the_details_and_confirms_them(backend):
    call = await start_call()

    guidance = await call.tool(
        "confirm_contact_on_screen",
        full_name="John Smith",
        email="john@example.com",
        phone="077 123 4567",
    )

    shown = call.shown()
    assert (
        guidance.startswith("SHOWN") and len(shown) == 1 and shown[0]["to"] == WEB
    )  # only to this participant
    assert shown[0]["payload"]["prefill"] == {
        "full_name": "John Smith",
        "email": "john@example.com",
        "phone": "077 123 4567",
        "company_name": "",
    }
    assert (
        shown[0]["payload"]["account_email"] is None
        and "Do NOT ask them to repeat" in guidance
    )

    result = await call.answer(
        full_name="John Smith",
        email="john@example.com",
        phone="077 123 4567",
        company_name="",
    )

    assert result == {"ok": True, "status": "confirmed"}
    assert (
        call.contact.confirmed.email == "john@example.com"
        and call.contact.confirmed.phone == "+94771234567"
    )
    assert (
        len(call.session.replies) == 1
        and "not permission to store" in call.session.replies[0]
    )


async def test_the_confirmed_details_not_claudes_are_what_gets_saved(backend):
    call = await start_call()
    await confirm_as_guest(call)

    saved = await call.tool("capture_customer_lead", **SAVE)

    assert saved.startswith("SAVED")
    sent = backend.leads[0]
    assert (
        sent["full_name"],
        sent["email"],
        sent["phone"],
        sent["phone_confirmed"],
    ) == (
        "John Smith",
        "john@example.com",
        "+94771234567",
        True,
    )
    assert "wrong" not in json.dumps(sent).lower() and sent["contact_consent"] is True


async def test_a_misheard_email_is_corrected_on_screen_and_the_correction_is_used(
    backend,
):
    call = await start_call()
    await call.tool(
        "confirm_contact_on_screen", full_name="John Smith", email="jon@exmple.com"
    )

    await call.answer(
        full_name="John Smith", email="john@example.com", phone="", company_name=""
    )
    await call.tool("capture_customer_lead", **SAVE)

    assert (
        backend.leads[0]["email"] == "john@example.com"
        and "phone" not in backend.leads[0]
    )


async def test_a_misheard_phone_is_corrected_and_normalised(backend):
    call = await start_call()
    await call.tool(
        "confirm_contact_on_screen",
        full_name="John Smith",
        email="john@example.com",
        phone="077 123 4568",
    )

    await call.answer(
        full_name="John Smith",
        email="john@example.com",
        phone="+44 20 7946 0958",
        company_name="",
    )
    await call.tool("capture_customer_lead", **SAVE)

    assert backend.leads[0]["phone"] == "+442079460958"


@pytest.mark.parametrize("field", ["email", "phone"])
async def test_an_invalid_detail_is_rejected_and_the_card_stays_open(backend, field):
    call = await start_call()
    await call.tool(
        "confirm_contact_on_screen",
        full_name="John Smith",
        email="john@example.com",
        phone="077 123 4567",
    )
    values = {
        "full_name": "John Smith",
        "email": "john@example.com",
        "phone": "077 123 4567",
        "company_name": "",
    }
    values[field] = {"email": "not-an-email", "phone": "12"}[field]

    result = await call.answer(**values)

    assert result["ok"] is False and field in result["errors"]
    assert (
        call.contact.confirmed is None
        and call.contact.pending is not None
        and call.session.replies == []
    )
    assert (await call.tool("capture_customer_lead", **SAVE)).startswith("NOT SAVED")


async def test_the_checkbox_and_an_email_are_required(backend):
    call = await start_call()
    await call.tool(
        "confirm_contact_on_screen", full_name="John Smith", email="john@example.com"
    )

    unticked = await call.answer(
        details_correct=False, full_name="John", email="john@example.com"
    )
    no_email = await call.answer(full_name="John Smith", email="")

    assert (
        "details_correct" in unticked["errors"]
        and "email" in no_email["errors"]
        and call.contact.confirmed is None
    )


async def test_when_the_backend_cannot_validate_nothing_is_confirmed(backend):
    call = await start_call()
    await call.tool(
        "confirm_contact_on_screen", full_name="John Smith", email="john@example.com"
    )
    backend.validate_down = True

    result = await call.answer(full_name="John Smith", email="john@example.com")

    assert result["ok"] is False and call.contact.confirmed is None


# ---- 5 and 6. cancel, disconnect and timeout -----------------------------------------------------------------------------


async def test_cancelling_confirms_nothing_and_blocks_saving_and_booking(backend):
    call = await start_call()
    await call.tool(
        "confirm_contact_on_screen", full_name="John Smith", email="john@example.com"
    )

    result = await call.browser(
        action="cancel", confirmation_id=call.contact.pending.confirmation_id
    )

    assert (
        result == {"ok": True, "status": "cancelled"}
        and call.contact.pending is None
        and call.contact.confirmed is None
    )
    assert "without confirming" in call.session.replies[0]
    assert (await call.tool("capture_customer_lead", **SAVE)).startswith("NOT SAVED")
    assert backend.leads == []


async def test_a_disconnect_while_pending_forgets_everything(backend):
    call = await start_call()
    await call.tool(
        "confirm_contact_on_screen", full_name="John Smith", email="john@example.com"
    )
    stale_id = call.contact.pending.confirmation_id

    call.room.emit("participant_disconnected", SimpleNamespace(identity=WEB))
    late = await call.browser(
        action="confirm",
        confirmation_id=stale_id,
        details_correct=True,
        full_name="John Smith",
        email="john@example.com",
    )

    assert call.contact.pending is None and call.contact.confirmed is None
    assert (
        late.get("repeat") is True and call.session.replies == []
    )  # recorded as expired, nothing continues


async def test_someone_elses_disconnect_changes_nothing(backend):
    call = await start_call()
    await call.tool(
        "confirm_contact_on_screen", full_name="John Smith", email="john@example.com"
    )

    call.room.emit("participant_disconnected", SimpleNamespace(identity="web-other"))

    assert call.contact.pending is not None


async def test_an_unanswered_confirmation_expires_and_is_closed_on_screen(
    backend, monkeypatch
):
    monkeypatch.setattr(cc, "PENDING_SECONDS", 0.05)
    call = await start_call()
    await call.tool(
        "confirm_contact_on_screen", full_name="John Smith", email="john@example.com"
    )
    cid = call.contact.pending.confirmation_id

    await asyncio.sleep(0.25)
    late = await call.browser(
        action="confirm",
        confirmation_id=cid,
        details_correct=True,
        full_name="John Smith",
        email="john@example.com",
    )

    assert (
        call.contact.pending is None
        and call.contact.confirmed is None
        and late.get("repeat") is True
    )
    assert any(m["method"] == "contact.close" for m in call.sent)


# ---- 12 and 13. nobody else, nothing stale, nothing twice -----------------------------------------------------------------------


async def test_only_this_calls_web_participant_can_answer(backend):
    call = await start_call()
    await call.tool(
        "confirm_contact_on_screen", full_name="John Smith", email="john@example.com"
    )

    stranger = await call.browser(
        caller="web-evil",
        action="confirm",
        confirmation_id=call.contact.pending.confirmation_id,
        details_correct=True,
        full_name="Evil",
        email="evil@example.com",
    )

    assert (
        stranger == {"ok": False, "error": "not_allowed"}
        and call.contact.confirmed is None
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"action": "confirm", "confirmation_id": "made-up", "details_correct": True},
        {"action": "confirm"},
        {"nonsense": 1},
    ],
)
async def test_stale_unknown_and_malformed_answers_are_refused(backend, payload):
    call = await start_call()
    await call.tool(
        "confirm_contact_on_screen", full_name="John Smith", email="john@example.com"
    )

    result = await call.browser(**payload)

    assert (
        result["ok"] is False
        and call.contact.confirmed is None
        and call.contact.pending is not None
    )


async def test_a_repeated_confirmation_does_not_repeat_anything(backend):
    call = await start_call()
    first = await confirm_as_guest(call)
    cid = call.contact.confirmed.confirmation_id

    again = await call.browser(
        action="confirm",
        confirmation_id=cid,
        details_correct=True,
        full_name="Someone Else",
        email="other@example.com",
    )
    await call.tool("capture_customer_lead", **SAVE)
    await call.tool("capture_customer_lead", **SAVE)

    assert first["status"] == "confirmed" and again == {
        "ok": True,
        "status": "confirmed",
        "repeat": True,
    }
    assert (
        call.contact.confirmed.full_name == "John Smith"
        and len(call.session.replies) == 1
    )
    assert len(backend.leads) == 1  # the same details are saved once


async def test_showing_the_card_again_replaces_the_old_one_and_asks_again(backend):
    call = await start_call()
    await confirm_as_guest(call)
    old = call.contact.confirmed.confirmation_id

    await call.tool(
        "confirm_contact_on_screen", full_name="John Smith", email="new@example.com"
    )

    assert (
        call.contact.confirmed is None and call.contact.pending.confirmation_id != old
    )
    stale = await call.browser(
        action="confirm",
        confirmation_id=old,
        details_correct=True,
        full_name="X Y",
        email="x@example.com",
    )
    assert stale.get("repeat") is True and call.contact.confirmed is None


async def test_each_call_has_its_own_state(backend):
    one, two = await start_call(), await start_call()
    await confirm_as_guest(one)

    assert one.contact.confirmed is not None and two.contact.confirmed is None
    assert (await two.tool("capture_customer_lead", **SAVE)).startswith("NOT SAVED")


# ---- no bypass on a website call, unchanged console behaviour --------------------------------------------------------------------


async def test_if_the_screen_cannot_be_reached_nothing_is_bypassed(backend):
    call = await start_call()
    call.room.local_participant.fail = True

    guidance = await call.tool(
        "confirm_contact_on_screen", full_name="John Smith", email="john@example.com"
    )

    assert (
        guidance.startswith("NOT SHOWN")
        and "Do NOT save or book" in guidance
        and call.contact.pending is None
    )
    assert (await call.tool("capture_customer_lead", **SAVE)).startswith(
        "NOT SAVED"
    ) and backend.leads == []


async def test_booking_needs_the_on_screen_confirmation_on_a_website_call(backend):
    call = await start_call()
    call.assistant._customer_id, call.assistant._lead_id = (
        str(uuid.uuid4()),
        str(uuid.uuid4()),
    )

    result = await call.tool("book_demo_appointment", **BOOK)

    assert (
        result.startswith("NOT BOOKED")
        and "confirmed their contact details on screen" in result
    )
    assert backend.bookings == []


async def test_without_a_website_token_the_console_flow_is_unchanged(backend):
    call = await start_call(web_call=False)

    shown = await call.tool("confirm_contact_on_screen", full_name="John Smith")
    saved = await call.tool(
        "capture_customer_lead",
        **{
            **SAVE,
            "full_name": "John Smith",
            "email": "john@example.com",
            "phone": None,
        },
    )

    assert (
        shown.startswith("NOT SHOWN") and "read them back" in shown and call.sent == []
    )
    assert saved.startswith("SAVED") and backend.leads[0]["email"] == "john@example.com"


# ---- 7 to 10. a signed-in customer ------------------------------------------------------------------------------------------------


async def test_a_signed_in_customer_uses_the_account_email_without_spelling_it(backend):
    call = await start_call(
        user_id=USER, stub=backend, profile=account(phone="+94774564567")
    )

    guidance = await call.tool(
        "confirm_contact_on_screen", use_account_email=True, use_saved_phone=True
    )

    assert backend.profile_requests == [USER]
    notes = call.brief.instructions
    assert "ending in 4567" in notes and "never ask them to spell it" in notes
    assert ACCOUNT_EMAIL not in notes and "+94774564567" not in notes
    payload = call.shown()[0]["payload"]
    assert (
        payload["prefill"]["email"] == ACCOUNT_EMAIL
        and payload["prefill"]["phone"] == "+94774564567"
    )
    assert (
        payload["prefill"]["full_name"] == "John Smith"
        and payload["account_email"] == ACCOUNT_EMAIL
    )
    assert payload["email_differs"] is False and "differs" not in guidance

    await call.answer(
        email_choice="account",
        full_name="John Smith",
        email="",
        phone="+94774564567",
        company_name="Smith Hotels",
    )

    assert (call.contact.confirmed.email, call.contact.confirmed.invitation_email) == (
        ACCOUNT_EMAIL,
        None,
    )


async def test_a_signed_in_customer_without_a_saved_phone_is_asked_for_one(backend):
    call = await start_call(user_id=USER, stub=backend, profile=account(phone=None))

    assert (
        "No phone number is saved" in call.brief.instructions
        and "ending in" not in call.brief.instructions
    )
    await call.tool(
        "confirm_contact_on_screen", use_account_email=True, phone="077 123 4567"
    )
    await call.answer(
        email_choice="account",
        full_name="John Smith",
        phone="077 123 4567",
        company_name="Smith Hotels",
    )
    await call.tool("capture_customer_lead", **SAVE)

    assert (
        backend.leads[0]["email"] == ACCOUNT_EMAIL
        and backend.leads[0]["phone"] == "+94771234567"
    )
    # The authorised update of the customer linked to this account (never of the login email).
    assert backend.contact_updates[0] == {
        "user_id": USER,
        "contact_consent": True,
        "phone": "+94771234567",
        "phone_confirmed": True,
    }


async def test_a_different_spoken_email_is_a_choice_and_never_replaces_the_account_email(
    backend,
):
    call = await start_call(
        user_id=USER, stub=backend, profile=account(phone="+94774564567")
    )

    guidance = await call.tool(
        "confirm_contact_on_screen", email="john@company.com", use_saved_phone=True
    )

    payload = call.shown()[0]["payload"]
    assert (
        payload["email_differs"] is True and payload["account_email"] == ACCOUNT_EMAIL
    )
    assert (
        payload["prefill"]["email"] == "john@company.com"
        and "which address" in guidance
    )

    await call.answer(
        email_choice="other",
        full_name="John Smith",
        email="John@Company.com",
        phone="+94774564567",
        company_name="Smith Hotels",
    )
    await call.tool("capture_customer_lead", **SAVE)

    assert (
        call.contact.confirmed.invitation_email == "john@company.com"
        and call.contact.confirmed.email == ACCOUNT_EMAIL
    )
    assert backend.leads[0]["email"] == ACCOUNT_EMAIL  # who the customer is: unchanged
    assert all("email" not in update for update in backend.contact_updates)


async def test_the_chosen_invitation_email_and_confirmed_details_go_into_the_booking(
    backend,
):
    call = await start_call(user_id=USER, stub=backend, profile=account())
    await call.tool("confirm_contact_on_screen", email="john@company.com")
    await call.answer(
        email_choice="other",
        full_name="John Smith",
        email="john@company.com",
        phone="",
        company_name="",
    )
    await call.tool(
        "capture_customer_lead", **{**SAVE, "interested_service": "ai_voice_agents"}
    )
    backend.book_body = {**BOOKED, "invitation_email": "john@company.com"}

    result = await call.tool("book_demo_appointment", **BOOK)

    assert result.startswith("BOOKED")
    sent = backend.bookings[0]
    assert (
        sent["invitation_email"] == "john@company.com"
        and sent["customer_id"] == call.assistant._customer_id
    )
    assert "email" not in sent  # the booking never carries a replacement login email


async def test_a_guest_booking_carries_the_exact_email_confirmed_on_screen(backend):
    call = await start_call()
    await confirm_as_guest(call)
    await call.tool(
        "capture_customer_lead", **SAVE
    )  # Claude's own (wrong) email in SAVE is ignored

    await call.tool("book_demo_appointment", **BOOK)

    assert backend.bookings[0]["invitation_email"] == "john@example.com"
    assert "wrong@example.com" not in json.dumps(backend.bookings[0])


async def test_a_registered_customer_booking_carries_the_account_email_not_a_stale_record_email(
    backend,
):
    call = await start_call(user_id=USER, stub=backend, profile=account())
    await call.tool(
        "confirm_contact_on_screen", use_account_email=True, phone="077 123 4567"
    )
    await call.answer(
        email_choice="account",
        full_name="John Smith",
        phone="077 123 4567",
        company_name="",
    )
    await call.tool("capture_customer_lead", **SAVE)

    await call.tool("book_demo_appointment", **BOOK)

    # The booking names the confirmed address itself, so it can never fall back to whatever email an
    # older customer record (matched by phone) happens to hold.
    assert backend.bookings[0]["invitation_email"] == ACCOUNT_EMAIL


async def test_a_speech_misrecognised_email_is_replaced_by_the_confirmed_account_email(
    backend,
):
    call = await start_call(user_id=USER, stub=backend, profile=account())
    await call.tool(
        "confirm_contact_on_screen",
        email="jjohn.smith@gmail.com",
        use_account_email=True,
    )  # as heard
    assert (
        call.shown()[0]["payload"]["prefill"]["email"] == ACCOUNT_EMAIL
    )  # the exact account email, not the spoken one
    await call.answer(
        email_choice="account", full_name="John Smith", phone="", company_name=""
    )
    await call.tool(
        "capture_customer_lead", **{**SAVE, "email": "jjohn.smith@gmail.com"}
    )

    await call.tool("book_demo_appointment", **BOOK)

    assert (
        backend.leads[0]["email"] == ACCOUNT_EMAIL
        and backend.bookings[0]["invitation_email"] == ACCOUNT_EMAIL
    )


async def test_a_corrected_email_on_screen_is_the_one_booked(backend):
    call = await start_call()
    await call.tool(
        "confirm_contact_on_screen", full_name="John Smith", email="jon@exmple.com"
    )
    await call.answer(
        full_name="John Smith", email="john@example.com", phone="", company_name=""
    )
    await call.tool("capture_customer_lead", **SAVE)

    await call.tool("book_demo_appointment", **BOOK)

    assert backend.bookings[0]["invitation_email"] == "john@example.com"


# ---- identity comes only from the signed token --------------------------------------------------------------------------------------------


async def test_a_guest_never_triggers_a_profile_lookup_even_if_a_known_email_is_spoken(
    backend,
):
    backend.profile = account(phone="+94774564567")
    call = await start_call()  # no user id in the token

    await call.tool(
        "confirm_contact_on_screen",
        full_name="John Smith",
        email=ACCOUNT_EMAIL,
        phone="077 123 4567",
    )

    assert backend.profile_requests == [] and call.contact.profile is None
    assert (
        call.shown()[0]["payload"]["account_email"] is None
        and "4567" not in call.brief.instructions
    )


async def test_a_malformed_user_id_in_the_token_is_ignored(backend):
    backend.profile = account()
    call = await start_call(user_id="1; drop table users")

    assert backend.profile_requests == [] and call.contact.profile is None


async def test_a_failed_profile_lookup_leaves_a_normal_guest_style_call(backend):
    call = await start_call(user_id=USER, stub=backend, profile=None)

    assert call.contact.profile is None and call.brief.instructions == "BASE"
    assert (
        await call.tool(
            "confirm_contact_on_screen",
            full_name="John Smith",
            email="john@example.com",
        )
    ).startswith("SHOWN")


# ---- 14 and 15. the booking card ---------------------------------------------------------------------------------------------------------


async def test_a_successful_booking_is_shown_on_screen_from_the_real_result(backend):
    call = await start_call(user_id=USER, stub=backend, profile=account())
    await call.tool(
        "confirm_contact_on_screen", use_account_email=True, phone="077 123 4567"
    )
    await call.answer(
        email_choice="account",
        full_name="John Smith",
        phone="077 123 4567",
        company_name="",
    )
    await call.tool(
        "capture_customer_lead", **{**SAVE, "interested_service": "ai_voice_agents"}
    )
    backend.book_body = {**BOOKED, "invitation_email": ACCOUNT_EMAIL}

    await call.tool("book_demo_appointment", **BOOK)

    card = [m for m in call.sent if m["method"] == "booking.show"]
    assert len(card) == 1 and card[0]["to"] == WEB
    assert card[0]["payload"] == {
        "appointment_id": BOOKED["appointment_id"],
        "booking_status": "confirmed",
        "appointment_date": "2026-11-17",
        "start_time": "14:00",
        "end_time": "14:30",
        "timezone": "Asia/Colombo",
        "interested_service": "ai_voice_agents",
        "invitation_email": ACCOUNT_EMAIL,
        "meet_url": BOOKED["meet_url"],
        "customer_invitation_status": "sent",
        "team_notification_status": "sent",
        "customer_email_status": None,
        "signed_in": True,
    }


async def test_a_failed_team_email_still_shows_the_confirmed_booking(backend):
    call = await start_call()
    await confirm_as_guest(call)
    await call.tool("capture_customer_lead", **SAVE)
    backend.book_body = {**BOOKED, "team_notification_status": "failed"}

    result = await call.tool("book_demo_appointment", **BOOK)

    card = next(m for m in call.sent if m["method"] == "booking.show")["payload"]
    assert result.startswith("BOOKED") and "Do NOT say the team was notified" in result
    assert (
        card["booking_status"] == "confirmed"
        and card["team_notification_status"] == "failed"
    )
    assert card["signed_in"] is False


async def test_nothing_is_shown_when_the_booking_did_not_happen(backend, monkeypatch):
    call = await start_call()
    await confirm_as_guest(call)
    await call.tool("capture_customer_lead", **SAVE)

    async def refused(base_url, api_key, payload, record=None):
        return agent.booking_guidance(409, {"error": "slot_unavailable"})

    monkeypatch.setattr(booking_service, "post_booking", refused)
    result = await call.tool("book_demo_appointment", **BOOK)

    assert result.startswith("NOT BOOKED") and not [
        m for m in call.sent if m["method"] == "booking.show"
    ]


async def test_a_card_that_cannot_be_sent_never_changes_the_booking_result(backend):
    call = await start_call()
    await confirm_as_guest(call)
    await call.tool("capture_customer_lead", **SAVE)
    call.room.local_participant.fail = True

    result = await call.tool("book_demo_appointment", **BOOK)

    assert result.startswith("BOOKED") and len(backend.bookings) == 1


# ---- instructions ----------------------------------------------------------------------------------------------------------------------------


def test_the_instructions_keep_confirmation_consent_and_booking_separate():
    text = " ".join(agent.Assistant().instructions.split())

    for phrase in (
        "confirm_contact_on_screen",
        "NOT permission to save their details and NOT a booking",
        "never try to retype them",
        "never translated",
    ):
        assert phrase in text, phrase


def test_the_tools_stay_within_claudes_limit_on_optional_parameters():
    """Claude's API refuses a request whose tools have more than 16 optional (nullable)
    parameters in total, which would break EVERY turn. A new tool once crossed this limit."""

    from livekit.agents import llm

    tools = llm.ToolContext(agent.Assistant().tools).parse_function_tools(
        "anthropic", strict=True
    )

    def unions(node) -> int:
        if isinstance(node, dict):
            own = 1 if (isinstance(node.get("type"), list) or "anyOf" in node) else 0
            return own + sum(unions(value) for value in node.values())
        if isinstance(node, list):
            return sum(unions(value) for value in node)
        return 0

    total = sum(unions(tool["input_schema"]) for tool in tools)
    mine = next(t for t in tools if t["name"] == "confirm_contact_on_screen")

    assert total <= 16, (
        f"{total} optional parameters across the tools; Claude allows 16"
    )
    assert (
        unions(mine["input_schema"]) == 0 and len(mine["input_schema"]["required"]) == 6
    )
