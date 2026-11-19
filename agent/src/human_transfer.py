"""Handing the customer to a team member (phase 2), without blocking the conversation.

  request()   one backend request (idempotent per attempt), then a bounded BACKGROUND monitor follows it.
              The tool returns at once, so the customer keeps talking to the assistant while they wait.
  monitor     polls the transfer every couple of seconds until it reaches a closed state, tells the
              customer's screen what is happening (transfer.status over LiveKit RPC), and when the
              employee is really in the room hands the call over. Never runs twice at once.
  handoff     only after the backend says "connected" AND this agent sees the employee (the right
              identity) with a published microphone and the customer still present in the room:
              save the permitted context, announce in the customer's language, stop listening, close the
              AI session. The room is never deleted, and nothing re-dispatches an assistant.
  cancel      the customer said "never mind" or pressed cancel: the request is closed and the employee
              (if one had accepted) is released and removed from the room.

Nothing here records audio or keeps a transcript. If anything fails before the assistant leaves, the
assistant simply stays and the conversation goes on.
"""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

logger = logging.getLogger("taskforce-ai-agent")

STATUS_METHOD = "transfer.status"  # agent -> browser
CANCEL_METHOD = "transfer.cancel"  # browser -> agent
EMPLOYEE_PREFIX = "employee-"
POLL_SECONDS = 2.0
MAX_MONITOR_SECONDS = 150.0  # waiting (60 s) + connecting (60 s) + margin
READY_CHECKS = 5  # how many times the room is checked for the employee's audio before giving up
HTTP_TIMEOUT = httpx.Timeout(5.0, connect=3.0)

CLOSED = ("completed", "cancelled", "timed_out", "failed", "unavailable")

HANDOFF_ANNOUNCEMENTS = {
    "en": "A team member has joined. I'm connecting you now. Thank you for your patience.",
    "ta": "எங்கள் குழு உறுப்பினர் இணைந்துள்ளார். இப்போது உங்களை இணைக்கிறேன். பொறுமைக்கு நன்றி.",
    "si": "අපගේ කණ්ඩායම් සාමාජිකයෙක් එක් වී සිටී. දැන් ඔබව සම්බන්ධ කරමි. ඔබගේ ඉවසීමට ස්තූතියි.",
}


LANGUAGE_NAMES = {"en": "English", "ta": "Tamil", "si": "Sinhala"}


def employee_identity(transfer_id: str) -> str:
    """The identity a team member joins with for ONE transfer (it is the transfer's id, never the person's)."""
    return f"{EMPLOYEE_PREFIX}{transfer_id}"


def has_audio(participant: Any) -> bool:
    """The participant has a published audio (microphone) track."""

    try:
        return any(
            getattr(pub, "kind", None) == 1 or str(getattr(pub, "kind", "")).endswith("AUDIO")
            for pub in participant.track_publications.values()
        )
    except Exception:
        return False


class HumanTransfer:
    def __init__(
        self,
        *,
        session_getter: Callable[[], Any],
        tracker_getter: Callable[[], Any],
        language_getter: Callable[[], str],
        backend: Callable[[], tuple[str | None, str | None]],
        writes_in_flight: Callable[[], int],
        on_handed_off: Callable[[], Awaitable[None]],
    ) -> None:
        self._session = session_getter
        self._tracker = tracker_getter
        self._language = language_getter
        self._backend = backend
        self._writes = writes_in_flight
        self._on_handed_off = on_handed_off
        self._room: Any = None
        self._api: Any = None
        self._customer: str | None = None
        self._transfer_id: str | None = None
        self._expected: str | None = None  # the employee identity that may join
        self._attempt_key: uuid.UUID | None = None
        self._task: asyncio.Task | None = None
        self._busy = False
        self.handed_off = False
        # Follow-up offer after a transfer that could not be made: at most once per attempt, never after the
        # customer declined it, cancelled, or was connected.
        self._callback_offered = False
        self.callback_declined = False
        self._reason = ""
        self._side_tasks: set[asyncio.Task] = set()

    # ---- setup (once per website call) -------------------------------------------------------------

    def attach(self, *, room: Any, participant: Any, api: Any = None) -> None:
        if participant is None or self._room is not None:
            return
        self._room, self._customer, self._api = room, participant.identity, api
        room.local_participant.register_rpc_method(CANCEL_METHOD, self._on_cancel_rpc)
        room.on("participant_connected", self._on_participant_connected)

    @property
    def active(self) -> bool:
        return self._task is not None and not self._task.done()

    # ---- talking to the backend --------------------------------------------------------------------------

    async def _call(self, method: str, path: str, *, body: dict | None = None, params: dict | None = None) -> tuple[int, dict]:
        base, key = self._backend()
        if not base or not key:
            return 0, {}
        try:
            async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
                response = await client.request(method, f"{base}{path}", json=body, params=params, headers={"X-Agent-API-Key": key})
            data = response.json()
        except (httpx.HTTPError, ValueError):
            return 0, {}
        return response.status_code, data if isinstance(data, dict) else {}

    # ---- to the customer's screen ----------------------------------------------------------------------------

    async def notify(self, state: str) -> None:
        """transfer.status: checking | waiting | connecting | connected | unavailable | cancelled |
        ended. Never blocks the conversation and never raises."""

        if self._room is None or self._customer is None:
            return
        try:
            await self._room.local_participant.perform_rpc(
                destination_identity=self._customer, method=STATUS_METHOD,
                payload=json.dumps({"state": state}), response_timeout=5.0,
            )
        except Exception as error:
            logger.warning("Could not tell the screen the transfer state: %s", type(error).__name__)

    def _spawn(self, coro: Awaitable[Any]) -> None:
        task = asyncio.get_running_loop().create_task(coro)  # type: ignore[arg-type]
        self._side_tasks.add(task)
        task.add_done_callback(self._side_tasks.discard)

    # ---- the follow-up offer when nobody could be connected ----------------------------------------------------------------

    def _offer_follow_up(self) -> str:
        """What the assistant should add when a team member could not be reached. Empty when the customer
        already declined, an offer was already made for this attempt, or a team member is on the call."""

        if self._callback_offered or self.callback_declined or self.handed_off:
            return ""
        self._callback_offered = True
        language = LANGUAGE_NAMES.get(self._language(), "English")
        return (
            f" Then, in {language} (the customer's current language), ask ONCE whether they would like "
            "someone from the team to contact them later. Do not promise when or how quickly. If they say "
            "yes: ask their name and how they prefer to be contacted (telephone or email). A telephone "
            "callback needs a phone number; if they give only an email, call it an email follow-up, never a "
            "telephone call. Show their details on screen with confirm_contact_on_screen, get their "
            "permission to save and share them, then call capture_customer_lead with follow_up_requested "
            "true, enquiry_type follow_up_request, and enquiry_notes saying they asked for a team member "
            f"({self._reason or 'their request'}) and their preferred contact method. Only after the result "
            "says it was saved tell them their request was saved for the team to follow up. If they say no, "
            "call decline_follow_up, carry on helping and do not ask again."
        )

    # ---- the tool ------------------------------------------------------------------------------------------------

    async def request(self, reason: str, context: str) -> str:
        """Ask for a team member. Returns what the assistant may say. Does not wait for an answer."""

        reason = " ".join((reason or "").split())[:300]
        if not reason:
            return "NOT REQUESTED: ask the customer briefly what they would like help with, then try again."
        if self.handed_off:
            return "A team member is already on the call."
        if self.active or self._busy:
            return "ALREADY REQUESTED: the team is already being asked. Tell the customer to hold on."
        if self._writes():
            return "NOT YET: a booking or save is still in progress. Finish that first, then try again."

        tracker = self._tracker()
        if tracker is not None and not getattr(tracker, "call_id", None):
            await tracker.start()
        call_id = getattr(tracker, "call_id", None)
        if not call_id:
            return "NOT REQUESTED: the call system is not available. Apologise briefly; you cannot connect them right now."

        # The customer's own summary choice decides whether any context is sent. Nothing is invented.
        context = "" if getattr(tracker, "summary_declined", False) else " ".join((context or "").split())[:1000]

        self._reason = reason
        self._callback_offered = False  # a new attempt may offer a follow-up again (unless declined)
        self._busy = True
        try:
            self._attempt_key = self._attempt_key or uuid.uuid4()
            status, data = await self._call("POST", "/api/transfers/request", body={
                "call_id": call_id, "reason": reason, "idempotency_key": str(self._attempt_key),
                **({"handoff_summary": context} if context else {}),
            })
        finally:
            self._busy = False

        result, transfer = data.get("result"), data.get("transfer") or {}
        if status not in (200, 201) or not transfer.get("transfer_id"):
            self._attempt_key = None
            return "NOT REQUESTED: the team could not be reached. Apologise briefly and keep helping."
        if result == "outside_support_hours":
            self._attempt_key = None
            return (
                "UNAVAILABLE: human support is closed right now. Say so honestly and keep helping."
                + self._offer_follow_up()
            )
        if result == "no_employee_available":
            self._attempt_key = None
            return (
                "UNAVAILABLE: no team member is available right now. Say so honestly and keep helping."
                + self._offer_follow_up()
            )

        self._transfer_id = str(transfer["transfer_id"])
        self._task = asyncio.get_running_loop().create_task(self._monitor(self._transfer_id, str(call_id)))
        await self.notify("waiting")
        return (
            "CHECKING: you are checking whether a team member is available. Tell the customer, in their "
            "language, in one short sentence, that you are checking and that they can keep talking to you "
            "or say never mind to cancel. Do not promise that someone will answer."
        )

    # ---- cancelling -----------------------------------------------------------------------------------------------

    async def cancel(self) -> str:
        transfer_id, call_id = self._transfer_id, getattr(self._tracker(), "call_id", None)
        if not transfer_id or not call_id or not self.active:
            return "NOTHING TO CANCEL: no team member was being requested."
        status, _data = await self._call("POST", f"/api/transfers/{transfer_id}/cancel", body={"call_id": call_id})
        if status == 409:
            return "TOO LATE: the team member has already joined; the cancel was not applied."
        await self._finish("cancelled")
        return "CANCELLED: the request for a team member was cancelled. Acknowledge briefly and carry on helping."

    async def _on_cancel_rpc(self, data: Any) -> str:
        if data.caller_identity != self._customer:
            return json.dumps({"ok": False})
        outcome = await self.cancel()
        return json.dumps({"ok": outcome.startswith("CANCELLED")})

    # ---- the monitor ----------------------------------------------------------------------------------------------

    async def _monitor(self, transfer_id: str, call_id: str) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + MAX_MONITOR_SECONDS
        last = None
        try:
            while loop.time() < deadline:
                await asyncio.sleep(POLL_SECONDS)
                status, data = await self._call("GET", f"/api/transfers/{transfer_id}", params={"call_id": call_id})
                transfer = data.get("transfer") or {}
                state = transfer.get("status")
                if status != 200 or not state:
                    continue  # a temporary backend problem: keep looking until the deadline
                if transfer.get("employee_id"):
                    self._expected = employee_identity(transfer_id)
                if state != last:
                    last = state
                    if state == "accepted" or state == "connecting":
                        await self.notify("connecting")
                if state == "connected":
                    if await self._handoff(transfer_id, call_id, transfer):
                        return
                    continue
                if state in CLOSED:
                    await self._explain_closed(state, transfer.get("failure_reason"))
                    return
            await self._explain_closed("timed_out", "no_answer")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error("The human transfer monitor failed", exc_info=True)
        finally:
            if not self.handed_off:
                await self._finish(None)

    async def _finish(self, notice: str | None) -> None:
        """Back to normal: the next request is a new logical attempt, the employee identity is no longer
        allowed in, and anyone who is in the room is removed."""

        expected, self._expected = self._expected, None
        self._attempt_key = None
        self._transfer_id = None
        if notice:
            await self.notify(notice)
        if expected:
            await self._remove(expected)
        task = self._task
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()

    async def _explain_closed(self, state: str, reason: str | None) -> None:
        if state == "cancelled":
            await self.notify("cancelled")
            return
        await self.notify("unavailable")
        failed_after_accept = reason in ("not_connected_in_time", "employee_left", "employee_lost")
        text = (
            "The team member could not connect. Tell the customer briefly, in their language, that it "
            "did not work out and that you are still here to help."
            if failed_after_accept
            else "No team member could take the call. Tell the customer briefly, in their language, that "
            "nobody is available right now and that you can keep helping."
        )
        text += self._offer_follow_up()
        try:
            self._session().generate_reply(instructions=text)
        except Exception:
            logger.warning("Could not tell the customer the transfer did not happen")

    # ---- the handoff ---------------------------------------------------------------------------------------------

    def _employee_ready(self, identity: str) -> bool:
        """The right employee is in the room with a published microphone and the customer is still here."""

        if self._room is None or self._customer is None:
            return False
        people = self._room.remote_participants
        employee = people.get(identity)
        return employee is not None and has_audio(employee) and self._customer in people

    async def _handoff(self, transfer_id: str, call_id: str, transfer: dict) -> bool:
        """Returns True when the assistant has left. False: it stays and the conversation goes on."""

        identity = employee_identity(transfer_id)
        for _ in range(READY_CHECKS):  # the website server verified the room; so does the agent
            if self._employee_ready(identity):
                break
            await asyncio.sleep(1.0)
        else:
            logger.warning("The employee's audio was not found in the room: the assistant stays")
            return False

        status, data = await self._call("GET", f"/api/transfers/{transfer_id}", params={"call_id": call_id})
        if status != 200 or (data.get("transfer") or {}).get("status") != "connected":
            return False  # cancelled, or ended, while we checked

        tracker, session = self._tracker(), self._session()
        try:
            if tracker is not None:
                await tracker.finalize_for_handoff()  # the permitted summary is saved before leaving
            handle = session.say(HANDOFF_ANNOUNCEMENTS.get(self._language(), HANDOFF_ANNOUNCEMENTS["en"]), allow_interruptions=False)
            await asyncio.wait_for(handle.wait_for_playout(), timeout=15)
        except Exception:
            logger.warning("The handoff announcement failed", exc_info=True)

        if not self._employee_ready(identity):  # the customer or employee left during the announcement
            logger.warning("The handoff was interrupted: the assistant stays")
            return False

        self.handed_off = True
        await self.notify("connected")
        try:
            session.input.set_audio_enabled(False)  # the assistant no longer listens
        except Exception:
            logger.warning("Could not switch the assistant's listening off", exc_info=True)
        await self._on_handed_off()  # closes the AI session and the job; the room is not deleted
        return True

    # ---- employees who should not be in the room ---------------------------------------------------------------------

    def _on_participant_connected(self, participant: Any) -> None:
        identity = getattr(participant, "identity", "") or ""
        if not identity.startswith(EMPLOYEE_PREFIX):
            return
        if identity == self._expected and (self.active or self.handed_off):
            return  # the assigned employee, joining for this transfer
        self._spawn(self._remove(identity))

    async def _remove(self, identity: str) -> None:
        """Remove an employee who is not (or no longer) allowed in, and revoke their token: LiveKit Cloud
        then refuses the old token when they try to rejoin. The cutoff is Unix SECONDS (one second ahead,
        so a token issued in this very second is covered). The backend does the same independently of this
        agent, which only covers the time the assistant is still in the room."""

        if self._api is None or self._room is None:
            return
        try:
            from livekit import api as livekit_api

            await self._api.room.remove_participant(
                livekit_api.RoomParticipantIdentity(
                    room=self._room.name, identity=identity, revoke_token_ts=int(time.time()) + 1
                )
            )
        except Exception as error:
            logger.warning("Could not remove a team member from the room: %s", type(error).__name__)

    # ---- the end of the call -------------------------------------------------------------------------------------------

    async def close(self) -> None:
        """The call is over: stop the monitor and any side tasks."""

        for task in [self._task, *self._side_tasks]:
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(*[t for t in [self._task, *self._side_tasks] if t is not None], return_exceptions=True)
