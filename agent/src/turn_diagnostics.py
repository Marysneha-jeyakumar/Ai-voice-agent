"""TEMPORARY turn-taking diagnostics. Delete this file (and its two lines in agent.py) once the
interruption timings have been measured, or set TURN_DIAGNOSTICS=0 to switch it off.

It logs only WHEN things happen, as milliseconds since the call's first event: speech and agent
state changes, final-transcript arrival (the length only), committed turns (role, whether the agent's
line was cut off, length only), false interruptions, and tool start and end (the tool name only).
It never logs what was said, contact details, tool arguments or credentials.

How to read a baseline: after "user_state listening->speaking" look for the matching
"user_transcript final" (that gap is the speech-recognition delay) and compare it with
false_interruption_timeout. A "false_interruption resumed=True" right before a "turn_committed"
means the agent resumed its old sentence because the transcript arrived too late.
"""

import logging
import os
import time
from typing import Any

logger = logging.getLogger("taskforce-ai-agent")

ENABLED_VARIABLE = "TURN_DIAGNOSTICS"


def enabled() -> bool:
    return os.getenv(ENABLED_VARIABLE, "1").strip().lower() not in ("0", "false", "off", "no")


class TurnDiagnostics:
    def __init__(self) -> None:
        self._t0: float | None = None

    def _log(self, at: float | None, line: str) -> None:
        at = at if at is not None else time.time()
        if self._t0 is None:
            self._t0 = at
        logger.info("turn-diag +%dms %s", int((at - self._t0) * 1000), line)

    # ---- session events (only metadata is read from them) -----------------------------------

    def user_state(self, event: Any) -> None:
        self._log(event.created_at, f"user_state {event.old_state}->{event.new_state}")

    def agent_state(self, event: Any) -> None:
        self._log(event.created_at, f"agent_state {event.old_state}->{event.new_state}")

    def transcript(self, event: Any) -> None:
        if event.is_final:  # interim text is never logged
            self._log(event.created_at, f"user_transcript final chars={len(event.transcript or '')}")

    def transcript_timeout(self, event: Any) -> None:
        self._log(event.created_at, "user_transcription_timeout")

    def false_interruption(self, event: Any) -> None:
        self._log(event.created_at, f"false_interruption resumed={event.resumed}")

    def item(self, event: Any) -> None:
        item = getattr(event, "item", None)
        if getattr(item, "type", None) != "message":
            return
        text = getattr(item, "text_content", None) or ""
        role = getattr(item, "role", "")
        cut = " interrupted=True" if getattr(item, "interrupted", False) else ""
        label = "turn_committed" if role == "user" else "agent_message"
        self._log(event.created_at, f"{label} role={role} chars={len(text)}{cut}")

    def tool(self, event: Any) -> None:
        update = getattr(event, "update", None)
        kind = getattr(update, "type", "")
        if kind == "tool_call_started":
            self._log(event.created_at, f"tool_started name={update.function_call.name}")
        elif kind == "tool_call_ended":
            self._log(event.created_at, f"tool_ended status={update.status}")


def attach(session: Any, interruption: dict[str, Any] | None = None) -> TurnDiagnostics | None:
    """Register the listeners on a session. Returns None (and does nothing) when switched off."""

    if not enabled():
        return None

    diagnostics = TurnDiagnostics()
    session.on("user_state_changed", diagnostics.user_state)
    session.on("agent_state_changed", diagnostics.agent_state)
    session.on("user_input_transcribed", diagnostics.transcript)
    session.on("user_transcription_timeout", diagnostics.transcript_timeout)
    session.on("agent_false_interruption", diagnostics.false_interruption)
    session.on("conversation_item_added", diagnostics.item)
    session.on("tool_execution_updated", diagnostics.tool)

    if interruption:
        logger.info("turn-diag settings %s", interruption)

    return diagnostics
