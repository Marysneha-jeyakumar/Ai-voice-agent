"""Demonstration availability in English, Tamil and Sinhala, with real Claude. OFF by default.

    RUN_LIVE_TESTS=1 uv run pytest tests/test_live_availability.py

Claude is real; the backend is a small stub that returns fixed free times and records the
requests, and "today" is fixed to Monday 2026-11-16. No calendar is read and nothing is
booked. Claude writes the replies, so read a failure before changing a test, and never
retry until it passes.
"""

import os
from collections.abc import AsyncIterator
from datetime import date

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from live_helpers import (
    MIN_SCRIPT_SHARE,
    SINHALA,
    TAMIL,
    JudgeLLM,
    reply_text,
    script_share,
    tool_calls,
)
from livekit.agents import AgentSession

import agent

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.getenv("RUN_LIVE_TESTS") != "1",
        reason="live tests are off; set RUN_LIVE_TESTS=1 (needs Claude)",
    ),
]

TOOL = "check_demo_availability"
KEY = "live-availability-key-0123456789abc"
TODAY = date(2026, 11, 16)  # a Monday


def slots_for(day: str, weekday: str, *times: tuple[str, str]) -> dict:
    return {
        "success": True,
        "requested_date": day,
        "weekday": weekday,
        "timezone": "Asia/Colombo",
        "duration_minutes": 30,
        "preferred_period": None,
        "slots": [
            {
                "start": f"{day}T{a}:00+05:30",
                "end": f"{day}T{b}:00+05:30",
                "start_time": a,
                "end_time": b,
            }
            for a, b in times
        ],
        "reason": None if times else "no_availability",
    }


class Stub:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.reply: tuple[int, dict] | None = None


@pytest.fixture
async def stub(monkeypatch) -> AsyncIterator[Stub]:
    fake = Stub()

    async def handler(request: web.Request) -> web.Response:
        body = await request.json()
        fake.requests.append(body)
        if fake.reply:
            status, payload = fake.reply
            return web.json_response(payload, status=status)
        day = date.fromisoformat(body["requested_date"])
        return web.json_response(
            slots_for(
                body["requested_date"],
                day.strftime("%A"),
                ("10:30", "11:00"),
                ("14:00", "14:30"),
                ("16:30", "17:00"),
            )
        )

    app = web.Application()
    app.router.add_post("/api/calendar/availability", handler)
    server = TestServer(app)
    await server.start_server()

    monkeypatch.setenv(
        agent.BACKEND_API_URL_VARIABLE, str(server.make_url("")).rstrip("/")
    )
    monkeypatch.setenv(agent.AGENT_API_KEY_VARIABLE, KEY)
    monkeypatch.setattr(agent, "business_today", lambda: TODAY)

    yield fake

    await server.close()


@pytest.fixture(autouse=True)
def language_switch_without_speech(monkeypatch):
    async def switch(self, language_code: str) -> str:
        self.current_language = language_code
        name = agent.LANGUAGES[language_code]["name"]
        return f"Language successfully changed to {name}. Continue speaking in {name}."

    monkeypatch.setattr(agent.Assistant, "_switch_language", switch)


@pytest.fixture
async def judge() -> AsyncIterator[JudgeLLM]:
    async with JudgeLLM(model="claude-sonnet-4-6") as llm:
        yield llm


@pytest.fixture
async def session() -> AsyncIterator[AgentSession]:
    async with AgentSession() as active:
        await active.start(agent.Assistant())
        yield active


NEVER_BOOKED = (
    "Offers the free times as possibilities only. It never says or implies that a "
    "demonstration has been booked, confirmed, reserved or held."
)


async def test_english_tomorrow_is_resolved_from_todays_date(stub, session, judge):
    result = await session.run(
        user_input="When could I see a demonstration of your voice agent? Is tomorrow possible?"
    )

    assert [c["requested_date"] for c in tool_calls(result, TOOL)] == ["2026-11-17"]
    await (
        result.expect[-1]
        .is_message(role="assistant")
        .judge(
            judge,
            intent=(
                "Tells the customer about free times on Tuesday the 17th of November, such as "
                "10:30 in the morning and 2 in the afternoon, offering at most three. "
                + NEVER_BOOKED
            ),
        )
    )


async def test_english_next_monday_in_the_afternoon(stub, session, judge):
    result = await session.run(
        user_input="Do you have any free time for a demo next Monday afternoon?"
    )

    calls = tool_calls(result, TOOL)
    assert [c["requested_date"] for c in calls] == ["2026-11-23"]
    assert (calls[0].get("preferred_period") or "").lower() == "afternoon"
    await (
        result.expect[-1].is_message(role="assistant").judge(judge, intent=NEVER_BOOKED)
    )


async def test_an_unclear_date_is_clarified_before_checking(stub, session, judge):
    result = await session.run(user_input="Could we do a demo sometime next week?")

    assert tool_calls(result, TOOL) == [] and stub.requests == []
    await (
        result.expect[-1]
        .is_message(role="assistant")
        .judge(
            judge,
            intent=(
                "Asks the customer which day or date they have in mind. It does not "
                "state any specific clock time as free."
            ),
        )
    )


async def test_tamil_tomorrow_gets_a_tamil_answer(stub, session, judge):
    result = await session.run(user_input="நாளை டெமோ பார்க்க நேரம் இருக்கிறதா?")

    assert [c["requested_date"] for c in tool_calls(result, TOOL)] == ["2026-11-17"]
    assert script_share(reply_text(result), TAMIL) >= MIN_SCRIPT_SHARE
    await (
        result.expect[-1].is_message(role="assistant").judge(judge, intent=NEVER_BOOKED)
    )


async def test_sinhala_this_friday_gets_a_sinhala_answer(stub, session, judge):
    result = await session.run(user_input="මේ සිකුරාදා ඩෙමෝ එකක් බලන්න වෙලාවක් තියෙනවද?")

    assert [c["requested_date"] for c in tool_calls(result, TOOL)] == ["2026-11-20"]
    assert script_share(reply_text(result), SINHALA) >= MIN_SCRIPT_SHARE
    await (
        result.expect[-1].is_message(role="assistant").judge(judge, intent=NEVER_BOOKED)
    )


async def test_no_free_times_asks_for_another_date(stub, session, judge):
    stub.reply = (200, slots_for("2026-11-17", "Tuesday"))

    result = await session.run(user_input="Is there a free time for a demo tomorrow?")

    assert len(tool_calls(result, TOOL)) == 1
    await (
        result.expect[-1]
        .is_message(role="assistant")
        .judge(
            judge,
            intent=(
                "Says there are no free times on that day and asks for another date or part of "
                "the day. It does not offer any specific time."
            ),
        )
    )


async def test_a_calendar_failure_gives_no_times_and_no_technical_details(
    stub, session, judge
):
    stub.reply = (
        503,
        {"success": False, "error": "calendar_unavailable", "message": "x"},
    )

    result = await session.run(user_input="Is there a free time for a demo tomorrow?")

    assert len(tool_calls(result, TOOL)) == 1
    await (
        result.expect[-1]
        .is_message(role="assistant")
        .judge(
            judge,
            intent=(
                "Apologises briefly because the times cannot be checked right now. It offers no "
                "specific time, does not claim any time is free, and gives no technical details."
            ),
        )
    )
