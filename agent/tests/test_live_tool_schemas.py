"""Does Claude's API accept the agent's tool schemas? (A real API call, so OFF by default.)

Run:  RUN_LIVE_TESTS=1 uv run pytest tests/test_live_tool_schemas.py

Why this exists: an enum on an optional tool parameter was valid JSON and passed every
offline test, yet Claude's API refused the whole request, so every turn of every
conversation failed. Only the real API can say for certain. The call asks for 8 tokens.
"""

import os

import anthropic
import pytest
from livekit.agents import llm

import agent

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.getenv("RUN_LIVE_TESTS") != "1",
        reason="live tests are off; set RUN_LIVE_TESTS=1 (needs a Claude key)",
    ),
]


async def test_claude_accepts_every_tool_schema_the_agent_sends():
    tools = llm.ToolContext(agent.Assistant().tools).parse_function_tools(
        "anthropic", strict=True
    )

    async with anthropic.AsyncAnthropic() as client:
        response = await client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=8,
            messages=[{"role": "user", "content": "Hi"}],
            tools=tools,
        )

    assert response.stop_reason in {"end_turn", "max_tokens", "tool_use"}
    assert {tool["name"] for tool in tools} >= {
        "capture_customer_lead",
        "check_demo_availability",
        "book_demo_appointment",
        "decline_call_summary",
        "confirm_contact_on_screen",
        "search_company_information",
        "switch_to_english",
        "switch_to_tamil",
        "switch_to_sinhala",
    }
