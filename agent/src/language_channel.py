"""The website's language selector, during a call, over the same LiveKit RPC the contact card uses.

  browser -> agent   language.set      {"language": "en" | "ta" | "si"}   the customer picked one
                     The reply says whether the change really happened ({"ok": true/false,
                     "language": <what the assistant is actually using>}), so the page shows a new
                     language only after the assistant has confirmed it.
  agent -> browser   language.changed  {"language": ...}                  the language really in use
                     (also sent when the customer asked for a switch by voice, so the selector always
                     matches what recognition and the voice are using).

Only this call's own web participant may use it (LiveKit sets the caller identity). The switch itself
is Assistant._apply_language, the same atomic step the switch_to_* tools use.
"""

import asyncio
import json
import logging
from typing import Any

logger = logging.getLogger("taskforce-ai-agent")

SET_METHOD = "language.set"
CHANGED_METHOD = "language.changed"
RPC_TIMEOUT_SECONDS = 5.0


class LanguageChannel:
    def __init__(self, assistant: Any) -> None:
        self._assistant = assistant
        self._room: Any = None
        self._identity: str | None = None
        self._tasks: set[asyncio.Task] = set()

    def attach(self, *, room: Any, participant: Any) -> None:
        """Once, for a website call, after the customer's participant has joined."""

        if participant is None or self._room is not None:
            return
        self._room, self._identity = room, participant.identity
        room.local_participant.register_rpc_method(SET_METHOD, self._on_set)

    # ---- agent -> browser -----------------------------------------------------------------------

    async def notify(self, language_code: str) -> None:
        """Tell the page which language is really in use. Never blocks the conversation."""

        if self._room is None or self._identity is None:
            return
        try:
            task = asyncio.get_running_loop().create_task(self._send(language_code))
        except RuntimeError:
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _send(self, language_code: str) -> None:
        try:
            await self._room.local_participant.perform_rpc(
                destination_identity=self._identity,
                method=CHANGED_METHOD,
                payload=json.dumps({"language": language_code}),
                response_timeout=RPC_TIMEOUT_SECONDS,
            )
        except Exception as error:
            logger.warning("Could not tell the screen the language changed: %s", type(error).__name__)

    # ---- browser -> agent -----------------------------------------------------------------------

    async def _on_set(self, data: Any) -> str:
        try:
            return json.dumps(await self._handle_set(data))
        except Exception:
            logger.error("Language change from the screen failed unexpectedly", exc_info=True)
            return json.dumps({"ok": False, "language": self._assistant.current_language})

    async def _handle_set(self, data: Any) -> dict:
        if data.caller_identity != self._identity:
            return {"ok": False, "error": "not_allowed", "language": self._assistant.current_language}
        try:
            language = str(json.loads(data.payload)["language"])
        except (ValueError, KeyError, TypeError):
            return {"ok": False, "error": "bad_request", "language": self._assistant.current_language}

        changed = await self._assistant.change_language_from_screen(language)
        # The answer reports what the assistant is really using, never what was asked for.
        return {"ok": changed, "language": self._assistant.current_language}
