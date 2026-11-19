"""check_demo_availability: how the voice agent asks for free demonstration times.

A stub backend stands in for POST /api/calendar/availability, so nothing here touches
Google or the network. The tool only reads times: it never books or holds anything.
"""

import asyncio
import json
from datetime import date

import httpx
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_lead_capture_tool import schema_problems

import agent
import booking_service

KEY = "agent-key-for-tests-0123456789"
URL = "/api/calendar/availability"


def slot(start: str, end: str) -> dict:
    return {
        "start": f"2026-11-23T{start}:00+05:30",
        "end": f"2026-11-23T{end}:00+05:30",
        "start_time": start,
        "end_time": end,
    }


FREE = {
    "success": True,
    "requested_date": "2026-11-23",
    "weekday": "Monday",
    "timezone": "Asia/Colombo",
    "duration_minutes": 30,
    "preferred_period": None,
    "slots": [slot("09:30", "10:00"), slot("13:00", "13:30"), slot("17:00", "17:30")],
    "reason": None,
}


class FakeBackend:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.replies: list[tuple[int, object]] = []
        self.delay = 0.0

    def queue(self, status: int, body: object) -> None:
        self.replies.append((status, body))


@pytest.fixture
async def backend(monkeypatch):
    fake = FakeBackend()

    async def handler(request: web.Request) -> web.Response:
        headers = {name.lower(): value for name, value in request.headers.items()}
        fake.requests.append({"headers": headers, "json": await request.json()})
        if fake.delay:
            await asyncio.sleep(fake.delay)
        status, body = fake.replies.pop(0) if fake.replies else (200, FREE)
        if isinstance(body, str):
            return web.Response(status=status, text=body, content_type="text/html")
        return web.json_response(body, status=status)

    app = web.Application()
    app.router.add_post(URL, handler)
    server = TestServer(app)
    await server.start_server()

    monkeypatch.setenv(
        agent.BACKEND_API_URL_VARIABLE, str(server.make_url("")).rstrip("/")
    )
    monkeypatch.setenv(agent.AGENT_API_KEY_VARIABLE, KEY)

    yield fake

    await server.close()


def tool():
    return next(t for t in agent.Assistant().tools if t.id == "check_demo_availability")


async def check(requested_date="2026-11-23", period=None) -> str:
    return await tool()(None, requested_date=requested_date, preferred_period=period)


def no_times_were_offered(result: str) -> bool:
    return (
        "NOT AVAILABLE" in result and "Do NOT suggest" in result and ":30" not in result
    )


# ---- a normal answer --------------------------------------------------------------------------


async def test_free_times_are_read_out_and_nothing_is_booked(backend):
    result = await check()

    assert backend.requests[0]["headers"]["x-agent-api-key"] == KEY
    assert backend.requests[0]["json"] == {"requested_date": "2026-11-23"}
    assert result.startswith("FREE TIMES on Monday 2026-11-23")
    for spoken in ("9:30 AM to 10:00 AM", "1:00 PM to 1:30 PM", "5:00 PM to 5:30 PM"):
        assert spoken in result
    assert "NOTHING is booked, held or reserved" in result


async def test_the_period_is_sent_when_given_and_cleaned_up(backend):
    await check(period=" Afternoon ")
    await check(period="after lunch")  # not one of the choices: treated as not given
    await check(period=None)

    sent = [request["json"] for request in backend.requests]
    assert sent[0] == {"requested_date": "2026-11-23", "preferred_period": "afternoon"}
    assert sent[1] == sent[2] == {"requested_date": "2026-11-23"}


@pytest.mark.parametrize(
    ("hhmm", "spoken"),
    [
        ("09:30", "9:30 AM"),
        ("00:00", "12:00 AM"),
        ("12:00", "12:00 PM"),
        ("12:30", "12:30 PM"),
        ("17:30", "5:30 PM"),
    ],
)
def test_times_are_spoken_on_a_twelve_hour_clock(hhmm, spoken):
    assert agent.spoken_time(hhmm) == spoken


# ---- nothing free ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reason", "wording"),
    [
        ("no_availability", "another date or another part of the day"),
        ("not_working_day", "not a day demonstrations are held"),
        ("past_date", "already passed"),
    ],
)
async def test_no_free_times_asks_for_another_date(backend, reason, wording):
    backend.queue(200, {**FREE, "slots": [], "reason": reason})

    result = await check()

    assert result.startswith("NO FREE TIMES")
    assert wording in result and "Never invent times" in result
    assert "AM" not in result and "PM" not in result


# ---- failures are never turned into free times --------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (503, {"success": False, "error": "calendar_unavailable", "message": "x"}),
        (503, {"success": False, "error": "calendar_not_authorized", "message": "x"}),
        (503, {"success": False, "error": "calendar_not_configured", "message": "x"}),
        (500, {"success": False, "error": "internal_error", "message": "x"}),
        (401, {"success": False, "error": "unauthorized", "message": "x"}),
        (502, "<html>Bad gateway</html>"),
        (200, "<html>not json</html>"),
        (200, {"success": True}),  # no slots list at all
        (200, {"success": True, "slots": "oops"}),
        (200, {"success": False, "slots": []}),
        (200, [1, 2, 3]),
    ],
)
async def test_a_failed_check_offers_no_times_and_says_nothing_technical(
    backend, status, body
):
    backend.queue(status, body)

    result = await check()

    assert no_times_were_offered(result)
    for technical in (
        "calendar_",
        "HTTP",
        "503",
        "Traceback",
        "Google",
        "token",
        "authorized",
    ):
        assert technical not in result


async def test_a_timeout_offers_no_times(backend, monkeypatch):
    monkeypatch.setattr(booking_service, "AVAILABILITY_TIMEOUT", httpx.Timeout(0.2))
    backend.delay = 1.0

    assert no_times_were_offered(await check())


async def test_an_unreachable_backend_offers_no_times(monkeypatch):
    monkeypatch.setenv(agent.BACKEND_API_URL_VARIABLE, "http://127.0.0.1:9")
    monkeypatch.setenv(agent.AGENT_API_KEY_VARIABLE, KEY)

    assert no_times_were_offered(await check())


@pytest.mark.parametrize(
    "missing", [agent.BACKEND_API_URL_VARIABLE, agent.AGENT_API_KEY_VARIABLE]
)
async def test_missing_settings_offer_no_times(backend, monkeypatch, missing):
    monkeypatch.delenv(missing)

    assert no_times_were_offered(await check())
    assert backend.requests == []


async def test_a_rejected_date_asks_the_customer_to_repeat_it(backend):
    backend.queue(422, {"success": False, "error": "validation_error", "errors": []})

    result = await check()

    assert "repeat the date" in result and "Do NOT suggest" in result


# ---- a missing or unusable date: no request is made -------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "tomorrow",
        "next Monday",
        "23/11/2026",
        "2026-13-45",
        "2026-11-23T10:00",
        "20261123",
    ],
)
async def test_an_unclear_date_is_not_sent_to_the_backend(backend, bad):
    result = await check(requested_date=bad)

    assert "which date they mean" in result and "Do NOT suggest" in result
    assert backend.requests == []


async def test_the_key_never_appears_in_the_guidance_or_the_logs(backend, caplog):
    backend.queue(503, {"success": False, "error": "calendar_unavailable"})

    with caplog.at_level("DEBUG"):
        result = await check()

    assert KEY not in result and KEY not in caplog.text


# ---- today's date is real, never fixed ---------------------------------------------------------------------------


def test_the_instructions_carry_todays_date_from_the_clock(monkeypatch):
    monkeypatch.setattr(agent, "business_today", lambda: date(2026, 11, 16))
    first = agent.Assistant().instructions

    monkeypatch.setattr(agent, "business_today", lambda: date(2030, 1, 3))
    second = agent.Assistant().instructions

    assert "Today is Monday, 2026-11-16" in first
    assert "Today is Thursday, 2030-01-03" in second
    assert "__TODAY__" not in first and "__TODAY__" not in second


def test_business_today_is_the_real_date_in_sri_lanka():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    assert agent.business_today() == datetime.now(ZoneInfo("Asia/Colombo")).date()


# ---- the instructions and the schema ----------------------------------------------------------------------------


def test_the_instructions_allow_booking_only_after_explicit_confirmation():
    text = agent.Assistant().instructions

    assert "check_demo_availability" in text and "book_demo_appointment" in text
    assert "Choosing a time is NOT" in text
    assert "Never say a demonstration is booked" in text or "Never say the booking is made" in text
    assert "Never invent times" in text


def test_the_tool_schema_is_valid_for_claude():
    from livekit.agents import llm

    tools = llm.ToolContext(agent.Assistant().tools).parse_function_tools(
        "anthropic", strict=True
    )
    mine = next(t for t in tools if t["name"] == "check_demo_availability")

    assert schema_problems(mine["input_schema"], mine["name"]) == []
    assert "enum" not in json.dumps(mine["input_schema"])
    assert "requested_date" in mine["input_schema"]["properties"]
    assert "requested_date" in mine["input_schema"]["required"]
    # Strict mode lists every parameter, so the optional one is made nullable instead.
    assert "null" in mine["input_schema"]["properties"]["preferred_period"]["type"]
    assert "Books nothing" in mine["description"]


def test_the_tool_only_reads_the_availability_endpoint():
    folder = agent.Path(agent.__file__).parent
    everything = "\n".join(p.read_text(encoding="utf-8") for p in folder.glob("*.py"))

    assert (folder / "booking_service.py").read_text(encoding="utf-8").count('"/api/calendar/availability"') == 1
    for forbidden in ("/events", "conferenceData", "googleapis"):
        assert forbidden not in everything
