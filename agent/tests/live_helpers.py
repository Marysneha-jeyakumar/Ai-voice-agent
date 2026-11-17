"""Helpers shared by the live tests (real Claude, real backend)."""

import json
import re

from livekit.agents.voice.run_result import RunResult
from livekit.plugins import anthropic

TAMIL = re.compile(r"[஀-௿]")
SINHALA = re.compile(r"[඀-෿]")

# Product names such as "AI Voice Agents" correctly stay in English, so a good Tamil or
# Sinhala answer is not 100% native script. An English answer scores close to zero.
MIN_SCRIPT_SHARE = 0.25


class JudgeLLM(anthropic.LLM):
    """Claude as the judge.

    LiveKit's judge always sends temperature=0, which the installed Anthropic SDK
    rejects for this model. Drop it for the judge only; the agent is unaffected.
    """

    def chat(self, *, extra_kwargs: dict | None = None, **kwargs):  # type: ignore[override]
        extra = {k: v for k, v in (extra_kwargs or {}).items() if k != "temperature"}
        return super().chat(extra_kwargs=extra, **kwargs)


def tool_calls(result: RunResult, name: str) -> list[dict]:
    """The arguments of every call to the named tool in this turn."""

    return [
        json.loads(event.item.arguments)
        for event in result.events
        if getattr(event.item, "type", None) == "function_call" and event.item.name == name
    ]


def reply_text(result: RunResult) -> str:
    return result.expect[-1].is_message(role="assistant").event().item.text_content


def script_share(text: str, script: re.Pattern[str]) -> float:
    letters = [char for char in text if char.isalpha()]
    return sum(bool(script.match(char)) for char in letters) / max(len(letters), 1)
