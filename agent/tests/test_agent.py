# Agent behavior is covered by the simulations in scenarios.yaml, which run full
# conversations against the agent on LiveKit Cloud (see README.md). The eval
# below is kept as an example of the in-process testing framework
# (https://docs.livekit.io/agents/start/testing/) for turn-level checks that
# don't need a live session. Uncomment it and run `uv run pytest` to use it.
#
# import textwrap
#
# import pytest
# from livekit.agents import AgentSession, inference, llm
#
# from agent import Assistant
#
#
# def _judge_llm() -> llm.LLM:
#     return inference.LLM(model="openai/gpt-4.1-mini")
#
#
# @pytest.mark.asyncio
# async def test_offers_assistance() -> None:
#     """Evaluation of the agent's friendly nature."""
#     async with (
#         _judge_llm() as judge_llm,
#         AgentSession() as session,
#     ):
#         await session.start(Assistant())
#
#         # Run an agent turn following the user's greeting
#         result = await session.run(user_input="Hello")
#
#         # Evaluate the agent's response for friendliness
#         await (
#             result.expect.next_event()
#             .is_message(role="assistant")
#             .judge(
#                 judge_llm,
#                 intent=textwrap.dedent(
#                     """\
#                     Greets the user in a friendly manner.
#
#                     Optional context that may or may not be included:
#                     - Offer of assistance with any request the user may have
#                     - Other small talk or chit chat is acceptable, so long as it is friendly and not too intrusive
#                     """
#                 ),
#             )
#         )
#
#         # Ensures there are no function calls or other unexpected events
#         result.expect.no_more_events()


# ---- the predefined greeting -----------------------------------------------------------------------------
# Mechanics only, with a fake session: the greeting is spoken directly (no LLM request), once, in the
# language chosen on the website, and stays interruptible. Real audio is checked by hand (see README).

import inspect

import pytest

import agent as agent_module


class SpokenSession:
    def __init__(self):
        self.said: list[tuple[str, dict]] = []
        self.generated = 0

    async def say(self, text, **options):
        self.said.append((text, options))

    async def generate_reply(self, **options):
        self.generated += 1


EXPECTED = {
    "en": "Hello! Welcome to TaskForce AI. How can I help you today?",
    "ta": "வணக்கம்! TaskForce AI நிறுவனத்திற்கு உங்களை வரவேற்கிறோம். இன்று நான் உங்களுக்கு எப்படி உதவலாம்?",
    "si": "ආයුබෝවන්! TaskForce AI වෙත ඔබව සාදරයෙන් පිළිගනිමු. අද මම ඔබට කෙසේ උදව් කළ හැකිද?",
}


@pytest.mark.parametrize("language", ["en", "ta", "si"])
async def test_the_greeting_is_spoken_directly_in_the_chosen_language(language):
    session = SpokenSession()

    await agent_module.play_greeting(session, language)

    assert session.said == [(EXPECTED[language], {})]  # once, interruptible (no override), added to the context
    assert session.generated == 0  # Claude is not asked to write it


async def test_an_unknown_language_falls_back_to_english():
    session = SpokenSession()

    await agent_module.play_greeting(session, "fr")

    assert session.said[0][0] == EXPECTED["en"]


def test_the_session_start_greets_once_and_only_after_the_voice_is_set():
    source = inspect.getsource(agent_module.my_agent)

    assert source.count("play_greeting(") == 1
    assert "generate_reply" not in source  # no LLM-written greeting
    assert source.index("_switch_language(chosen)") < source.index("play_greeting(")
    assert source.index("contact.attach(") < source.index("play_greeting(")


def test_every_supported_language_has_a_greeting():
    assert set(agent_module.GREETINGS) == set(agent_module.LANGUAGES) == set(EXPECTED)
    assert agent_module.GREETINGS == EXPECTED


# ---- interruptions: configuration and the installed SDK's behaviour -------------------------------------------
# These run the SDK's own functions (livekit-agents 1.8.x) with stand-ins for audio, so they prove the
# MECHANICS only. Whether real speech interrupts naturally is checked by hand (see the manual test).

from types import SimpleNamespace  # noqa: E402

from livekit.agents import AgentSession, TurnHandlingOptions, inference, llm  # noqa: E402
from livekit.agents.llm._provider_format import anthropic as anthropic_format  # noqa: E402
from livekit.agents.voice.agent_activity import AgentActivity  # noqa: E402
from livekit.agents.voice.events import RunContext  # noqa: E402
from livekit.agents.voice.speech_handle import SpeechHandle  # noqa: E402


def test_the_interruption_settings_are_the_approved_starting_values():
    assert agent_module.INTERRUPTION_OPTIONS == {
        "min_duration": 0.4,
        "resume_false_interruption": True,
        "false_interruption_timeout": 3.0,
        "discard_audio_if_uninterruptible": False,
    }
    source = inspect.getsource(agent_module.my_agent)
    assert "interruption=INTERRUPTION_OPTIONS" in source
    assert '"min_delay": 0.7' in source  # endpointing unchanged
    assert "activation_threshold=0.6" in source and "min_speech_duration=0.15" in source  # VAD unchanged
    assert "min_words" not in source and "allow_interruptions" not in source


async def test_the_installed_sdk_accepts_the_settings_and_keeps_interruptions_on():
    session = AgentSession(
        vad=inference.VAD(model="silero", activation_threshold=0.6, min_speech_duration=0.15),
        turn_handling=TurnHandlingOptions(
            turn_detection="vad",
            endpointing={"min_delay": 0.7},
            interruption=agent_module.INTERRUPTION_OPTIONS,
            preemptive_generation={"enabled": True},
        ),
    )

    interruption = session.options.interruption
    assert interruption["min_duration"] == 0.4 and interruption["min_words"] == 0
    assert interruption["false_interruption_timeout"] == 3.0
    assert interruption["resume_false_interruption"] is True
    assert interruption["discard_audio_if_uninterruptible"] is False
    assert interruption.get("enabled", True) is True
    assert session.options.endpointing["min_delay"] == 0.7
    # the false-interruption window outlasts the endpointing delay by a wide margin
    assert interruption["false_interruption_timeout"] > session.options.endpointing["min_delay"] + 1.5


def test_a_short_word_reaches_the_interruption_threshold_but_a_click_does_not():
    options = agent_module.INTERRUPTION_OPTIONS
    short_word, click = 0.45, 0.2  # seconds of detected speech: "Yes" versus a key click
    assert short_word >= options["min_duration"] > click


async def run_user_turn(*, discard: bool, speech_allows_interruptions: bool):
    """The SDK's own end-of-user-turn handler, with the activity replaced by a stand-in."""

    hook_calls: list[str] = []
    chat = llm.ChatContext()
    handle = SpeechHandle.create(allow_interruptions=speech_allows_interruptions)

    async def on_user_turn_completed(ctx, new_message):
        hook_calls.append(new_message.text_content)

    if True:
        fake = SimpleNamespace(
            _preemptive_generation_count=0,
            _interrupt_background_speeches=lambda force=False: [],
            llm=None,
            _current_speech=handle,
            _session=SimpleNamespace(
                options=SimpleNamespace(interruption={"discard_audio_if_uninterruptible": discard}),
                _conversation_item_added=lambda item: None,
            ),
            _agent=SimpleNamespace(_chat_ctx=chat, on_user_turn_completed=on_user_turn_completed),
            _init_metrics_from_end_of_turn=lambda info: {},
        )
        info = SimpleNamespace(new_transcript="Ten o'clock please", transcript_confidence=0.9, skip_reply=False)
        await AgentActivity._user_turn_completed_impl(fake, None, info)

    return chat, hook_calls


async def test_speech_during_a_protected_write_is_kept_but_not_answered_until_the_write_ends():
    chat, hook_calls = await run_user_turn(discard=False, speech_allows_interruptions=False)

    kept = [item.text_content for item in chat.items if item.type == "message"]
    assert kept == ["Ten o'clock please"]  # not thrown away
    assert hook_calls == []  # no reply is generated while the write is protected


async def test_the_sdk_default_would_have_thrown_that_speech_away():
    chat, _ = await run_user_turn(discard=True, speech_allows_interruptions=False)

    assert [item for item in chat.items if item.type == "message"] == []  # why the setting was changed


def test_the_retained_words_reach_claude_after_the_tool_result_in_a_valid_order():
    """Chat history as it stands when the booking reply is generated: the customer spoke mid-write."""

    chat = llm.ChatContext()
    chat.add_message(role="user", content="Please book ten o'clock")
    call = llm.FunctionCall(call_id="call_1", name="book_demo_appointment", arguments="{}")
    chat.insert(call)
    chat.add_message(role="user", content="Ten o'clock please")  # kept while the booking ran
    chat.insert(llm.FunctionCallOutput(call_id="call_1", name="book_demo_appointment", output="BOOKED", is_error=False))

    messages, _ = anthropic_format.to_chat_ctx(chat)
    flat = [(m["role"], [block["type"] for block in m["content"]]) for m in messages]

    assert flat == [("user", ["text"]), ("assistant", ["tool_use"]), ("user", ["tool_result", "text"])]
    assert messages[2]["content"][1]["text"] == "Ten o'clock please"  # Claude sees it with the result


async def test_disallowing_interruptions_protects_the_real_speech_handle():
    handle = SpeechHandle.create(allow_interruptions=True)
    call = llm.FunctionCall(call_id="c", name="book_demo_appointment", arguments="{}")
    context = RunContext(session=SimpleNamespace(_global_run_state=None), speech_handle=handle, function_call=call)  # type: ignore[arg-type]

    agent_module.Assistant._protect_write(context)

    assert handle.allow_interruptions is False


async def test_a_handle_that_was_already_interrupted_is_not_an_error():
    handle = SpeechHandle.create(allow_interruptions=True)
    call = llm.FunctionCall(call_id="c", name="book_demo_appointment", arguments="{}")
    context = RunContext(session=SimpleNamespace(_global_run_state=None), speech_handle=handle, function_call=call)  # type: ignore[arg-type]
    handle.interrupt()

    agent_module.Assistant._protect_write(context)  # logs and returns


# ---- the temporary diagnostics ---------------------------------------------------------------------------------

import logging  # noqa: E402

import turn_diagnostics  # noqa: E402


class FakeEvents:
    def __init__(self):
        self.handlers: dict[str, list] = {}

    def on(self, name, handler):
        self.handlers.setdefault(name, []).append(handler)

    def emit(self, name, event):
        for handler in self.handlers.get(name, []):
            handler(event)


def event(**fields):
    return SimpleNamespace(created_at=fields.pop("created_at", 100.0), **fields)


def test_the_diagnostics_log_timings_but_never_what_was_said(caplog, monkeypatch):
    monkeypatch.delenv("TURN_DIAGNOSTICS", raising=False)
    session = FakeEvents()
    turn_diagnostics.attach(session, {"min_duration": 0.4})
    secret = "my email is secret@example.com"

    with caplog.at_level(logging.INFO, logger="taskforce-ai-agent"):
        session.emit("user_state_changed", event(old_state="listening", new_state="speaking", created_at=100.0))
        session.emit("user_input_transcribed", event(transcript=secret, is_final=False, created_at=100.2))
        session.emit("user_input_transcribed", event(transcript=secret, is_final=True, created_at=101.4))
        session.emit("agent_false_interruption", event(resumed=True, created_at=101.5))
        session.emit(
            "conversation_item_added",
            event(item=SimpleNamespace(type="message", role="user", text_content=secret, interrupted=False), created_at=101.9),
        )
        session.emit(
            "conversation_item_added",
            event(item=SimpleNamespace(type="message", role="assistant", text_content="We have times at nine", interrupted=True), created_at=102.0),
        )
        started = SimpleNamespace(type="tool_call_started", function_call=SimpleNamespace(name="book_demo_appointment", arguments=secret))
        session.emit("tool_execution_updated", event(update=started, created_at=102.1))
        session.emit("tool_execution_updated", event(update=SimpleNamespace(type="tool_call_ended", status="done"), created_at=103.0))
        session.emit("agent_state_changed", event(old_state="speaking", new_state="listening", created_at=103.1))

    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "secret@example.com" not in logged and "We have times" not in logged and "my email" not in logged
    assert "user_state listening->speaking" in logged and "+0ms" in logged
    assert logged.count("user_transcript final chars=") == 1  # interim text is not logged at all
    assert "chars=" + str(len(secret)) in logged
    assert "false_interruption resumed=True" in logged
    assert "turn_committed role=user chars=" in logged and "interrupted=True" in logged
    assert "tool_started name=book_demo_appointment" in logged and "tool_ended status=done" in logged
    assert "agent_state speaking->listening" in logged


@pytest.mark.parametrize("value", ["0", "false", "off"])
def test_the_diagnostics_can_be_switched_off(monkeypatch, value):
    monkeypatch.setenv("TURN_DIAGNOSTICS", value)
    session = FakeEvents()

    assert turn_diagnostics.attach(session) is None and session.handlers == {}
