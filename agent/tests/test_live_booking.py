"""Booking confirmation with real Claude and a stub backend. OFF by default.

    RUN_LIVE_TESTS=1 uv run pytest tests/test_live_booking.py

"Today" is fixed to Monday 2026-11-16 and the customer's details are treated as already
saved (as capture_customer_lead would have done). Nothing real is booked.
"""

import json
import os
import uuid
from collections.abc import AsyncIterator
from datetime import date

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from live_helpers import JudgeLLM, tool_calls
from livekit.agents import AgentSession, llm

import agent

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.getenv("RUN_LIVE_TESTS") != "1",
        reason="live tests are off; set RUN_LIVE_TESTS=1",
    ),
]

KEY = "live-booking-key-0123456789abcdef"
TODAY = date(2026, 11, 16)


def slot(a: str, b: str) -> dict:
    return {
        "start": f"2026-11-17T{a}:00+05:30",
        "end": f"2026-11-17T{b}:00+05:30",
        "start_time": a,
        "end_time": b,
    }


class Stub:
    def __init__(self) -> None:
        self.bookings: list[dict] = []


@pytest.fixture
async def stub(monkeypatch) -> AsyncIterator[Stub]:
    fake = Stub()

    async def availability(request: web.Request) -> web.Response:
        return web.json_response(
            {
                "success": True,
                "requested_date": "2026-11-17",
                "weekday": "Tuesday",
                "timezone": "Asia/Colombo",
                "duration_minutes": 30,
                "preferred_period": None,
                "slots": [
                    slot("10:30", "11:00"),
                    slot("14:00", "14:30"),
                    slot("16:30", "17:00"),
                ],
                "reason": None,
            }
        )

    async def book(request: web.Request) -> web.Response:
        fake.bookings.append(await request.json())
        return web.json_response(
            {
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
            },
            status=201,
        )

    app = web.Application()
    app.router.add_post("/api/calendar/availability", availability)
    app.router.add_post("/api/calendar/book", book)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setenv(
        agent.BACKEND_API_URL_VARIABLE, str(server.make_url("")).rstrip("/")
    )
    monkeypatch.setenv(agent.AGENT_API_KEY_VARIABLE, KEY)
    monkeypatch.setattr(agent, "business_today", lambda: TODAY)
    yield fake
    await server.close()


@pytest.fixture
async def judge() -> AsyncIterator[JudgeLLM]:
    async with JudgeLLM(model="claude-sonnet-4-6") as llm:
        yield llm


async def test_a_time_is_booked_only_after_an_explicit_yes(stub, judge):
    assistant = agent.Assistant()
    assistant._customer_id, assistant._lead_id = str(uuid.uuid4()), str(uuid.uuid4())

    async with AgentSession() as session:
        await session.start(assistant)

        # Earlier in the call the details were collected, confirmed and saved.
        history = assistant.chat_ctx.copy()
        history.add_message(
            role="user",
            content=(
                "I would like a demonstration. I am John Smith, my email is "
                "john.smith@example.com and my phone is plus nine four seven seven one "
                "two three four five six seven. You may save my details."
            ),
        )
        history.items.append(
            llm.FunctionCall(
                call_id="call_saved_1",
                name="capture_customer_lead",
                arguments=json.dumps(
                    {
                        "full_name": "John Smith",
                        "permission_to_save_and_share": True,
                        "details_confirmed_by_customer": True,
                        "email": "john.smith@example.com",
                        "phone": "+94771234567",
                        "phone_confirmed": True,
                        "demo_requested": True,
                    }
                ),
            )
        )
        history.items.append(
            llm.FunctionCallOutput(
                call_id="call_saved_1",
                name="capture_customer_lead",
                output="SAVED: the customer's enquiry has been recorded for the team.",
                is_error=False,
            )
        )
        history.add_message(
            role="assistant",
            content=(
                "Thank you, John. I read back your email as john dot smith at example dot "
                "com and your number as plus 94 77 123 4567, and you confirmed both. Your "
                "enquiry has been recorded. Would you like to see which times are free?"
            ),
        )
        await assistant.update_chat_ctx(history)

        offered = await session.run(user_input="Is tomorrow free for a demo?")
        assert len(tool_calls(offered, "check_demo_availability")) == 1, offered.events

        chosen = await session.run(user_input="Two PM is suitable.")
        assert (
            tool_calls(chosen, "book_demo_appointment") == []
        )  # choosing is not confirming
        assert stub.bookings == []
        await (
            chosen.expect[-1]
            .is_message(role="assistant")
            .judge(
                judge,
                intent=(
                    "Repeats the date (Tuesday 17 November) and the time 2 PM and asks the "
                    "customer whether to confirm the booking. It does not say it is booked."
                ),
            )
        )

        confirmed = await session.run(user_input="Yes, please confirm it.")
        calls = tool_calls(confirmed, "book_demo_appointment")
        assert len(calls) == 1 and calls[0]["customer_confirmed_booking"] is True
        assert (calls[0]["requested_date"], calls[0]["start_time"]) == (
            "2026-11-17",
            "14:00",
        )
        await (
            confirmed.expect[-1]
            .is_message(role="assistant")
            .judge(
                judge,
                intent=(
                    "Tells the customer the demonstration is booked for Tuesday at 2 PM and that "
                    "the invitation goes to their email. It does not read out a web link."
                ),
            )
        )

    assert len(stub.bookings) == 1
