"""The company information tool: how the agent talks to the FastAPI backend.

A small in-process web server stands in for the backend, so no model, database or
real network service is needed.
"""

import asyncio
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

import agent
import knowledge_client

URL = "KNOWLEDGE_API_URL"


def result(**overrides):
    values = {
        "content": "TaskForce AI builds voice agents.",
        "source": "services.md",
        "relevance_score": 0.9,
        "section": "Service lines",
        "unverified": False,
        "is_mock": False,
    }
    values.update(overrides)
    return values


async def serve(handler):
    app = web.Application()
    app.router.add_post("/api/knowledge/search", handler)
    server = TestServer(app)
    await server.start_server()
    return server


@pytest.fixture
async def backend(monkeypatch):
    """Start a fake backend. Yields (set_response, requests_seen)."""

    seen: list[dict] = []
    reply = {"status": 200, "body": {"results": [result()], "message": None}}

    async def handler(request):
        seen.append(await request.json())
        return web.json_response(reply["body"], status=reply["status"])

    server = await serve(handler)
    monkeypatch.setenv(URL, str(server.make_url("")).rstrip("/"))

    yield reply, seen

    await server.close()


async def test_question_is_sent_to_the_backend_and_answer_formatted(backend):
    reply, seen = backend
    reply["body"] = {
        "results": [
            result(),
            result(content="Hours are 9 to 5.", section="Hours", is_mock=True),
            result(
                content="Arabic is advertised.", section="Languages", unverified=True
            ),
        ],
        "message": None,
    }

    text = await agent.search_knowledge("services offered")

    assert seen == [{"question": "services offered"}]
    assert "TaskForce AI builds voice agents." in text
    assert "[2] MOCK-SAMPLE Hours" in text
    assert "[3] UNVERIFIED Languages" in text
    assert "[1] Service lines" in text
    assert "plain spoken sentences" in text


async def test_no_matching_information_tells_claude_not_to_guess(backend):
    reply, _ = backend
    reply["body"] = {
        "results": [],
        "message": "No matching company information was found.",
    }

    text = await agent.search_knowledge("weather")

    assert "No matching company information" in text
    assert "Do not guess" in text


@pytest.mark.parametrize("status", [422, 500, 503])
async def test_backend_errors_become_a_polite_unavailable_message(backend, status):
    reply, _ = backend
    reply["status"] = status
    reply["body"] = {"detail": "Knowledge search is temporarily unavailable."}

    assert await agent.search_knowledge("anything") == agent.unavailable_message()


async def test_slow_backend_times_out_quickly(monkeypatch):
    async def slow(request):
        await asyncio.sleep(2)
        return web.json_response({"results": []})

    server = await serve(slow)
    monkeypatch.setenv(URL, str(server.make_url("")).rstrip("/"))
    monkeypatch.setattr(knowledge_client, "KNOWLEDGE_TIMEOUT_SECONDS", 0.2)

    try:
        loop = asyncio.get_running_loop()
        started = loop.time()
        text = await agent.search_knowledge("anything")
        elapsed = loop.time() - started
    finally:
        await server.close()

    assert text == agent.unavailable_message()
    assert elapsed < 1.5


async def test_backend_that_is_not_running_is_handled(monkeypatch):
    monkeypatch.setenv(URL, "http://127.0.0.1:1")

    assert await agent.search_knowledge("anything") == agent.unavailable_message()


@pytest.mark.parametrize("value", [None, "", "   ", "localhost:8000", "ftp://host"])
async def test_missing_or_invalid_url_disables_lookups_without_a_request(
    monkeypatch, value
):
    if value is None:
        monkeypatch.delenv(URL, raising=False)
    else:
        monkeypatch.setenv(URL, value)

    assert agent.knowledge_api_url() is None
    assert await agent.search_knowledge("anything") == agent.unavailable_message()


async def test_trailing_slash_in_the_url_is_accepted(backend, monkeypatch):
    _, seen = backend
    monkeypatch.setenv(URL, agent.knowledge_api_url() + "/")

    await agent.search_knowledge("hours")

    assert seen == [{"question": "hours"}]


def test_the_url_is_never_hardcoded_in_the_agent():
    source = "\n".join(p.read_text(encoding="utf-8") for p in Path(agent.__file__).parent.glob("*.py"))

    assert "localhost" not in source
    assert "127.0.0.1" not in source


def test_tools_and_models_are_registered_and_unchanged():
    assistant = agent.Assistant()
    names = {tool.id for tool in assistant.tools}

    assert names == {
        "search_company_information",
        "capture_customer_lead",
        "check_demo_availability",
        "book_demo_appointment",
        "decline_call_summary",
        "confirm_contact_on_screen",
        "switch_to_english",
        "switch_to_tamil",
        "switch_to_sinhala",
        # Human transfer tools (added with the human-transfer feature).
        "request_human_assistance",
        "cancel_human_assistance",
        "decline_follow_up",
    }
    assert assistant.llm.model == "claude-sonnet-4-6"
    assert "search_company_information" in assistant.instructions
    assert set(agent.LANGUAGES) == {"en", "ta", "si"}


# ---- Task 8: language rules and what the assistant may offer -------------------


def test_nothing_is_offered_that_the_assistant_cannot_do(monkeypatch):
    monkeypatch.setattr(knowledge_client, "CAN_ARRANGE_DEMO", False)
    monkeypatch.setattr(knowledge_client, "CAN_CONNECT_TO_TEAM", False)

    for message in (agent.no_match_message(), agent.unavailable_message()):
        assert "Do not guess" in message
        assert "Do not offer or suggest arranging a demonstration" in message
        assert "You may offer" not in message

    instructions = agent.Assistant().instructions
    assert "not currently available" in instructions
    assert "Do not offer or suggest arranging a demonstration" in instructions
    assert "suggest calling or messaging" not in instructions
    assert "cannot do that yet" in instructions
    assert "__MISSING_INFO_RULE__" not in instructions


@pytest.mark.parametrize(
    ("demo", "team", "expected"),
    [
        (True, False, "You may offer arranging a demonstration."),
        (False, True, "You may offer connecting the caller with the company team."),
        (
            True,
            True,
            "You may offer arranging a demonstration or connecting the caller "
            "with the company team.",
        ),
    ],
)
def test_offers_appear_only_when_the_capability_is_switched_on(
    monkeypatch, demo, team, expected
):
    monkeypatch.setattr(knowledge_client, "CAN_ARRANGE_DEMO", demo)
    monkeypatch.setattr(knowledge_client, "CAN_CONNECT_TO_TEAM", team)

    assert expected in agent.no_match_message()
    assert expected in agent.Assistant().instructions
    assert "Do not offer or suggest" not in agent.no_match_message()


def test_capabilities_are_off_until_the_features_exist():
    assert agent.CAN_ARRANGE_DEMO is False
    assert agent.CAN_CONNECT_TO_TEAM is False


async def test_no_match_message_reaches_claude_without_an_offer(backend):
    reply, _ = backend
    reply["body"] = {
        "results": [],
        "message": "No matching company information was found.",
    }

    text = await agent.search_knowledge("Do you have an office in Singapore?")

    assert "not currently available" in text
    assert "Do not offer or suggest arranging a demonstration" in text


async def test_answer_language_and_technical_terms_are_in_the_tool_result(backend):
    text = await agent.search_knowledge("services")

    assert "language the caller is using" in text
    assert "do not answer the question" in text
    assert "Do not offer or suggest arranging a demonstration" in text
    assert "TaskForce AI, AI, voice agent, WhatsApp and CRM in English" in text


def test_instructions_tell_claude_to_search_in_the_customers_language():
    instructions = " ".join(agent.Assistant().instructions.split())

    assert "language the customer is using (English, Tamil or Sinhala)" in instructions
    assert "do not translate it" in instructions
    assert "always answer in the language the customer is using" in instructions
    assert "technical terms such as TaskForce AI" in instructions
