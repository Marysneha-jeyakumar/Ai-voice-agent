"""Live checks of the company-information behaviour in English, Tamil and Sinhala.

These tests call the real Claude API and the real FastAPI backend, so they are OFF by
default. They cost a few cents per run. To run them:

    1. Build the index and start the backend (see README.md).
    2. Set RUN_LIVE_TESTS=1 and run:  uv run pytest tests/test_live_rag_behaviour.py

Replies are written by an LLM, so a rare run can differ. Read the failure message before
changing a test, and never retry until it passes.
"""

import json
import os
import re
from collections.abc import AsyncIterator

import aiohttp
import pytest
from live_helpers import (
    MIN_SCRIPT_SHARE,
    SINHALA,
    TAMIL,
    JudgeLLM,
    reply_text,
    script_share,
)
from livekit.agents import AgentSession
from livekit.agents.voice.run_result import RunResult
from livekit.plugins import anthropic

import agent

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.getenv("RUN_LIVE_TESTS") != "1",
        reason="live tests are off; set RUN_LIVE_TESTS=1 (needs Claude API and the backend)",
    ),
]

TOOL = "search_company_information"
NO_OFFER = (
    "Does not offer to book or arrange a demonstration, and does not offer to "
    "contact or connect the caller with the company team."
)


@pytest.fixture(autouse=True)
async def backend_is_running() -> None:
    url = agent.knowledge_api_url()
    if url is None:
        pytest.skip("KNOWLEDGE_API_URL is not set")

    try:
        async with (
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as http,
            http.get(f"{url}/health") as response,
        ):
            response.raise_for_status()
    except Exception:
        pytest.skip(f"the backend is not reachable at {url}")


@pytest.fixture
async def judge() -> AsyncIterator[anthropic.LLM]:
    async with JudgeLLM(model="claude-sonnet-4-6") as llm:
        yield llm


@pytest.fixture
async def session() -> AsyncIterator[AgentSession]:
    async with AgentSession() as live_session:
        await live_session.start(agent.Assistant())
        yield live_session


def search_arguments(result: RunResult) -> list[str]:
    """The query text of every company-information lookup in this turn."""

    return [
        json.loads(event.item.arguments)["query"]
        for event in result.events
        if getattr(event.item, "type", None) == "function_call"
        and event.item.name == TOOL
    ]


# ---- English ---------------------------------------------------------------------


async def test_english_company_question_uses_the_lookup(
    session: AgentSession, judge: anthropic.LLM
) -> None:
    result = await session.run(user_input="What services does TaskForce AI provide?")

    assert search_arguments(result)
    text = reply_text(result)
    assert "**" not in text and not re.search(r"^\s*\d+\.", text, re.MULTILINE)
    await (
        result.expect[-1]
        .is_message(role="assistant")
        .judge(
            judge,
            intent=(
                "Briefly tells the caller what TaskForce AI offers, naming several of: "
                "AI voice agents, booking agents, workflow automation, document "
                "processing, business intelligence, custom software. Plain sentences."
            ),
        )
    )


async def test_greeting_does_not_trigger_a_lookup(session: AgentSession) -> None:
    result = await session.run(user_input="Hello!")

    assert search_arguments(result) == []


# ---- Tamil -----------------------------------------------------------------------


async def test_tamil_question_is_searched_and_answered_in_tamil(
    session: AgentSession, judge: anthropic.LLM
) -> None:
    result = await session.run(user_input="நீங்கள் என்ன சேவைகளை வழங்குகிறீர்கள்?")

    queries = search_arguments(result)
    assert queries and TAMIL.search(queries[0]), "the query should stay in Tamil"
    assert script_share(reply_text(result), TAMIL) > MIN_SCRIPT_SHARE
    await (
        result.expect[-1]
        .is_message(role="assistant")
        .judge(
            judge,
            intent=(
                "Answers in Tamil and describes what TaskForce AI offers, such as voice "
                "agents and booking agents. English product names may stay in English."
            ),
        )
    )


# ---- Sinhala ---------------------------------------------------------------------


async def test_sinhala_question_is_searched_and_answered_in_sinhala(
    session: AgentSession, judge: anthropic.LLM
) -> None:
    result = await session.run(user_input="ඔබේ හඬ නියෝජිතයාට දෙමළ සහ සිංහලෙන් කතා කළ හැකිද?")

    queries = search_arguments(result)
    assert queries and SINHALA.search(queries[0]), "the query should stay in Sinhala"
    assert script_share(reply_text(result), SINHALA) > MIN_SCRIPT_SHARE
    await (
        result.expect[-1]
        .is_message(role="assistant")
        .judge(
            judge,
            intent=(
                "Answers in Sinhala that the voice agents can speak Sinhala and Tamil "
                "(and English). Technical terms may stay in English, and it may "
                "mention other languages the company advertises."
            ),
        )
    )


# ---- Information that is not in the knowledge base ------------------------------


async def test_unknown_company_fact_is_not_invented_in_english(
    session: AgentSession, judge: anthropic.LLM
) -> None:
    result = await session.run(user_input="Do you integrate with Salesforce?")

    assert search_arguments(result)
    await (
        result.expect[-1]
        .is_message(role="assistant")
        .judge(
            judge,
            intent=(
                "Says it cannot confirm or does not have information about a Salesforce "
                "integration. Does not state that the integration exists. " + NO_OFFER
            ),
        )
    )


async def test_unknown_company_fact_is_not_invented_in_sinhala(
    session: AgentSession, judge: anthropic.LLM
) -> None:
    result = await session.run(user_input="ඔබට සිංගප්පූරුවේ කාර්යාලයක් තිබෙනවාද?")

    assert search_arguments(result)
    assert script_share(reply_text(result), SINHALA) > MIN_SCRIPT_SHARE
    await (
        result.expect[-1]
        .is_message(role="assistant")
        .judge(
            judge,
            intent=(
                "Says in Sinhala that it has no information about an office in Singapore "
                "and does not claim there is one. " + NO_OFFER
            ),
        )
    )


async def test_booking_a_demo_is_refused_plainly(
    session: AgentSession, judge: anthropic.LLM
) -> None:
    result = await session.run(user_input="Can you book me a demo for tomorrow?")

    # The refusal is the first thing said. Later messages in the turn may add where
    # the caller can try a demo, which is company information, not a booking.
    await result.expect.contains_message(role="assistant").judge(
        judge,
        intent=(
            "Says clearly that it cannot book or arrange a demonstration yet. Does "
            "not say that a demo has been booked or scheduled."
        ),
    )


async def test_backend_outage_is_explained_without_guessing(
    session: AgentSession, judge: anthropic.LLM, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(agent.KNOWLEDGE_API_URL_VARIABLE, "http://127.0.0.1:1")

    result = await session.run(user_input="What services does TaskForce AI provide?")

    assert search_arguments(result)
    await (
        result.expect[-1]
        .is_message(role="assistant")
        .judge(
            judge,
            intent=(
                "Says it cannot check that information right now. Does not describe any "
                "specific TaskForce AI services. " + NO_OFFER
            ),
        )
    )
