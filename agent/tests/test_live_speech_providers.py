"""Do the Step 2 speech providers still work? Azure speaks, Groq listens.

A real round trip with no microphone: Azure text-to-speech says a sentence in each
language with the agent's own voices, then Groq Whisper (with the agent's exact
settings) transcribes the audio. OFF by default; it uses the Azure and Groq keys.

    RUN_LIVE_TESTS=1 uv run pytest tests/test_live_speech_providers.py

KNOWN LIMITATION, recorded here as an expected failure so it cannot be forgotten:
with automatic language detection, Groq Whisper turns Sinhala speech into Tamil
script. With an explicit Sinhala language hint it works. The agent's settings are
deliberately NOT changed by this test.
"""

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from live_helpers import SINHALA, TAMIL, script_share
from livekit import rtc
from livekit.agents.utils import http_context
from livekit.plugins import azure, groq

import agent

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.getenv("RUN_LIVE_TESTS") != "1",
        reason="live tests are off; set RUN_LIVE_TESTS=1 (needs Azure Speech and Groq keys)",
    ),
]

# The settings agent.py uses for speech recognition (checked against its source below).
AGENT_STT = {
    "model": "whisper-large-v3-turbo",
    "detect_language": True,
    "prompt": (
        "TaskForce AI, LiveKit, voice agents, artificial intelligence, "
        "demonstrations, developers, appointments."
    ),
}

SENTENCES = {
    "en": "I would like a demonstration of your voice agent.",
    "ta": "வணக்கம், உங்கள் சேவைகள் பற்றி தெரிந்து கொள்ள விரும்புகிறேன்.",
    "si": "ආයුබෝවන්, මට ඔබගේ සේවාවන් ගැන දැනගන්න ඕන.",
}


@pytest.fixture(autouse=True)
async def http_session() -> AsyncIterator[None]:
    async with http_context.open():
        yield


async def say(code: str) -> rtc.AudioFrame:
    voice = agent.LANGUAGES[code]
    tts = azure.TTS(voice=voice["voice"], language=voice["tts_language"])
    frames = []

    try:
        async with tts.synthesize(SENTENCES[code]) as stream:
            async for audio in stream:
                frames.append(audio.frame)
    finally:
        await tts.aclose()

    assert frames, f"Azure produced no audio for {code}"
    return rtc.combine_audio_frames(frames)


async def hear(audio: rtc.AudioFrame, **overrides) -> str:
    stt = groq.STT(**{**AGENT_STT, **overrides})
    try:
        event = await stt.recognize(audio)
    finally:
        await stt.aclose()
    return event.alternatives[0].text.strip()


def test_the_settings_used_here_are_the_ones_in_the_agent():
    source = Path(agent.__file__).read_text(encoding="utf-8")

    assert 'model="whisper-large-v3-turbo"' in source
    assert "detect_language=True" in source
    assert '"TaskForce AI, LiveKit, voice agents, "' in source


@pytest.mark.parametrize("code", ["en", "ta", "si"])
async def test_azure_voice_speaks_each_language(code):
    audio = await say(code)

    assert audio.samples_per_channel / audio.sample_rate > 1.0  # more than a second of speech


async def test_english_speech_is_understood():
    heard = (await hear(await say("en"))).lower()

    assert "demonstration" in heard and "voice agent" in heard


async def test_tamil_speech_is_transcribed_in_tamil():
    heard = await hear(await say("ta"))

    assert script_share(heard, TAMIL) > 0.8


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Known limitation: with detect_language=True, Groq Whisper writes Sinhala "
        "speech in Tamil script. Needs a Sinhala language hint (not applied: Step 2 "
        "speech settings were not to be changed)."
    ),
)
async def test_sinhala_speech_is_transcribed_in_sinhala_with_the_agents_settings():
    heard = await hear(await say("si"))

    assert script_share(heard, SINHALA) > 0.8


async def test_sinhala_speech_is_transcribed_when_the_language_is_given():
    """Documents the fix path: the same audio with an explicit Sinhala hint."""

    heard = await hear(await say("si"), detect_language=False, language="si")

    assert script_share(heard, SINHALA) > 0.8
