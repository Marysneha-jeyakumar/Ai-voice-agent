"""book_demo_appointment, and the contact confirmation the booking depends on.

A stub backend stands in for POST /api/leads/capture and POST /api/calendar/book. No
Claude, Google or database is involved.
"""

import asyncio
import json
import uuid
from datetime import date

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from livekit.agents import llm
from test_lead_capture_tool import schema_problems

import agent
import booking_service

KEY = "agent-key-for-tests-0123456789"
CUSTOMER, LEAD = str(uuid.uuid4()), str(uuid.uuid4())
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
}


class Stub:
    def __init__(self) -> None:
        self.leads: list[dict] = []
        self.bookings: list[dict] = []
        self.replies: list[tuple[int, object]] = []
        self.delay = 0.0

    def queue(self, status: int, body: object) -> None:
        self.replies.append((status, body))


@pytest.fixture
async def backend(monkeypatch):
    stub = Stub()

    async def lead(request: web.Request) -> web.Response:
        stub.leads.append(await request.json())
        return web.json_response(
            {
                "success": True,
                "customer_id": CUSTOMER,
                "lead_id": LEAD,
                "lead_status": "demo_requested",
                "message": "ok",
                "notices": [],
            },
            status=201,
        )

    async def book(request: web.Request) -> web.Response:
        stub.bookings.append(
            {
                "json": await request.json(),
                "key": request.headers.get("x-agent-api-key"),
            }
        )
        if stub.delay:
            await asyncio.sleep(stub.delay)
        status, body = stub.replies.pop(0) if stub.replies else (201, BOOKED)
        if isinstance(body, str):
            return web.Response(status=status, text=body, content_type="text/html")
        return web.json_response(body, status=status)

    app = web.Application()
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


def tool(assistant, name):
    return next(t for t in assistant.tools if t.id == name)


async def save_details(assistant, **overrides):
    values = {
        "full_name": "John Smith",
        "permission_to_save_and_share": True,
        "details_confirmed_by_customer": True,
        "email": "john.smith@example.com",
        "phone": "+94771234567",
        "phone_confirmed": True,
        "demo_requested": True,
    }
    values.update(overrides)
    return await tool(assistant, "capture_customer_lead")(None, **values)


async def book(assistant, day="2026-11-17", at="14:00", confirmed=True):
    return await tool(assistant, "book_demo_appointment")(
        None, requested_date=day, start_time=at, customer_confirmed_booking=confirmed
    )


# ---- booking ---------------------------------------------------------------------------------------


async def test_a_confirmed_time_is_booked_with_the_saved_customer_and_lead(backend):
    assistant = agent.Assistant()
    await save_details(assistant)

    result = await book(assistant)

    sent = backend.bookings[0]
    assert sent["key"] == KEY
    assert sent["json"]["customer_id"] == CUSTOMER and sent["json"]["lead_id"] == LEAD
    assert sent["json"]["selected_start"] == "2026-11-17T14:00:00"
    assert sent["json"]["timezone"] == "Asia/Colombo"
    uuid.UUID(sent["json"]["idempotency_key"])
    assert (
        result.startswith("BOOKED")
        and "Tuesday 2026-11-17 from 2:00 PM to 2:30 PM" in result
    )
    assert "accepted a request to send the invitation" in result
    assert "never that it arrived in their inbox" in result
    assert "team has been notified" in result
    assert "meet.google.com" not in result  # the link is never read aloud


async def test_nothing_is_booked_without_an_explicit_yes(backend):
    assistant = agent.Assistant()
    await save_details(assistant)

    result = await book(assistant, confirmed=False)

    assert result.startswith("NOT BOOKED") and "shall I confirm" in result
    assert backend.bookings == []


async def test_nothing_is_booked_before_the_customer_details_are_saved(backend):
    result = await book(agent.Assistant())

    assert result.startswith("NOT BOOKED") and "capture_customer_lead" in result
    assert backend.bookings == []


@pytest.mark.parametrize(
    ("day", "at"),
    [
        ("tomorrow", "14:00"),
        ("2026-11-17", "2 pm"),
        ("2026-11-17", "25:00"),
        ("2026-11-15", "10:00"),
        ("", ""),
        ("2026-13-01", "10:00"),
    ],
)
async def test_an_unclear_or_past_time_is_not_sent(backend, day, at):
    assistant = agent.Assistant()
    await save_details(assistant)

    result = await book(assistant, day=day, at=at)

    assert result.startswith("NOT BOOKED") and backend.bookings == []


async def test_a_retry_of_the_same_booking_reuses_the_idempotency_key(backend):
    assistant = agent.Assistant()
    await save_details(assistant)
    backend.queue(
        503,
        {
            "success": False,
            "error": "calendar_unavailable",
            "booking_status": "pending",
        },
    )

    first = await book(assistant)
    second = await book(assistant)
    other = await book(assistant, at="15:00")

    keys = [b["json"]["idempotency_key"] for b in backend.bookings]
    assert keys[0] == keys[1] != keys[2]
    assert first.startswith("NOT BOOKED") and "same date and time is safe" in first
    assert second.startswith("BOOKED") and other.startswith("BOOKED")


# ---- honest results ----------------------------------------------------------------------------------------


async def test_a_taken_time_sends_the_agent_back_to_the_availability_tool(backend):
    assistant = agent.Assistant()
    await save_details(assistant)
    backend.queue(
        409, {"success": False, "error": "slot_unavailable", "message": "raw text"}
    )

    result = await book(assistant)

    assert result.startswith("NOT BOOKED") and "no longer available" in result
    assert "check_demo_availability" in result and "raw text" not in result


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (503, {"success": False, "error": "calendar_unavailable"}),
        (503, {"success": False, "error": "calendar_not_authorized"}),
        (502, {"success": False, "error": "meet_failed"}),
        (500, {"success": False, "error": "internal_error"}),
        (401, {"success": False, "error": "unauthorized"}),
        (404, {"success": False, "error": "customer_not_found"}),
        (200, "<html>nope</html>"),
        (201, {"success": True, "booking_status": "pending"}),
        (
            201,
            {"success": True, "booking_status": "confirmed"},
        ),  # no date: cannot be read
    ],
)
async def test_failures_never_claim_a_booking_or_an_email(backend, status, body):
    assistant = agent.Assistant()
    await save_details(assistant)
    backend.queue(status, body)

    result = await book(assistant)

    assert result.startswith("NOT BOOKED")
    assert "Never say or imply that the demonstration is booked" in result
    for leak in ("calendar_", "Google", "HTTP", "meet.google"):
        assert leak not in result


async def test_a_failed_invitation_or_team_email_is_never_claimed(backend):
    assistant = agent.Assistant()
    await save_details(assistant)
    backend.queue(
        201,
        {
            **BOOKED,
            "customer_invitation_status": "failed",
            "team_notification_status": "failed",
        },
    )

    result = await book(assistant)

    assert result.startswith("BOOKED")
    assert "Do NOT say an invitation or email was sent" in result
    assert "Do NOT say the team was notified" in result
    assert "has been sent" not in result and "has been notified" not in result


async def test_a_calendar_owner_is_told_the_meeting_is_on_their_calendar(backend):
    assistant = agent.Assistant()
    await save_details(assistant)
    backend.queue(201, {**BOOKED, "customer_invitation_status": "on_calendar"})

    result = await book(assistant)

    assert result.startswith("BOOKED")
    assert "no separate email is sent" in result
    assert "Do NOT say an email or invitation was sent" in result
    assert "accepted a request" not in result


async def test_a_sent_customer_confirmation_email_may_be_mentioned(backend):
    assistant = agent.Assistant()
    await save_details(assistant)
    backend.queue(201, {**BOOKED, "customer_email_status": "sent"})

    assert "confirmation email with the details was also sent" in await book(assistant)


async def test_a_missing_email_tells_the_agent_to_collect_it(backend):
    assistant = agent.Assistant()
    await save_details(assistant, email=None)
    backend.queue(422, {"success": False, "error": "email_required"})

    result = await book(assistant)

    assert "no email address" in result and "read it back" in result


async def test_a_timeout_is_reported_as_possibly_booked_and_safe_to_retry(
    backend, monkeypatch
):
    import httpx

    assistant = agent.Assistant()
    await save_details(assistant)
    monkeypatch.setattr(booking_service, "BOOKING_TIMEOUT", httpx.Timeout(0.2))
    backend.delay = 1.0

    result = await book(assistant)

    assert (
        "not certain" in result and "safe" in result and result.startswith("NOT BOOKED")
    )


async def test_an_unreachable_backend_is_not_a_booking(monkeypatch):
    monkeypatch.setenv(agent.BACKEND_API_URL_VARIABLE, "http://127.0.0.1:9")
    monkeypatch.setenv(agent.AGENT_API_KEY_VARIABLE, KEY)
    monkeypatch.setattr(agent, "business_today", lambda: TODAY)
    assistant = agent.Assistant()
    assistant._customer_id, assistant._lead_id = CUSTOMER, LEAD

    assert (await book(assistant)).startswith("NOT BOOKED")


# ---- contact confirmation ------------------------------------------------------------------------------------


async def test_a_confirmed_phone_is_sent_as_confirmed(backend):
    assistant = agent.Assistant()

    await save_details(assistant)

    assert (
        backend.leads[0]["phone"] == "+94771234567"
        and backend.leads[0]["phone_confirmed"] is True
    )


async def test_an_unconfirmed_phone_is_not_marked_confirmed(backend):
    await save_details(agent.Assistant(), phone_confirmed=False)
    await save_details(agent.Assistant(), phone_confirmed=None, full_name="Kamal Silva")

    assert all("phone_confirmed" not in lead for lead in backend.leads)


async def test_a_confirmation_without_a_number_is_not_sent(backend):
    await save_details(agent.Assistant(), phone=None, phone_confirmed=True)

    assert "phone" not in backend.leads[0] and "phone_confirmed" not in backend.leads[0]


async def test_a_customer_who_skips_the_phone_can_still_book_with_email(backend):
    assistant = agent.Assistant()
    await save_details(assistant, phone=None, phone_confirmed=False)

    assert (await book(assistant)).startswith("BOOKED")


async def test_a_corrected_number_is_a_new_save_with_its_own_confirmation(backend):
    assistant = agent.Assistant()
    await save_details(assistant, phone="+94771234567")
    await save_details(assistant, phone="+94771234568")

    assert [lead["phone"] for lead in backend.leads] == ["+94771234567", "+94771234568"]


# ---- the instructions and the schema ---------------------------------------------------------------------------


def test_the_instructions_describe_the_confirmation_rules():
    text = " ".join(agent.Assistant().instructions.split())

    for phrase in (
        "digit by digit",
        "never guess",
        "After two failed attempts",
        "Never call it verified by a code",
        "phone_confirmed true only",
        "john at example dot",
        "Choosing a time is NOT",
    ):
        assert phrase in text, phrase


def test_the_booking_tool_schema_is_valid_for_claude():
    tools = llm.ToolContext(agent.Assistant().tools).parse_function_tools(
        "anthropic", strict=True
    )
    mine = next(t for t in tools if t["name"] == "book_demo_appointment")

    assert schema_problems(mine["input_schema"], mine["name"]) == []
    assert "enum" not in json.dumps(mine["input_schema"])
    assert set(mine["input_schema"]["required"]) == {
        "requested_date",
        "start_time",
        "customer_confirmed_booking",
    }
    for tool_schema in tools:
        assert schema_problems(tool_schema["input_schema"], tool_schema["name"]) == []


# ---- interruptions never cancel a write half-way ---------------------------------------------------


class WriteContext:
    """Stands in for livekit's RunContext: records whether the turn was made uninterruptible."""

    def __init__(self, error: Exception | None = None) -> None:
        self.calls = 0
        self.error = error

    def disallow_interruptions(self) -> None:
        self.calls += 1
        if self.error:
            raise self.error


async def book_with(context, assistant, confirmed=True):
    return await tool(assistant, "book_demo_appointment")(
        context,
        requested_date="2026-11-17",
        start_time="14:00",
        customer_confirmed_booking=confirmed,
    )


async def test_the_booking_write_is_protected_and_still_confirms_explicitly(backend):
    assistant = agent.Assistant()
    await save_details(assistant)
    context = WriteContext()

    declined = await book_with(context, assistant, confirmed=False)
    booked = await book_with(context, assistant)

    assert declined.startswith("NOT BOOKED") and context.calls == 1  # protected only once it really writes
    assert booked.startswith("BOOKED") and len(backend.bookings) == 1


async def test_saving_the_customer_is_protected(backend):
    assistant = agent.Assistant()
    context = WriteContext()

    result = await tool(assistant, "capture_customer_lead")(
        context,
        full_name="John Smith",
        permission_to_save_and_share=True,
        details_confirmed_by_customer=True,
        email="john.smith@example.com",
        phone="+94771234567",
        phone_confirmed=True,
        demo_requested=True,
    )

    assert context.calls == 1
    assert result  # the existing result text is unchanged by the protection


async def test_a_turn_interrupted_before_the_write_does_not_break_the_booking(backend):
    assistant = agent.Assistant()
    await save_details(assistant)

    result = await book_with(WriteContext(error=RuntimeError("already interrupted")), assistant)

    assert result.startswith("BOOKED") and len(backend.bookings) == 1


async def test_a_retry_after_an_interrupted_attempt_reuses_the_idempotency_key(backend):
    assistant = agent.Assistant()
    await save_details(assistant)

    await book_with(WriteContext(), assistant)
    await book_with(WriteContext(), assistant)  # e.g. the model asks again after an interruption

    keys = {sent["json"]["idempotency_key"] for sent in backend.bookings}
    assert len(keys) == 1  # the backend therefore returns the same appointment, never a second one


def test_only_the_two_writes_are_protected_and_reads_stay_interruptible():
    import inspect

    protected = {
        name
        for name in ("search_company_information", "check_demo_availability", "confirm_contact_on_screen",
                     "capture_customer_lead", "book_demo_appointment", "decline_call_summary",
                     "switch_to_english", "switch_to_tamil", "switch_to_sinhala")
        if "_protect_write" in inspect.getsource(getattr(agent.Assistant, name))
    }

    assert protected == {"capture_customer_lead", "book_demo_appointment"}


def test_a_missing_or_foreign_context_is_tolerated():
    agent.Assistant._protect_write(None)
    agent.Assistant._protect_write(object())


def test_the_instructions_ask_for_a_repeat_and_a_clear_yes_after_an_interruption():
    text = " ".join(agent.Assistant().instructions.split())

    assert "interrupts before the complete date and time have been communicated" in text
    assert "repeat the necessary details and request explicit confirmation before booking" in text
    assert "never treat an unrelated acknowledgement" in text
