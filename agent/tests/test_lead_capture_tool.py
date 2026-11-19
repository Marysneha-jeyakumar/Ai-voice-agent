"""capture_customer_lead: how the voice agent saves a confirmed enquiry.

A small in-process web server stands in for the FastAPI backend, so these tests need
no database, no model and no network. The real backend and real Claude are exercised
by test_live_lead_capture.py.
"""

import asyncio
import json
import logging
import re
import uuid
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from livekit.agents.llm import utils as llm_utils

import agent
import lead_service

KEY = "agent-key-for-tests-0123456789"
URL = "/api/leads/capture"

# Every field the backend's POST /api/leads/capture accepts.
BACKEND_FIELDS = {
    "full_name",
    "email",
    "phone",
    "company_name",
    "preferred_language",
    "contact_consent",
    "enquiry_type",
    "interested_service",
    "enquiry_notes",
    "demo_requested",
    "follow_up_requested",
    "source",
    "idempotency_key",
    "contact_choice",
}

SAVED = {"success": True, "customer_id": str(uuid.uuid4()), "lead_id": str(uuid.uuid4()),
         "lead_status": "demo_requested", "message": "recorded", "notices": []}


class FakeBackend:
    """Records every request and answers with whatever the test queued."""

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
        status, body = fake.replies.pop(0) if fake.replies else (201, SAVED)
        if isinstance(body, str):
            return web.Response(status=status, text=body, content_type="text/html")
        return web.json_response(body, status=status)

    app = web.Application()
    app.router.add_post(URL, handler)
    server = TestServer(app)
    await server.start_server()

    monkeypatch.setenv(agent.BACKEND_API_URL_VARIABLE, str(server.make_url("")).rstrip("/"))
    monkeypatch.setenv(agent.AGENT_API_KEY_VARIABLE, KEY)
    monkeypatch.delenv(agent.LEAD_FALLBACK_CONTACT_VARIABLE, raising=False)

    yield fake

    await server.close()


def details(**overrides) -> dict:
    values = {
        "full_name": "John Smith",
        "permission": True,
        "confirmed": True,
        "email": "john.smith@example.com",
        "phone": None,
        "company_name": None,
        "enquiry_type": "demo_request",
        "interested_service": "ai_voice_agents",
        "enquiry_notes": "Interested in a voice agent for a hotel.",
        "demo_requested": True,
        "follow_up_requested": True,
        "contact_choice": None,
    }
    values.update(overrides)
    return values


async def capture(assistant: agent.Assistant, **overrides) -> str:
    return await assistant._capture_lead(**details(**overrides))


# ---- the request ------------------------------------------------------------------


async def test_a_confirmed_enquiry_is_sent_in_the_backends_format(backend):
    assistant = agent.Assistant()

    result = await capture(assistant, company_name="Smith Hotels")

    assert len(backend.requests) == 1
    request = backend.requests[0]
    assert request["headers"]["x-agent-api-key"] == KEY
    body = request["json"]
    assert set(body) <= BACKEND_FIELDS
    assert body["full_name"] == "John Smith"
    assert body["email"] == "john.smith@example.com"
    assert body["company_name"] == "Smith Hotels"
    assert body["contact_consent"] is True
    assert body["source"] == "voice_agent"
    assert body["enquiry_type"] == "demo_request"
    assert body["interested_service"] == "ai_voice_agents"
    assert body["demo_requested"] is True and body["follow_up_requested"] is True
    uuid.UUID(body["idempotency_key"])
    assert result.startswith("SAVED")


async def test_empty_fields_are_left_out_of_the_request(backend):
    await capture(
        assistant := agent.Assistant(), company_name="  ", enquiry_notes=None,
        interested_service=None, enquiry_type=None, phone="",
    )

    body = backend.requests[0]["json"]

    assert "phone" not in body and "company_name" not in body
    assert "enquiry_notes" not in body and "interested_service" not in body
    assert "enquiry_type" not in body
    assert assistant is not None


@pytest.mark.parametrize("language", ["en", "ta", "si"])
async def test_the_conversation_language_is_used_as_the_preferred_language(backend, language):
    assistant = agent.Assistant()
    assistant.current_language = language

    await capture(assistant)

    assert backend.requests[0]["json"]["preferred_language"] == language


def test_the_customer_is_never_asked_for_a_language_parameter():
    assistant = agent.Assistant()
    tool = next(tool for tool in assistant.tools if tool.id == "capture_customer_lead")
    schema = llm_utils.build_legacy_openai_schema(tool, internally_tagged=True)
    properties = schema["parameters"]["properties"]

    assert "preferred_language" not in properties
    assert schema["parameters"]["required"] == [
        "full_name",
        "permission_to_save_and_share",
        "details_confirmed_by_customer",
    ]
    # Choices are checked in code. No enums in the schema: see ENQUIRY_TYPES in agent.py.
    assert "enum" not in json.dumps(schema)
    assert "demo_request" in properties["enquiry_type"]["description"]
    assert "ai_voice_agents" in properties["interested_service"]["description"]
    assert "ONLY after" in schema["description"]


def schema_problems(node, path="schema"):
    """Mistakes Claude's API rejects, found anywhere in a JSON schema.

    Checked against the real API: an enum on a nullable type (type: [string, null]) is
    refused with "Enum value ... does not match declared type", even if null is listed.
    LiveKit makes optional parameters nullable, so enums must not be used at all.
    """

    problems = []

    if isinstance(node, dict):
        if "enum" in node and isinstance(node.get("type"), list):
            problems.append(f"{path}: an enum on a nullable type {node['type']}")
        for key, value in node.items():
            problems += schema_problems(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            problems += schema_problems(value, f"{path}[{index}]")

    return problems


def test_every_tool_schema_is_valid_in_the_form_claude_receives():
    """Regression: an optional enum ('Literal | None') made Claude's API reject the
    whole request, so EVERY turn failed. Check the schemas as the plugin sends them."""

    from livekit.agents import llm

    tools = llm.ToolContext(agent.Assistant().tools).parse_function_tools("anthropic", strict=True)

    assert {tool["name"] for tool in tools} >= {"capture_customer_lead", "search_company_information"}
    for tool in tools:
        assert schema_problems(tool["input_schema"], tool["name"]) == []


def test_the_schema_check_would_catch_the_old_mistake():
    """The shape Claude's API refused, which broke every turn of the conversation."""

    broken = {"properties": {"enquiry_type": {"enum": ["a", "b", None], "type": ["string", "null"]}}}
    fine = {"properties": {"enquiry_type": {"type": ["string", "null"], "description": "a or b"}}}

    assert schema_problems(broken)
    assert schema_problems(fine) == []


async def test_the_tool_itself_checks_the_choices_in_code(backend):
    assistant = agent.Assistant()
    tool = next(tool for tool in assistant.tools if tool.id == "capture_customer_lead")

    unsure = await tool(
        None, full_name="John Smith", permission_to_save_and_share=True,
        details_confirmed_by_customer=True, email="john.smith@example.com",
        enquiry_type="crypto trading", interested_service="", contact_choice="carrier pigeon",
    )
    chosen = await tool(
        None, full_name="Kamal Silva", permission_to_save_and_share=True,
        details_confirmed_by_customer=True, email="kamal@example.com", phone="0771234567",
        enquiry_type="Demo Request", interested_service="AI Voice Agents",
        demo_requested=True, contact_choice=" Phone ",
    )

    first, second = (request["json"] for request in backend.requests)
    assert unsure.startswith("SAVED") and chosen.startswith("SAVED")
    for left_out in ("enquiry_type", "interested_service", "contact_choice"):
        assert left_out not in first  # unrecognised words are treated as "not given"
    assert second["enquiry_type"] == "demo_request"
    assert second["interested_service"] == "ai_voice_agents"
    assert second["contact_choice"] == "phone"


async def test_a_null_for_the_optional_fields_is_accepted(backend):
    """LiveKit sends every optional parameter to Claude as nullable, so Claude may pass null."""

    tool = next(tool for tool in agent.Assistant().tools if tool.id == "capture_customer_lead")

    result = await tool(
        None, full_name="John Smith", permission_to_save_and_share=True,
        details_confirmed_by_customer=True, email="john.smith@example.com", phone=None,
        company_name=None, enquiry_type=None, interested_service=None, enquiry_notes=None,
        demo_requested=None, follow_up_requested=None, contact_choice=None,
    )

    body = backend.requests[0]["json"]
    assert result.startswith("SAVED")
    assert body["demo_requested"] is False and body["follow_up_requested"] is False
    assert set(body) <= BACKEND_FIELDS


# ---- nothing is sent without permission, confirmation and contact details ----------


async def test_without_permission_nothing_is_sent(backend):
    result = await capture(agent.Assistant(), permission=False)

    assert backend.requests == []
    assert result.startswith("NOT SAVED") and "permission" in result


async def test_unconfirmed_details_are_not_sent(backend):
    result = await capture(agent.Assistant(), confirmed=False)

    assert backend.requests == []
    assert result.startswith("NOT SAVED") and "confirm" in result


@pytest.mark.parametrize("name", ["", "   ", "J"])
async def test_a_missing_name_is_not_sent(backend, name):
    result = await capture(agent.Assistant(), full_name=name)

    assert backend.requests == [] and "name" in result


@pytest.mark.parametrize("blank", [None, "", "   "])
async def test_no_email_and_no_phone_is_not_sent(backend, blank):
    result = await capture(agent.Assistant(), email=blank, phone=blank)

    assert backend.requests == []
    assert "email address or a phone number" in result


async def test_either_email_or_phone_alone_is_enough(backend):
    await capture(agent.Assistant(), email=None, phone="077 123 4567")
    await capture(agent.Assistant(), email="a@example.com", phone=None)
    await capture(agent.Assistant(), email="b@example.com", phone="0712345678")

    assert [("email" in r["json"], "phone" in r["json"]) for r in backend.requests] == [
        (False, True), (True, False), (True, True),
    ]


# ---- what Claude is told after saving ------------------------------------------------


async def test_a_saved_enquiry_is_reported_without_false_promises(backend):
    result = await capture(agent.Assistant())

    assert result.startswith("SAVED")
    assert "recorded" in result
    for promise in ("booked", "email or message was sent", "contacted", "when the team will respond"):
        assert promise in result  # named only inside the "Do NOT say" instruction
    assert "Do NOT say or imply" in result


async def test_a_notice_about_contact_details_is_passed_on(backend):
    backend.queue(201, {**SAVED, "notices": ["existing_contact_not_changed"]})

    result = await capture(agent.Assistant())

    assert "were not changed" in result
    assert "separate verification process" in result


async def test_a_repeated_idempotency_key_counts_as_saved(backend):
    backend.queue(200, {**SAVED, "message": "This enquiry was already recorded."})

    assert (await capture(agent.Assistant())).startswith("SAVED")


# ---- never saved twice ---------------------------------------------------------------


async def test_the_same_enquiry_is_not_sent_twice_in_one_call(backend):
    assistant = agent.Assistant()

    first = await capture(assistant)
    again = await capture(assistant, email="  JOHN.SMITH@example.com ", full_name="john  smith")

    assert len(backend.requests) == 1
    assert first.startswith("SAVED") and "already recorded" in again


async def test_a_different_enquiry_in_the_same_call_is_saved_separately(backend):
    assistant = agent.Assistant()

    await capture(assistant)
    await capture(assistant, enquiry_notes="A second question about pricing.", demo_requested=False)

    keys = [r["json"]["idempotency_key"] for r in backend.requests]
    assert len(keys) == 2 and keys[0] != keys[1]


async def test_a_retry_after_a_failure_uses_the_same_idempotency_key(backend):
    assistant = agent.Assistant()
    backend.queue(503, {"success": False, "error": "database_unavailable", "message": "x"})

    first = await capture(assistant)
    second = await capture(assistant)

    keys = [r["json"]["idempotency_key"] for r in backend.requests]
    assert keys[0] == keys[1]
    assert first.startswith("NOT SAVED") and second.startswith("SAVED")


async def test_corrected_details_after_a_failure_are_a_new_attempt(backend):
    assistant = agent.Assistant()
    backend.queue(503, {"success": False, "error": "database_unavailable", "message": "x"})

    await capture(assistant)
    await capture(assistant, email="john.smyth@example.com")

    first, second = (r["json"] for r in backend.requests)
    assert second["email"] == "john.smyth@example.com"
    assert first["idempotency_key"] != second["idempotency_key"]


# ---- failures: never claim it was saved ----------------------------------------------


@pytest.mark.parametrize("status", [500, 502, 503, 404])
async def test_server_errors_mean_not_saved(backend, status):
    backend.queue(status, {"success": False, "error": "internal_error", "message": "RAW BACKEND TEXT"})

    result = await capture(agent.Assistant())

    assert result.startswith("NOT SAVED")
    assert "offer to try again" in result
    assert "RAW BACKEND TEXT" not in result


async def test_a_non_json_error_page_is_handled(backend):
    backend.queue(502, "<html>Bad gateway</html>")

    result = await capture(agent.Assistant())

    assert result.startswith("NOT SAVED") and "Bad gateway" not in result


async def test_a_rejected_key_is_reported_as_unavailable_and_logged_without_the_key(backend, caplog):
    backend.queue(401, {"success": False, "error": "unauthorized", "message": "x"})

    with caplog.at_level(logging.DEBUG):
        result = await capture(agent.Assistant())

    assert result.startswith("NOT SAVED") and "offer to try again" in result
    assert "AGENT_API_KEY" in caplog.text
    assert KEY not in caplog.text and KEY not in result


async def test_a_slow_backend_is_reported_as_unconfirmed_and_safe_to_retry(backend, monkeypatch):
    import httpx

    monkeypatch.setattr(lead_service, "LEAD_TIMEOUT", httpx.Timeout(0.3))
    backend.delay = 1.0

    result = await capture(agent.Assistant())

    assert result.startswith("NOT SAVED")
    assert "not known whether" in result
    assert "will not create a duplicate" in result


async def test_a_backend_that_is_not_running_is_handled(monkeypatch):
    monkeypatch.setenv(agent.BACKEND_API_URL_VARIABLE, "http://127.0.0.1:1")
    monkeypatch.setenv(agent.AGENT_API_KEY_VARIABLE, KEY)

    result = await capture(agent.Assistant())

    assert result.startswith("NOT SAVED") and "offer to try again" in result
    assert "127.0.0.1" not in result and KEY not in result


@pytest.mark.parametrize(
    ("url", "key"),
    [(None, KEY), ("http://127.0.0.1:8000", None), ("not-a-url", KEY), ("", "")],
)
async def test_missing_configuration_means_not_saved_and_nothing_is_sent(monkeypatch, caplog, url, key):
    for name, value in ((agent.BACKEND_API_URL_VARIABLE, url), (agent.AGENT_API_KEY_VARIABLE, key)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    with caplog.at_level(logging.DEBUG):
        result = await capture(agent.Assistant())

    assert result.startswith("NOT SAVED")
    assert "BACKEND_API_URL" in caplog.text and KEY not in caplog.text


async def test_an_approved_alternative_is_offered_only_when_configured(backend, monkeypatch):
    backend.queue(503, {"success": False, "error": "x", "message": "x"})
    without = await capture(agent.Assistant())

    monkeypatch.setenv(agent.LEAD_FALLBACK_CONTACT_VARIABLE, "call the front desk on 011 000 0000")
    backend.queue(503, {"success": False, "error": "x", "message": "x"})
    with_alternative = await capture(agent.Assistant(), email="other@example.com")

    assert "011 000 0000" not in without
    assert "011 000 0000" in with_alternative and "approved by the company" in with_alternative


# ---- the backend rejects the details --------------------------------------------------


async def test_an_invalid_email_sends_claude_back_to_the_customer(backend):
    backend.queue(422, {"success": False, "error": "validation_error", "message": "RAW",
                        "errors": [{"field": "email", "message": "Enter a valid email address."}]})

    result = await capture(agent.Assistant())

    assert result.startswith("NOT SAVED")
    assert "email address does not look valid" in result
    assert "read it back and confirm" in result
    assert "Enter a valid email address" not in result and "RAW" not in result


async def test_an_invalid_phone_sends_claude_back_to_the_customer(backend):
    backend.queue(422, {"success": False, "error": "validation_error", "message": "x",
                        "errors": [{"field": "phone", "message": "bad"}]})

    result = await capture(agent.Assistant(), email=None, phone="12")

    assert "phone number does not look valid" in result


async def test_other_rejected_fields_are_named_for_claude_only(backend):
    backend.queue(422, {"success": False, "error": "validation_error", "message": "x",
                        "errors": [{"field": "enquiry_notes", "message": "too long"}]})

    result = await capture(agent.Assistant())

    assert "(enquiry_notes)" in result and "too long" not in result


async def test_a_consent_rejection_is_treated_as_declined(backend):
    backend.queue(422, {"success": False, "error": "validation_error", "message": "x",
                        "errors": [{"field": "contact_consent", "message": "x"}]})

    result = await capture(agent.Assistant())

    assert "permission" in result and "Do not ask again" in result


async def test_a_conflict_asks_which_contact_to_use_then_resends_with_the_choice(backend):
    assistant = agent.Assistant()
    backend.queue(409, {"success": False, "error": "identity_conflict", "message": "x",
                        "choices": ["email", "phone"]})

    first = await capture(assistant, phone="0771234567")
    second = await capture(assistant, phone="0771234567", contact_choice="phone")

    assert first.startswith("NOT SAVED")
    assert "which one they want the team to use" in first and "contact_choice" in first
    assert "other record" in first
    assert second.startswith("SAVED")
    assert "contact_choice" not in backend.requests[0]["json"]
    assert backend.requests[1]["json"]["contact_choice"] == "phone"


# ---- privacy ---------------------------------------------------------------------------


async def test_logs_never_hold_customer_details_the_key_or_the_address(backend, caplog):
    assistant = agent.Assistant()
    backend.queue(503, {"success": False, "error": "x", "message": "x"})
    backend.queue(409, {"success": False, "error": "identity_conflict", "message": "x"})

    with caplog.at_level(logging.DEBUG):
        await capture(assistant, full_name="Private Person", email="private.person@example.com", phone="0779876543")
        await capture(assistant, full_name="Private Person", email="private.person@example.com", phone="0779876543")
        await capture(assistant, full_name="Private Person", email="private.person@example.com", phone="0779876543", contact_choice="email")

    # Only the agent's own logs and its HTTP client's (not the stand-in server's).
    mine = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name.split(".")[0] in {"taskforce-ai-agent", "httpx", "httpcore"}
    )

    assert "Lead capture" in mine
    for private in ("Private Person", "private.person", "9876543", KEY, "127.0.0.1"):
        assert private not in mine


async def test_nothing_is_kept_in_memory_for_a_customer_who_declined(backend):
    assistant = agent.Assistant()

    await capture(assistant, permission=False)

    assert assistant._lead_keys == {} and assistant._saved_leads == set()


# ---- the rest of the agent is unchanged -----------------------------------------------


def test_the_new_instructions_describe_the_collection_flow():
    text = " ".join(agent.Assistant().instructions.split())

    assert "CUSTOMER DETAILS AND FOLLOW-UP" in text
    assert "ONE question at a time" in text
    assert "Either one is enough" in text
    assert "Do not ask which language they prefer" in text
    assert "step 4 AND confirmed step 5" in text
    assert "If the customer corrects a detail" in text
    assert "If the customer refuses permission, save nothing" in text
    assert "never invent or guess" in text.lower()
    assert "books nothing, sends nothing and contacts nobody" in text
    assert "SAVED" in text and "NOT SAVED" in text


def test_the_assistant_may_record_requests_but_still_not_book_or_transfer():
    assert agent.CAN_RECORD_FOLLOW_UP_REQUESTS is True
    assert agent.CAN_ARRANGE_DEMO is False and agent.CAN_CONNECT_TO_TEAM is False

    rule = agent.next_step_rule()
    assert "record their details" in rule
    assert "Do not offer or suggest arranging a demonstration" in rule


def test_the_voice_pipeline_is_untouched():
    source = Path(agent.__file__).read_text(encoding="utf-8")
    assistant = agent.Assistant()

    assert assistant.llm.model == "claude-sonnet-4-6"
    # Recognition now follows the conversation language (the approved change): same model, no per-utterance guessing.
    assert 'model="whisper-large-v3-turbo"' in source and "detect_language=False" in source and "detect_language=True" not in source
    assert "azure.TTS(" in source and 'voice="en-IN-NeerjaNeural"' in source
    assert 'inference.VAD' in source and 'model="silero"' in source
    assert 'turn_detection="vad"' in source
    assert agent.LANGUAGES["ta"]["voice"] == "ta-LK-SaranyaNeural"
    assert agent.LANGUAGES["si"]["voice"] == "si-LK-ThiliniNeural"
    assert re.search(r"async def switch_to_sinhala", source)


def test_no_database_is_touched_by_the_agent():
    source = "\n".join(p.read_text(encoding="utf-8") for p in Path(agent.__file__).parent.glob("*.py")).lower()

    for forbidden in ("psycopg", "sqlalchemy", "asyncpg", "postgresql://"):
        assert forbidden not in source


async def test_the_json_the_backend_receives_is_plain_json(backend):
    await capture(agent.Assistant(), full_name="நிமல் பெரேரா", enquiry_notes="ආයුබෝවන්")

    body = json.loads(json.dumps(backend.requests[0]["json"], ensure_ascii=False))

    assert body["full_name"] == "நிமல் பெரேரா" and body["enquiry_notes"] == "ආයුබෝවන්"
