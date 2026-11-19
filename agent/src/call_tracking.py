"""Call history for the voice agent: one record per call, then one Claude summary.

What happens during a call (all per call, nothing is shared between calls):
  1. start()        finds the call record the website already created (the session id is the
     LiveKit room name) and marks it connected, or creates it if the website could not
     (idempotent on session_id: never a second record).
  2. The tracker keeps the spoken messages IN MEMORY ONLY (customer and assistant text,
     never system prompts, tool arguments, retrieved passages or keys), and sends small
     checkpoints (language, customer, lead, appointment) as they happen.
  3. finalize()     runs once when the call ends: it saves the end time, duration and
     status and end reason first. If the customer said nothing meaningful it saves a fixed
     summary and makes NO Claude request; otherwise it makes ONE Claude request for a
     structured summary and saves it. If the summary fails the record is kept with
     summary_status "failed".

The conversation text is never stored. If a caller declines, no summary is made.
A hard process crash cannot be finalized: the record then keeps its start and the last
checkpoint, with status "in_progress".
"""

import asyncio
import logging
import unicodedata
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

import httpx

from backend_config import agent_api_key, backend_api_url
from call_summary import SUMMARY_TIMEOUT_SECONDS, SYSTEM_PROMPT, CallSummary, summarize  # noqa: F401

logger = logging.getLogger("taskforce-ai-agent")

CALLS_ENDPOINT = "/api/calls"
CALL_TIMEOUT = httpx.Timeout(5.0, connect=3.0)
MAX_TRANSCRIPT_CHARS = 30_000  # Kept in memory only; the oldest lines are dropped.
CHECKPOINT_EVERY_MESSAGES = 10

Status = Literal["completed", "disconnected", "failed"]
EndReason = Literal[
    "user_ended", "participant_disconnected", "agent_error", "unknown"
]
NO_SPEECH_SUMMARY = "Caller ended the call without providing any meaningful speech."


def is_meaningful(text: str | None) -> bool:
    """Real words, not an empty or punctuation-only transcription. Letters of any script count
    (Tamil and Sinhala included); fewer than two letters is treated as noise."""

    letters = sum(
        1 for char in (text or "") if unicodedata.category(char).startswith("L")
    )
    return letters >= 2




# ---- the tracker -----------------------------------------------------------------------------------


class CallTracker:
    """Everything about ONE call. A new tracker is created for every call."""

    def __init__(
        self,
        session_id: str,
        base_url: str | None,
        api_key: str | None,
        language: str = "en",
    ) -> None:
        self.session_id = session_id[:128]
        self._base_url = base_url
        self._api_key = api_key
        self.language = language
        self.started_at = datetime.now(UTC)
        self.call_id: str | None = None
        self.user_id: str | None = None
        self.customer_id: str | None = None
        self.lead_id: str | None = None
        self.appointment_id: str | None = None
        self.summary_declined = False
        self.ended_by_customer = False
        # True once a team member took over: the AI's session closing must NOT finish the call.
        self.handoff = False
        self._lines: list[str] = []
        self._chars = 0
        self._user_lines = 0
        self._meaningful_turns = 0
        self._seen_items: set[str] = set()
        self._messages = 0
        self._closing_status: Status | None = None
        self._finalize_task: asyncio.Task | None = None
        self._pending: set[asyncio.Task] = set()
        self._started = False
        self._start_task: asyncio.Task | None = None

    # ---- talking to the backend ---------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return bool(self._base_url and self._api_key)

    async def _request(self, method: str, path: str, body: dict) -> dict | None:
        """One backend call. Problems are logged (no details) and never raised."""

        if not self.enabled:
            return None
        try:
            async with httpx.AsyncClient(timeout=CALL_TIMEOUT) as client:
                response = await client.request(
                    method,
                    f"{self._base_url}{path}",
                    json=body,
                    headers={"X-Agent-API-Key": self._api_key or ""},
                )
        except httpx.HTTPError as error:
            logger.warning("Call history request failed: %s", type(error).__name__)
            return None

        if response.status_code not in (200, 201):
            logger.warning(
                "Call history request refused: HTTP %s", response.status_code
            )
            return None
        try:
            data = response.json()
        except ValueError:
            return None

        return data if isinstance(data, dict) else None

    async def start(self) -> None:
        """Create (or find) the call record. Safe to call again."""

        if self.call_id:
            return
        data = await self._request(
            "POST",
            f"{CALLS_ENDPOINT}/start",
            {
                "session_id": self.session_id,
                "started_at": self.started_at.isoformat(),
                # The agent joined: moves the website's "connecting" record to "in_progress".
                "status": "in_progress",
                "language": self.language,
                **({"user_id": self.user_id} if self.user_id else {}),
            },
        )
        call = (data or {}).get("call")
        if isinstance(call, dict) and isinstance(call.get("id"), str):
            self.call_id = call["id"]
            self._started = True

    def set_user(self, user_id: str | None) -> None:
        """The signed-in website user, from the server-signed token (a UUID or nothing)."""

        try:
            self.user_id = str(uuid.UUID(user_id)) if user_id else None
        except ValueError:
            self.user_id = None

    def begin(self) -> None:
        """Create the record in the background, so the greeting is not delayed."""

        self._start_task = asyncio.get_running_loop().create_task(self.start())

    async def _patch(self, **fields: Any) -> dict | None:
        if not self.call_id:
            await self.start()  # The backend may have been down when the call began.
        if not self.call_id:
            return None
        return await self._request("PATCH", f"{CALLS_ENDPOINT}/{self.call_id}", fields)

    def _checkpoint(self, **fields: Any) -> None:
        """Save a small update without making the conversation wait for it."""

        if not self.enabled or self._finalize_task is not None:
            return
        try:
            task = asyncio.get_running_loop().create_task(self._patch(**fields))
        except RuntimeError:  # No running loop (a plain unit test).
            return
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    def _links(self) -> dict[str, str]:
        known = {
            "user_id": self.user_id,
            "customer_id": self.customer_id,
            "lead_id": self.lead_id,
            "appointment_id": self.appointment_id,
        }
        return {name: value for name, value in known.items() if value}

    # ---- what happens during the call --------------------------------------------------------

    def add_message(
        self, role: str, text: str | None, *, interrupted: bool = False
    ) -> None:
        """Keep a spoken message in memory (never stored). Blank text is ignored.

        An assistant message the caller cut off holds only the words that were actually
        played, and is marked so the summary knows the rest was never heard."""

        text = " ".join((text or "").split())
        if role not in ("user", "assistant") or not text:
            return
        speaker = "Customer" if role == "user" else "Assistant"
        if role == "assistant" and interrupted:
            speaker += " (interrupted)"
        line = f"{speaker}: {text[:2000]}"
        self._lines.append(line)
        self._chars += len(line)
        self._user_lines += role == "user"
        self._meaningful_turns += role == "user" and is_meaningful(text)
        self._messages += 1
        while self._chars > MAX_TRANSCRIPT_CHARS and len(self._lines) > 1:
            self._chars -= len(self._lines.pop(0))
        if self._messages % CHECKPOINT_EVERY_MESSAGES == 0:
            self._checkpoint(language=self.language, **self._links())

    def set_language(self, code: str) -> None:
        if code != self.language:
            self.language = code
            self._checkpoint(language=code)

    def customer_saved(self, customer_id: str, lead_id: str) -> None:
        self.customer_id, self.lead_id = customer_id, lead_id
        self._checkpoint(language=self.language, **self._links())

    def booked(self, appointment_id: str) -> None:
        """Called only from the booking tool's own confirmed result."""

        self.appointment_id = appointment_id
        self._checkpoint(**self._links())

    def decline_summary(self) -> None:
        """The caller does not want the call summarized: forget the text, make no summary."""

        self.summary_declined = True
        self._lines.clear()
        self._chars = 0

    @property
    def transcript(self) -> str:
        return "\n".join(self._lines)

    # ---- the end of the call ------------------------------------------------------------------

    def finalize_for_handoff(self) -> "asyncio.Task":
        """The assistant is about to leave because a team member took over. Save what the AI has
        (links, language, the permitted summary) but leave the call open: it ends when the human
        conversation does. Later close and shutdown callbacks reuse this same task."""

        self.handoff = True
        return self.finalize("completed")

    def user_ended_call(self) -> None:
        """The customer pressed End call on the website (a data message sent just before they
        left). Without it a hang-up is recorded only as the participant leaving."""

        self.ended_by_customer = True

    def finalize(
        self, status: Status, end_reason: EndReason | None = None
    ) -> "asyncio.Task":
        """Finish the call once. Every later call returns the same task (no second summary)."""

        if self._finalize_task is None:
            self._closing_status = status
            if self.ended_by_customer and status != "failed":
                status, end_reason = "completed", "user_ended"
            self._finalize_task = asyncio.get_running_loop().create_task(
                self._finalize(status, end_reason)
            )
        return self._finalize_task

    async def _finalize(self, status: Status, end_reason: EndReason | None) -> None:
        try:
            if self._pending:
                await asyncio.wait(self._pending, timeout=3)

            ended = datetime.now(UTC).isoformat()
            # Metadata first: it is saved even if the summary then fails or is cut short. After a
            # handoff no status or end time is sent: the human conversation finishes the call.
            finishing = {} if self.handoff else {"status": status, "ended_at": ended, "end_reason": end_reason or "unknown"}
            await self._patch(
                **finishing,
                user_turn_count=self._meaningful_turns,
                language=self.language,
                **self._links(),
            )

            if self._meaningful_turns == 0 and self.handoff:
                await self._patch(summary_status="skipped")
                return

            if self._meaningful_turns == 0:
                # Nobody said anything meaningful: a fixed summary, no Claude request.
                await self._patch(
                    outcome="no_conversation",
                    summary=NO_SPEECH_SUMMARY,
                    summary_status="skipped",
                    follow_up_required=False,
                )
                return

            if self.summary_declined:
                # The caller opted out of a summary: nothing is written about the conversation.
                await self._patch(outcome="unknown", summary_status="skipped")
                return

            try:
                summary = await asyncio.wait_for(
                    summarize(
                        self.transcript,
                        booked=bool(self.appointment_id),
                        customer_saved=bool(self.customer_id),
                        language=self.language,
                    ),
                    SUMMARY_TIMEOUT_SECONDS,
                )
            except Exception as error:
                logger.warning("Call summary failed: %s", type(error).__name__)
                await self._patch(summary_status="failed")
                return

            outcome = (
                "demo_booked"
                if self.appointment_id
                else (
                    "demo_requested"
                    if summary.outcome == "demo_booked"
                    else summary.outcome
                )
            )
            await self._patch(
                call_purpose=summary.call_purpose,
                summary=summary.summary,
                key_points=summary.key_points,
                interested_service=None
                if summary.interested_service == "none"
                else summary.interested_service,
                sentiment=summary.sentiment,
                outcome=outcome,
                follow_up_required=summary.follow_up_required,
                next_action=summary.next_action or None,
                summary_status="completed",
            )
        except Exception:
            logger.error("Call finalization failed", exc_info=True)
        finally:
            self._lines.clear()  # The conversation text is dropped as soon as the call ends.

    # ---- LiveKit callbacks ---------------------------------------------------------------------

    def on_item(self, event: Any) -> None:
        """conversation_item_added: only real customer and assistant messages are kept."""

        item = getattr(event, "item", None)
        if getattr(item, "type", None) != "message":
            return
        # Final items only (interim transcripts never arrive here); an item is kept once even
        # if the event is delivered twice.
        item_id = getattr(item, "id", None)
        if isinstance(item_id, str):
            if item_id in self._seen_items:
                return
            self._seen_items.add(item_id)
        self.add_message(
            getattr(item, "role", ""),
            getattr(item, "text_content", None),
            interrupted=getattr(item, "interrupted", False) is True,
        )

    def on_close(self, event: Any) -> None:
        """The session closed. An error or the caller leaving are not a normal ending."""

        reason = str(
            getattr(
                getattr(event, "reason", None), "value", getattr(event, "reason", "")
            )
        )
        # Only what the evidence shows: an agent error, the participant leaving (we cannot
        # tell a closed tab from a network loss), or a normal session end.
        if reason == "error":
            self.finalize("failed", "agent_error")
        elif reason == "participant_disconnected":
            self.finalize("disconnected", "participant_disconnected")
        else:
            self.finalize("completed", "unknown")

    async def on_shutdown(self, *_reason: Any) -> None:
        """The job is ending (also runs after a close). Wait for the same single finalize."""

        task = self.finalize("disconnected", "participant_disconnected")
        try:
            await asyncio.wait_for(asyncio.shield(task), 9)
        except (TimeoutError, asyncio.CancelledError):
            logger.warning("Call finalization was still running at shutdown")


def create_tracker(
    job_id: str | None, room_name: str, language: str = "en"
) -> CallTracker:
    """A tracker for one call, using the backend address and key the agent already uses."""

    base = backend_api_url()
    key = agent_api_key()
    # The room name is the call's stable id. The website uses it to create the record before the
    # agent joins, and a re-dispatched job for the same room finds the same record.
    session_id = room_name

    return CallTracker(session_id, base, key, language)
