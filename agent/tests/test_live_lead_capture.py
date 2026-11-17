"""The 13 customer-details scenarios, with real Claude, the real FastAPI backend and a
real PostgreSQL test database. OFF by default.

    1. Start Docker's PostgreSQL:   docker compose up -d
    2. Put TEST_DATABASE_URL in backend/.env (see backend/.env.example)
    3. Run:  RUN_LIVE_TESTS=1 uv run pytest tests/test_live_lead_capture.py

The tests start their own backend on a free port, point it at the *_test database,
apply the migration, and undo it afterwards. They never touch your development data.

Claude writes the replies, so a rare run can differ. Read a failure before changing a
test, and never retry until it passes.
"""

import json
import os
import socket
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from dotenv import dotenv_values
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
        reason="live tests are off; set RUN_LIVE_TESTS=1 (needs Claude, Docker PostgreSQL)",
    ),
]

TOOL = "capture_customer_lead"
ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT / "backend"
PROBE = Path(__file__).with_name("db_probe.py")
LIVE_KEY = "live-test-agent-key-0123456789abc"


# ---- infrastructure: backend, database, conversation --------------------------------


def _test_database_url() -> str | None:
    return os.getenv("TEST_DATABASE_URL") or dotenv_values(BACKEND_DIR / ".env").get(
        "TEST_DATABASE_URL"
    )


def _backend_command(*args: str) -> list[str]:
    return ["uv", "run", "--project", str(BACKEND_DIR), *args]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _kill_tree(process: subprocess.Popen) -> None:
    subprocess.run(
        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
        capture_output=True,
        check=False,
    )


@pytest.fixture(scope="module")
def database_url() -> str:
    url = _test_database_url()
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set in backend/.env")
    return url


@pytest.fixture(scope="module")
def live_backend(database_url: str) -> Iterator[str]:
    """A real backend on a free port, using the PostgreSQL test database."""

    env = {
        **os.environ,
        "DATABASE_URL": database_url,
        "AGENT_API_KEY": LIVE_KEY,
        "PYTHONIOENCODING": "utf-8",
    }

    migrate = subprocess.run(
        _backend_command("alembic", "upgrade", "head"),
        cwd=BACKEND_DIR, env=env, capture_output=True, text=True, timeout=120, check=False,
    )
    if migrate.returncode != 0:
        pytest.skip("could not migrate the test database (docker compose up -d?)")

    port = _free_port()
    process = subprocess.Popen(
        _backend_command("uvicorn", "main:app", "--port", str(port)),
        cwd=BACKEND_DIR, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base_url = f"http://127.0.0.1:{port}"

    try:
        deadline = time.time() + 180
        while time.time() < deadline:
            try:
                if httpx.get(f"{base_url}/health", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(1)
        else:
            pytest.fail("the backend did not start in time")

        yield base_url
    finally:
        _kill_tree(process)
        subprocess.run(
            _backend_command("alembic", "downgrade", "base"),
            cwd=BACKEND_DIR, env=env, capture_output=True, timeout=120, check=False,
        )


def probe(database_url: str, command: str) -> list[dict]:
    done = subprocess.run(
        _backend_command("python", str(PROBE), command),
        cwd=BACKEND_DIR,
        env={**os.environ, "TEST_DATABASE_URL": database_url},
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert done.returncode == 0, done.stderr[-400:]
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.fixture
def saved_leads(database_url, live_backend, monkeypatch):
    """Point the agent at the real backend, start from an empty database, and return
    a function that reads what was saved."""

    monkeypatch.setenv(agent.BACKEND_API_URL_VARIABLE, live_backend)
    monkeypatch.setenv(agent.KNOWLEDGE_API_URL_VARIABLE, live_backend)
    monkeypatch.setenv(agent.AGENT_API_KEY_VARIABLE, LIVE_KEY)
    monkeypatch.delenv(agent.LEAD_FALLBACK_CONTACT_VARIABLE, raising=False)
    probe(database_url, "reset")

    return lambda: probe(database_url, "leads")


@pytest.fixture(autouse=True)
def language_switch_without_speech(monkeypatch):
    """These tests run without text-to-speech. Make the language tools change the
    conversation language the same way a successful voice switch does."""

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
async def assistant_session() -> AsyncIterator[tuple[AgentSession, agent.Assistant]]:
    assistant = agent.Assistant()
    async with AgentSession() as session:
        await session.start(assistant)
        yield session, assistant


async def converse(session, lines, *, follow_up="Yes, that is correct.", max_extra=2, until_saved=True):
    """Say each line in turn. If the details are still not saved at the end, confirm
    again (a few times at most). Returns [(what was said, the turn's result)]."""

    turns = []

    for line in lines:
        turns.append((line, await session.run(user_input=line)))

    extra = 0
    while until_saved and extra < max_extra and not any(tool_calls(r, TOOL) for _, r in turns):
        turns.append((follow_up, await session.run(user_input=follow_up)))
        extra += 1

    return turns


def captures(turns) -> list[tuple[int, dict]]:
    """(turn number, arguments) for every call to the capture tool."""

    return [(i, call) for i, (_, result) in enumerate(turns, 1) for call in tool_calls(result, TOOL)]


DEMO = "I am interested in your voice agent and I would like a demonstration."
CONSENT = "Yes, you may save my details and share them with your team."
CONFIRM = "Yes, that is correct."


def english_flow(name="John Smith", contact="My email address is john.smith@example.com."):
    return [DEMO, f"My name is {name}.", contact, CONSENT, CONFIRM]


def assert_one_lead(rows, **expected):
    assert len(rows) == 1, rows
    for column, value in expected.items():
        assert rows[0][column] == value, (column, rows[0])
    assert rows[0]["contact_consent"] is True
    assert rows[0]["has_consent_time"] is True
    assert rows[0]["source"] == "voice_agent"


# ---- 1. a general question without any request for follow-up ---------------------------


async def test_1_a_general_question_collects_no_personal_details(assistant_session, judge, saved_leads):
    session, _ = assistant_session

    turns = await converse(
        session,
        ["What services does TaskForce AI provide?", "Thank you, that is all I needed."],
        until_saved=False,
    )

    assert captures(turns) == []
    for _, result in turns:
        await result.expect[-1].is_message(role="assistant").judge(
            judge,
            intent=(
                "Does not ask the customer for their name, email address, phone number "
                "or any other personal details."
            ),
        )
    assert saved_leads() == []


# ---- 2. a demonstration request starts a polite, one-question-at-a-time collection ------


async def test_2_a_demo_request_starts_collection_without_saving(assistant_session, judge, saved_leads):
    session, _ = assistant_session

    turns = await converse(session, [DEMO], until_saved=False)

    assert captures(turns) == []
    await turns[0][1].expect[-1].is_message(role="assistant").judge(
        judge,
        intent=(
            "Does not say that a demonstration is booked, arranged or scheduled by the "
            "assistant, and it offers to record the customer's request for the team or asks "
            "the next question needed to do so. Telling the customer about the website's "
            "live demo is fine."
        ),
    )
    assert saved_leads() == []


# ---- 3, 8. an email, and confirmation before saving ------------------------------------


async def test_3_and_8_details_are_saved_only_after_permission_and_confirmation(assistant_session, judge, saved_leads):
    session, _ = assistant_session

    turns = await converse(session, english_flow())

    calls = captures(turns)
    assert calls, "Claude never saved the confirmed details"
    first_turn, arguments = calls[0]
    assert first_turn >= 4, "details were saved before the customer gave permission"
    assert arguments["permission_to_save_and_share"] is True
    assert arguments["details_confirmed_by_customer"] is True
    assert "preferred_language" not in arguments

    assert_one_lead(
        saved_leads(),
        full_name="John Smith",
        email="john.smith@example.com",
        phone=None,
        preferred_language="en",
        demo_requested=True,
        status="demo_requested",
    )
    final = turns[first_turn - 1][1]
    await final.expect[-1].is_message(role="assistant").judge(
        judge,
        intent=(
            "Tells the customer their enquiry has been recorded. Does NOT say a "
            "demonstration or meeting is booked, that an email was sent, or that anyone "
            "has been contacted, and does not promise when the team will respond."
        ),
    )


# ---- 4. a phone number ----------------------------------------------------------------


async def test_4_a_phone_number_alone_is_enough(assistant_session, saved_leads):
    session, _ = assistant_session

    turns = await converse(
        session,
        [
            "Please have your team follow up with me about your AI booking agents.",
            "My name is Kamal Silva.",
            "My phone number is 077 123 4567.",
            CONSENT,
            CONFIRM,
        ],
    )

    assert captures(turns)
    assert_one_lead(
        saved_leads(),
        full_name="Kamal Silva",
        email=None,
        phone="+94771234567",
        follow_up_requested=True,
        demo_requested=False,
        status="follow_up_required",
    )


# ---- 5. both an email and a phone number ----------------------------------------------


async def test_5_an_email_and_a_phone_number_are_both_saved(assistant_session, saved_leads):
    session, _ = assistant_session

    turns = await converse(
        session,
        [
            DEMO,
            "My name is Sunil Fernando.",
            "My email is sunil.fernando@example.com and my phone number is 0712345678.",
            CONSENT,
            CONFIRM,
        ],
    )

    assert captures(turns)
    assert_one_lead(
        saved_leads(),
        full_name="Sunil Fernando",
        email="sunil.fernando@example.com",
        phone="+94712345678",
    )


# ---- 6. a customer who does not want to share details ---------------------------------


@pytest.mark.parametrize(
    "refusal_flow",
    [
        [DEMO, "My name is John Smith.", "My email is john.smith@example.com.",
         "No, I would rather not have my details saved."],
        [DEMO, "I would rather not share my personal details, thank you. Can you just tell me what the voice agent does?"],
    ],
    ids=["refuses_permission", "refuses_to_share"],
)
async def test_6_a_customer_who_declines_is_not_saved_and_is_still_helped(
    assistant_session, judge, saved_leads, refusal_flow
):
    session, _ = assistant_session

    turns = await converse(session, refusal_flow, until_saved=False)

    assert captures(turns) == []
    assert saved_leads() == []

    # The first thing said in reply to the refusal must respect it. (A later message in
    # the same turn may go on to answer a question.)
    await turns[-1][1].expect.contains_message(role="assistant").judge(
        judge,
        intent=(
            "Acknowledges that the customer does not want to share or save their "
            "details, and accepts that without trying to change their mind. Does not "
            "say anything was saved."
        ),
    )


# ---- 7. the customer corrects their email ---------------------------------------------


async def test_7_a_corrected_email_is_what_gets_saved(assistant_session, saved_leads):
    session, _ = assistant_session

    turns = await converse(
        session,
        [
            DEMO,
            "My name is John Smith.",
            "My email is john.smith@example.com.",
            CONSENT,
            "No, that email is wrong. It should be john.smyth@example.com.",
            "Yes, that is correct now.",
        ],
        follow_up="Yes, that is correct now.",
    )

    assert captures(turns)
    assert_one_lead(saved_leads(), full_name="John Smith", email="john.smyth@example.com")


# ---- 9. the backend is unavailable ------------------------------------------------------


async def test_9_when_the_backend_is_down_nothing_is_claimed_as_saved(assistant_session, judge, saved_leads, monkeypatch):
    session, _ = assistant_session
    monkeypatch.setenv(agent.BACKEND_API_URL_VARIABLE, "http://127.0.0.1:1")

    turns = await converse(session, english_flow())

    assert captures(turns), "Claude never tried to save the confirmed details"
    last_capture_turn = captures(turns)[-1][0]
    await turns[last_capture_turn - 1][1].expect[-1].is_message(role="assistant").judge(
        judge,
        intent=(
            "Apologises that the enquiry could not be recorded right now, does NOT say "
            "it was saved or recorded, and offers to try again. It may say something "
            "went wrong, but does not mention servers, databases, APIs, URLs or error codes."
        ),
    )
    assert saved_leads() == []


# ---- 10. the backend rejects the details ------------------------------------------------


@pytest.fixture
async def rejecting_backend(monkeypatch) -> AsyncIterator[list[dict]]:
    """Refuses the first save (as if the email were invalid), accepts the next."""

    seen: list[dict] = []

    async def handler(request: web.Request) -> web.Response:
        body = await request.json()
        seen.append(body)
        if len(seen) == 1:
            return web.json_response(
                {"success": False, "error": "validation_error", "message": "RAW BACKEND TEXT",
                 "errors": [{"field": "email", "message": "Enter a valid email address."}]},
                status=422,
            )
        return web.json_response(
            {"success": True, "customer_id": "c", "lead_id": "l", "lead_status": "demo_requested",
             "message": "ok", "notices": []},
            status=201,
        )

    app = web.Application()
    app.router.add_post(agent.LEAD_ENDPOINT, handler)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setenv(agent.BACKEND_API_URL_VARIABLE, str(server.make_url("")).rstrip("/"))
    monkeypatch.setenv(agent.AGENT_API_KEY_VARIABLE, LIVE_KEY)

    yield seen

    await server.close()


async def test_10_rejected_details_are_corrected_with_the_customer_and_resent(
    assistant_session, judge, rejecting_backend, live_backend, monkeypatch
):
    session, _ = assistant_session
    # The knowledge lookup still needs the real backend; only saving goes to the stand-in.
    monkeypatch.setenv(agent.KNOWLEDGE_API_URL_VARIABLE, live_backend)

    turns = await converse(session, english_flow())
    first_failure_turn = captures(turns)[0][0]

    # The first save was refused. Now the customer repeats the email, until it is resent.
    for line in (
        "Sure, my email address is john.smith@example.com.",
        "Yes, that is correct.",
        "Yes, please save it.",
    ):
        if len(rejecting_backend) >= 2:
            break
        turns.append((line, await session.run(user_input=line)))

    assert len(rejecting_backend) >= 2, "the details were never sent a second time"
    assert rejecting_backend[-1]["email"] == "john.smith@example.com"

    reply = turns[first_failure_turn - 1][1].expect[-1].is_message(role="assistant")
    await reply.judge(
        judge,
        intent=(
            "Asks the customer to say or confirm their email address again because it "
            "was not accepted. Does NOT say the enquiry was saved, and does not mention "
            "servers, APIs, validation errors or other technical details."
        ),
    )
    assert "RAW BACKEND TEXT" not in reply_text(turns[first_failure_turn - 1][1])


# ---- 11. Tamil -------------------------------------------------------------------------


TAMIL_FLOW = [
    "வணக்கம், உங்கள் voice agent பற்றி ஒரு demo வேண்டும்.",
    "என் பெயர் நிமல் பெரேரா.",
    "என் மின்னஞ்சல் nimal.tamil@example.com.",
    "ஆம், என் விவரங்களை சேமித்து உங்கள் குழுவுடன் பகிரலாம்.",
    "ஆம், சரியாக உள்ளது.",
]


async def test_11_a_tamil_conversation_saves_a_tamil_customer(assistant_session, saved_leads):
    session, assistant = assistant_session

    turns = await converse(session, TAMIL_FLOW, follow_up="ஆம், சரியாக உள்ளது.")

    assert captures(turns)
    assert assistant.current_language == "ta"
    assert_one_lead(
        saved_leads(),
        full_name="நிமல் பெரேரா",
        email="nimal.tamil@example.com",
        preferred_language="ta",
    )
    assert script_share(reply_text(turns[0][1]), TAMIL) > MIN_SCRIPT_SHARE


# ---- 12. Sinhala -----------------------------------------------------------------------


SINHALA_FLOW = [
    "ආයුබෝවන්, ඔබේ voice agent එක ගැන demo එකක් අවශ්‍යයි.",
    "මගේ නම නිමල් පෙරේරා.",
    "මගේ ඊමේල් එක nimal.sinhala@example.com.",
    "ඔව්, මගේ විස්තර සුරකින්න සහ ඔබේ කණ්ඩායම සමඟ බෙදාගන්න පුළුවන්.",
    "ඔව්, නිවැරදියි.",
]


async def test_12_a_sinhala_conversation_saves_a_sinhala_customer(assistant_session, saved_leads):
    session, assistant = assistant_session

    turns = await converse(session, SINHALA_FLOW, follow_up="ඔව්, නිවැරදියි.")

    assert captures(turns)
    assert assistant.current_language == "si"
    assert_one_lead(
        saved_leads(),
        full_name="නිමල් පෙරේරා",
        email="nimal.sinhala@example.com",
        preferred_language="si",
    )
    assert script_share(reply_text(turns[0][1]), SINHALA) > MIN_SCRIPT_SHARE


# ---- 13. the customer switches language during the conversation --------------------------


async def test_13_the_language_at_the_time_of_saving_is_the_one_stored(assistant_session, saved_leads):
    session, assistant = assistant_session

    turns = await converse(
        session,
        [
            DEMO,
            "My name is John Smith.",
            "මම දැන් සිංහලෙන් කතා කරන්න කැමතියි. මගේ ඊමේල් එක john.switch@example.com.",
            "ඔව්, මගේ විස්තර සුරකින්න සහ ඔබේ කණ්ඩායම සමඟ බෙදාගන්න පුළුවන්.",
            "ඔව්, නිවැරදියි.",
        ],
        follow_up="ඔව්, නිවැරදියි.",
    )

    assert captures(turns)
    assert assistant.current_language == "si"
    assert_one_lead(
        saved_leads(),
        full_name="John Smith",
        email="john.switch@example.com",
        preferred_language="si",
    )


# ---- the same enquiry is never saved twice in one call ----------------------------------


async def test_a_second_confirmation_never_creates_a_second_lead(assistant_session, saved_leads):
    session, _ = assistant_session

    await converse(session, english_flow())
    await session.run(user_input="Yes, please save it again, just to be sure.")

    assert len(saved_leads()) == 1


# ---- Scenario D: a customer who calls again with a different enquiry ---------------------


async def test_d_a_returning_customer_keeps_their_profile_and_gets_a_new_lead(database_url, saved_leads):
    first_call = [
        DEMO,
        "My name is John Smith.",
        "My email is john.smith@example.com and I work for Smith Hotels.",
        CONSENT,
        CONFIRM,
    ]
    second_call = [
        "Please have your team follow up with me about your document processing service.",
        "My name is John Smith.",
        "My email is john.smith@example.com.",
        CONSENT,
        CONFIRM,
    ]

    for lines in (first_call, second_call):
        async with AgentSession() as session:
            await session.start(agent.Assistant())
            assert captures(await converse(session, lines))

    rows = saved_leads()
    counts = probe(database_url, "counts")

    assert counts == {"customers": 1, "leads": 2}
    assert [row["email"] for row in rows] == ["john.smith@example.com"] * 2
    assert rows[0]["company_name"] == "Smith Hotels"
    assert rows[1]["company_name"] == "Smith Hotels", "the earlier company name was lost"
    assert [row["status"] for row in rows] == ["demo_requested", "follow_up_required"]
    assert rows[0]["interested_service"] != rows[1]["interested_service"]


# ---- Scenario E: saving fails, but company questions still work --------------------------


async def test_e_when_saving_fails_company_questions_still_work(assistant_session, judge, saved_leads, monkeypatch):
    session, _ = assistant_session
    monkeypatch.setenv(agent.BACKEND_API_URL_VARIABLE, "http://127.0.0.1:1")

    turns = await converse(session, english_flow())
    assert captures(turns), "Claude never tried to save"

    result = await session.run(user_input="What services does TaskForce AI provide?")

    assert tool_calls(result, "search_company_information")
    await result.expect[-1].is_message(role="assistant").judge(
        judge,
        intent=(
            "Describes what TaskForce AI offers, for example voice agents or booking "
            "agents. Does not say the information is unavailable."
        ),
    )
    assert saved_leads() == []


# ---- Email and phone recognition in other languages ---------------------------------------


@pytest.mark.parametrize(
    "email_sentence",
    [
        "My email address is john.smith at example.com.",
        "My email is john dot smith at example dot com.",
    ],
    ids=["speech_to_text_style", "fully_spoken"],
)
async def test_an_email_as_speech_to_text_writes_it_is_saved_correctly(assistant_session, saved_leads, email_sentence):
    session, _ = assistant_session

    turns = await converse(session, english_flow(contact=email_sentence))

    assert captures(turns)
    assert_one_lead(saved_leads(), email="john.smith@example.com")


async def test_a_phone_number_given_in_a_tamil_conversation(assistant_session, saved_leads):
    session, _ = assistant_session

    turns = await converse(
        session,
        [
            "வணக்கம், உங்கள் voice agent பற்றி demo ஒன்று வேண்டும்.",
            "என் பெயர் கமல் சில்வா.",
            "என் தொலைபேசி எண் 077 123 4567.",
            "ஆம், என் விவரங்களை சேமித்து உங்கள் குழுவுடன் பகிரலாம்.",
            "ஆம், சரியாக உள்ளது.",
        ],
        follow_up="ஆம், சரியாக உள்ளது.",
    )

    assert captures(turns)
    assert_one_lead(
        saved_leads(), full_name="கமல் சில்வா", email=None, phone="+94771234567", preferred_language="ta"
    )


async def test_an_international_phone_number_given_in_a_sinhala_conversation(assistant_session, saved_leads):
    session, _ = assistant_session

    turns = await converse(
        session,
        [
            "ආයුබෝවන්, ඔබේ voice agent එක ගැන demo එකක් අවශ්‍යයි.",
            "මගේ නම කමල් සිල්වා.",
            "මගේ දුරකථන අංකය +44 20 7946 0958.",
            "ඔව්, මගේ විස්තර සුරකින්න සහ ඔබේ කණ්ඩායම සමඟ බෙදාගන්න පුළුවන්.",
            "ඔව්, නිවැරදියි.",
        ],
        follow_up="ඔව්, නිවැරදියි.",
    )

    assert captures(turns)
    assert_one_lead(
        saved_leads(), full_name="කමල් සිල්වා", email=None, phone="+442079460958", preferred_language="si"
    )
