"""Language-aware recognition: Groq Whisper, the Azure voice and the conversation language move together.

Mocked providers only (no network, no AI calls). The real Groq plugin object is used so that the
recognition language the SDK would really send is checked. Whether real speech is recognised well is
checked by hand (see the manual test in the report).
"""

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest
from livekit.agents import AgentSession, llm
from livekit.agents.llm import ChatChunk, ChoiceDelta
from livekit.agents.voice import Agent

import agent as agent_module
from language_channel import CHANGED_METHOD, SET_METHOD, LanguageChannel

EXPECTED_STT = {"en": "en", "ta": "ta", "si": "si"}


@pytest.fixture(autouse=True)
def groq_key(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key-not-real")


class FakeTTS:
    def __init__(self, error: Exception | None = None):
        self.calls: list[dict] = []
        self.error = error

    def update_options(self, **options):
        if self.error:
            raise self.error
        self.calls.append(options)


class FakeTracker:
    def __init__(self):
        self.languages: list[str] = []

    def set_language(self, code):
        self.languages.append(code)


class Calls:
    def __init__(self):
        self.replies: list[str] = []

    def generate_reply(self, *, instructions):
        self.replies.append(instructions)


def make(monkeypatch, *, tts_error=None, stt=None):
    """An Assistant on a fake session that uses the REAL Groq STT object and a fake Azure TTS."""

    assistant = agent_module.Assistant()
    stt = stt or agent_module.build_stt()
    tts = FakeTTS(tts_error)
    calls = Calls()
    session = SimpleNamespace(stt=stt, tts=tts, generate_reply=calls.generate_reply)
    monkeypatch.setattr(agent_module.Assistant, "session", property(lambda self: session))
    assistant.tracker = FakeTracker()
    announced: list[str] = []

    async def notify(code):
        announced.append(code)

    monkeypatch.setattr(assistant.language_channel, "notify", notify)
    return assistant, stt, tts, calls, announced


# ---- 1-3. initial recognition configuration -------------------------------------------------------------------


def test_recognition_starts_in_english_with_detection_off_and_the_same_model():
    stt = agent_module.build_stt()

    assert stt.model == "whisper-large-v3-turbo"  # unchanged
    assert stt._opts.languages == ["en"] and stt._opts.detect_language is False


@pytest.mark.parametrize("code", ["en", "ta", "si"])
async def test_every_language_maps_to_its_groq_and_azure_settings(code):
    config = agent_module.LANGUAGES[code]

    assert config["stt_language"] == EXPECTED_STT[code]
    assert config["tts_language"] and config["voice"]  # the Azure voices are the existing ones
    assert {c: agent_module.LANGUAGES[c]["voice"] for c in agent_module.LANGUAGES} == {
        "en": "en-IN-NeerjaNeural",
        "ta": "ta-LK-SaranyaNeural",
        "si": "si-LK-ThiliniNeural",
    }


# ---- 4-7. switching keeps recognition, voice and conversation language together -------------------------------------


@pytest.mark.parametrize(("code", "voice"), [("ta", "ta-LK-SaranyaNeural"), ("si", "si-LK-ThiliniNeural")])
async def test_switching_from_english_moves_recognition_and_voice_together(monkeypatch, code, voice):
    assistant, stt, tts, _, announced = make(monkeypatch)

    result = await assistant._switch_language(code)

    assert stt._opts.languages == [code]
    assert tts.calls == [{"language": agent_module.LANGUAGES[code]["tts_language"], "voice": voice}]
    assert assistant.current_language == code and assistant.tracker.languages == [code]
    assert "successfully changed" in result and announced == [code]


async def test_switching_back_to_english_restores_english_recognition(monkeypatch):
    assistant, stt, tts, _, _ = make(monkeypatch)
    await assistant._switch_language("ta")

    await assistant._switch_language("en")

    assert stt._opts.languages == ["en"] and stt._opts.prompt == agent_module.LANGUAGES["en"]["stt_prompt"]
    assert tts.calls[-1]["voice"] == "en-IN-NeerjaNeural" and assistant.current_language == "en"


async def test_every_step_of_a_sequence_leaves_all_three_in_step(monkeypatch):
    assistant, stt, tts, _, _ = make(monkeypatch)

    for code in ("ta", "si", "en", "si", "ta", "en"):
        await assistant._switch_language(code)
        config = agent_module.LANGUAGES[assistant.current_language]
        assert stt._opts.languages == [config["stt_language"]]
        assert tts.calls[-1] == {"language": config["tts_language"], "voice": config["voice"]}
        assert assistant.current_language == code


async def test_asking_for_the_current_language_changes_nothing(monkeypatch):
    assistant, stt, tts, _, announced = make(monkeypatch)

    result = await assistant._switch_language("en")

    assert "already" in result and tts.calls == [] and announced == [] and stt._opts.languages == ["en"]


async def test_two_switches_at_once_still_end_consistent(monkeypatch):
    assistant, stt, tts, _, _ = make(monkeypatch)

    await asyncio.gather(assistant._switch_language("ta"), assistant._switch_language("si"))

    config = agent_module.LANGUAGES[assistant.current_language]
    assert stt._opts.languages == [config["stt_language"]]
    assert tts.calls[-1]["voice"] == config["voice"]


# ---- 8. failure and recovery -------------------------------------------------------------------------------------


async def test_a_recognition_failure_changes_nothing_and_is_not_reported_as_success(monkeypatch, caplog):
    class BrokenSTT:
        def update_options(self, **options):
            raise RuntimeError("boom with john@example.com")

    assistant, _, tts, _, announced = make(monkeypatch, stt=BrokenSTT())

    with caplog.at_level(logging.INFO):
        result = await assistant._switch_language("ta")

    assert tts.calls == []  # the voice was never switched
    assert assistant.current_language == "en" and announced == []
    assert "NOT changed" in result and "successfully" not in result.lower()
    assert assistant.tracker.languages == []


async def test_a_voice_failure_puts_recognition_back_and_is_not_reported_as_success(monkeypatch):
    assistant, stt, _tts, _, announced = make(monkeypatch, tts_error=RuntimeError("azure down"))

    result = await assistant._switch_language("si")

    assert stt._opts.languages == ["en"]  # restored: recognition and voice still agree
    assert stt._opts.prompt == agent_module.LANGUAGES["en"]["stt_prompt"]
    assert assistant.current_language == "en" and announced == []
    assert "NOT changed" in result and "stays in English" in result


async def test_if_the_undo_also_fails_the_problem_is_reported_not_hidden(monkeypatch, caplog):
    class UndoFails:
        def __init__(self):
            self.count = 0

        def update_options(self, **options):
            self.count += 1
            if self.count > 1:
                raise RuntimeError("cannot undo")

    assistant, _, _, _, announced = make(monkeypatch, tts_error=RuntimeError("azure down"), stt=UndoFails())

    with caplog.at_level(logging.ERROR):
        result = await assistant._switch_language("ta")

    assert assistant.current_language == "en" and announced == []
    assert "could NOT be changed" in result and "Do not say the language changed" in result
    assert any("could not be undone" in record.getMessage() for record in caplog.records)


async def test_failure_logs_carry_no_customer_text(monkeypatch, caplog):
    assistant, _, _, _, _ = make(monkeypatch, tts_error=RuntimeError("azure down"))

    with caplog.at_level(logging.INFO):
        await assistant._switch_language("ta")

    logged = " ".join(record.getMessage() for record in caplog.records)
    assert "Tamil" in logged and "@" not in logged


async def test_without_speech_services_the_switch_is_refused(monkeypatch):
    assistant, _, _, _, _ = make(monkeypatch)
    monkeypatch.setattr(agent_module.Assistant, "session", property(lambda self: SimpleNamespace(stt=None, tts=None)))

    result = await assistant._switch_language("ta")

    assert "NOT changed" in result and assistant.current_language == "en"


# ---- the website selector during a call ----------------------------------------------------------------------------


async def test_a_selection_on_screen_switches_everything_and_tells_claude(monkeypatch):
    assistant, stt, _tts, calls, announced = make(monkeypatch)

    changed = await assistant.change_language_from_screen("ta")

    assert changed and stt._opts.languages == ["ta"] and assistant.current_language == "ta"
    assert announced == ["ta"] and len(calls.replies) == 1 and "Tamil" in calls.replies[0]


async def test_a_failed_selection_on_screen_is_reported_and_claude_is_not_told_it_changed(monkeypatch):
    assistant, _, _, calls, _ = make(monkeypatch, tts_error=RuntimeError("azure down"))

    assert await assistant.change_language_from_screen("si") is False
    assert calls.replies == [] and assistant.current_language == "en"
    assert await assistant.change_language_from_screen("fr") is False  # unsupported codes are refused


class FakeLocalParticipant:
    def __init__(self):
        self.registered: dict = {}
        self.sent: list[dict] = []

    def register_rpc_method(self, name, handler):
        self.registered[name] = handler

    async def perform_rpc(self, **kwargs):
        self.sent.append(kwargs)
        return "{}"


def channel_for(monkeypatch, **kw):
    assistant, stt, _tts, _calls, _ = make(monkeypatch, **kw)
    room = SimpleNamespace(local_participant=FakeLocalParticipant())
    channel = LanguageChannel(assistant)
    channel.attach(room=room, participant=SimpleNamespace(identity="web-1"))
    return assistant, channel, room, stt


def rpc(caller, payload):
    return SimpleNamespace(caller_identity=caller, payload=payload if isinstance(payload, str) else json.dumps(payload))


async def test_the_channel_registers_one_method_and_answers_with_the_real_language(monkeypatch):
    _assistant, _channel, room, stt = channel_for(monkeypatch)
    handler = room.local_participant.registered[SET_METHOD]

    reply = json.loads(await handler(rpc("web-1", {"language": "si"})))

    assert reply == {"ok": True, "language": "si"} and stt._opts.languages == ["si"]


async def test_a_failed_change_answers_with_the_unchanged_language(monkeypatch):
    _assistant, _channel, room, stt = channel_for(monkeypatch, tts_error=RuntimeError("azure down"))
    handler = room.local_participant.registered[SET_METHOD]

    reply = json.loads(await handler(rpc("web-1", {"language": "ta"})))

    assert reply == {"ok": False, "language": "en"} and stt._opts.languages == ["en"]


@pytest.mark.parametrize("payload", ["not json", {"language": "fr"}, {"lang": "ta"}, {"language": None}, "[1]"])
async def test_bad_requests_are_refused_and_change_nothing(monkeypatch, payload):
    _assistant, _channel, room, stt = channel_for(monkeypatch)
    handler = room.local_participant.registered[SET_METHOD]

    reply = json.loads(await handler(rpc("web-1", payload)))

    assert reply["ok"] is False and reply["language"] == "en" and stt._opts.languages == ["en"]


async def test_only_this_calls_own_browser_may_change_the_language(monkeypatch):
    _assistant, _channel, room, stt = channel_for(monkeypatch)
    handler = room.local_participant.registered[SET_METHOD]

    reply = json.loads(await handler(rpc("someone-else", {"language": "ta"})))

    assert reply["ok"] is False and reply["error"] == "not_allowed" and stt._opts.languages == ["en"]


async def test_the_page_is_told_which_language_is_really_in_use():
    assistant = SimpleNamespace(current_language="ta")
    channel = LanguageChannel(assistant)
    room = SimpleNamespace(local_participant=FakeLocalParticipant())
    channel.attach(room=room, participant=SimpleNamespace(identity="web-1"))

    await channel.notify("ta")
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    sent = room.local_participant.sent
    assert len(sent) == 1 and sent[0]["method"] == CHANGED_METHOD and sent[0]["destination_identity"] == "web-1"
    assert json.loads(sent[0]["payload"]) == {"language": "ta"}


async def test_without_a_website_participant_nothing_is_registered_or_sent():
    channel = LanguageChannel(SimpleNamespace(current_language="en"))
    room = SimpleNamespace(local_participant=FakeLocalParticipant())

    channel.attach(room=room, participant=None)
    await channel.notify("ta")

    assert room.local_participant.registered == {} and room.local_participant.sent == []


# ---- 9. vocabulary prompt ----------------------------------------------------------------------------------------------


def test_the_english_prompt_is_a_short_vocabulary_list_without_commands():
    prompt = agent_module.LANGUAGES["en"]["stt_prompt"]

    for term in ("TaskForce AI", "demonstration", "AI voice agent", "appointment", "Google Meet",
                 "customer enquiries", "calendar availability"):
        assert term in prompt
    lowered = prompt.lower()
    assert "livekit" not in lowered and "developer" not in lowered
    for command in ("book a demo", "i want", "please", "yes", "confirm"):
        assert command not in lowered  # nothing Whisper could echo as a request on noise
    assert len(prompt) < 200


@pytest.mark.parametrize("code", ["ta", "si"])
def test_tamil_and_sinhala_prompts_hold_only_latin_brand_terms(code):
    prompt = agent_module.LANGUAGES[code]["stt_prompt"]

    assert prompt == "TaskForce AI, Google Meet." and prompt.isascii()


async def test_the_prompt_moves_with_the_language(monkeypatch):
    assistant, stt, _, _, _ = make(monkeypatch)

    await assistant._switch_language("ta")
    assert stt._opts.prompt == agent_module.LANGUAGES["ta"]["stt_prompt"]
    await assistant._switch_language("en")
    assert stt._opts.prompt == agent_module.LANGUAGES["en"]["stt_prompt"]


# ---- 10 + 11. unclear transcription recovery, booking safeguards unchanged -----------------------------------------------


def test_an_unclear_transcription_is_clarified_not_treated_as_a_language_change_or_a_booking():
    text = " ".join(agent_module.Assistant().instructions.split())

    assert "Never change the language, and never ask which language they prefer, because of one unclear" in text
    assert "Sorry, did you mean you would like to book a demonstration?" in text
    assert "Never invent what the customer wants" in text
    assert "A guess is never a request or a confirmation" in text
    assert "Change the language only when the customer clearly and intentionally asks" in text
    assert "If the language is unclear, politely ask" not in text  # the old behaviour is gone


def test_the_existing_booking_confirmation_rules_are_still_in_the_instructions():
    text = " ".join(agent_module.Assistant().instructions.split())

    assert "Choosing a time is NOT confirmation. Only a clear yes is." in text
    assert "never treat an unrelated acknowledgement" in text  # the interruption wording from the last change
    assert "confirm_contact_on_screen" in text and "book_demo_appointment" in text


def test_the_switch_tools_still_exist_and_say_they_are_for_clear_requests():
    tools = {t.id: t for t in agent_module.Assistant().tools}

    for name, language in (("switch_to_english", "English"), ("switch_to_tamil", "Tamil"), ("switch_to_sinhala", "Sinhala")):
        assert name in tools
        assert language in tools[name].info.description and "clearly asks" in tools[name].info.description


# ---- 12. the interruption settings are untouched ------------------------------------------------------------------------


def test_the_interruption_settings_are_exactly_as_before():
    assert agent_module.INTERRUPTION_OPTIONS == {
        "min_duration": 0.4,
        "resume_false_interruption": True,
        "false_interruption_timeout": 3.0,
        "discard_audio_if_uninterruptible": False,
    }


# ---- 13. a committed customer turn produces a reply ----------------------------------------------------------------------


class _Stream(llm.LLMStream):
    async def _run(self) -> None:
        self._event_ch.send_nowait(
            ChatChunk(id="1", delta=ChoiceDelta(role="assistant", content="Sure, I can help with that."))
        )


class _StubLLM(llm.LLM):
    def chat(self, *, chat_ctx, tools=None, conn_options=None, **kwargs):
        from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS

        return _Stream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options or DEFAULT_API_CONNECT_OPTIONS)


async def test_a_committed_customer_turn_gets_a_reply_from_the_installed_sdk():
    """The SDK's own turn flow in text mode with a stub LLM: mechanics only, no AI service."""

    session = AgentSession(llm=_StubLLM())
    await session.start(Agent(instructions="You are a test assistant."))
    try:
        result = await session.run(user_input="I want to book a demonstration")
        result.expect.next_event().is_message(role="assistant")
    finally:
        await session.aclose()
