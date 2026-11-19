import asyncio
import functools
import logging
from pathlib import Path

from dotenv import load_dotenv
from livekit.agents import (
    Agent,
    AgentServer,
    AgentSession,
    JobContext,
    RunContext,
    TurnHandlingOptions,
    cli,
    function_tool,
    inference,
)
from livekit.plugins import anthropic, azure, groq

# Names that used to live in this file. They are read from here by existing callers and tests, so they
# stay importable. (Names a test PATCHES are deliberately not re-exported: patch them where they live.)
from backend_config import (  # noqa: F401
    AGENT_API_KEY_VARIABLE,
    BACKEND_API_URL_VARIABLE,
    KNOWLEDGE_API_URL_VARIABLE,
    LEAD_FALLBACK_CONTACT_VARIABLE,
    agent_api_key,
    backend_api_url,
    knowledge_api_url,
)
from booking_service import BookingFlow, booking_guidance, business_today, spoken_time  # noqa: F401
from call_tracking import create_tracker
from contact_confirmation import ContactSession
from human_transfer import HumanTransfer
from knowledge_client import (  # noqa: F401
    CAN_ARRANGE_DEMO,
    CAN_CONNECT_TO_TEAM,
    CAN_RECORD_FOLLOW_UP_REQUESTS,
    missing_information_rule,
    next_step_rule,
    no_match_message,
    search_knowledge,
    unavailable_message,
)
from language_channel import LanguageChannel
from languages import GREETINGS, LANGUAGES
from lead_service import (
    CONTACT_CHOICES,
    ENQUIRY_TYPES,
    INTERESTED_SERVICES,
    LEAD_ENDPOINT,  # noqa: F401
    LeadCapture,
    one_of,
)
from prompts import build_instructions
from turn_diagnostics import attach as attach_turn_diagnostics

# ============================================================
# 1. ENVIRONMENT CONFIGURATION
# ============================================================

AGENT_DIR = Path(__file__).resolve().parents[1]

load_dotenv(AGENT_DIR / ".env.local")

logger = logging.getLogger("taskforce-ai-agent")

# The HTTP client logs every request address at INFO level. Keep addresses (and any
# detail near them) out of the logs.
for _noisy_logger in ("httpx", "httpcore"):
    logging.getLogger(_noisy_logger).setLevel(logging.WARNING)



# How the assistant reacts when the customer speaks over it (livekit-agents 1.8). These are
# starting values, to be tuned only from the turn diagnostics (see turn_diagnostics.py):
#   min_duration 0.4 s: a short "Yes" / "No" / "ten o'clock" can stop the assistant (was 0.7 s, which
#     short words never reached). min_words stays 0: speech recognition only returns words AFTER the
#     customer stops talking, so a word threshold would delay every interruption.
#   false_interruption_timeout 3.0 s: after sound that stopped the assistant, the SDK waits this long
#     (counted from the end of the sound) for words before it decides it was noise and resumes. It must
#     exceed the endpointing delay (0.7 s) plus the Groq transcription time (was 2.0 s, which a slow
#     transcript could miss, so the assistant resumed its old sentence over the customer).
#   discard_audio_if_uninterruptible False: what the customer says during a protected write (a booking
#     or saving details) is kept in the conversation instead of being thrown away.
INTERRUPTION_OPTIONS = {
    "min_duration": 0.4,
    "resume_false_interruption": True,
    "false_interruption_timeout": 3.0,
    "discard_audio_if_uninterruptible": False,
}


def guarded_write(function):
    """Counts a protected write (a booking or saving the customer) while it runs, so a request for a
    team member can wait until it finishes instead of cutting into it."""

    @functools.wraps(function)
    async def wrapper(self, *args, **kwargs):
        self._writes_in_flight += 1
        try:
            return await function(self, *args, **kwargs)
        finally:
            self._writes_in_flight -= 1

    return wrapper


def build_stt():
    """Groq Whisper, recognising the conversation language (English unless the customer chose
    another on the website) instead of guessing it for every utterance: guessing turned short English
    speech such as "book a demo" into Malay words. The language later moves together with the Azure
    voice (Assistant._apply_language)."""

    return groq.STT(
        model="whisper-large-v3-turbo",
        language=LANGUAGES["en"]["stt_language"],
        detect_language=False,
        # A vocabulary hint only (see LANGUAGES).
        prompt=LANGUAGES["en"]["stt_prompt"],
    )


async def play_greeting(session, language_code: str):
    """Say the greeting once, in the current language. It is added to the chat context,
    so Claude knows it has already greeted the caller."""

    return await session.say(GREETINGS.get(language_code, GREETINGS["en"]))


# ============================================================
# 3. TASKFORCE AI ASSISTANT
# ============================================================

class Assistant(Agent):

    def __init__(self) -> None:

        super().__init__(

            # Claude is the main AI brain.
            # Preserve the already-working Claude integration.

            llm=anthropic.LLM(
                model="claude-sonnet-4-6",
            ),

            instructions=build_instructions(
                today=business_today().strftime("%A, %Y-%m-%d"),
                missing_information=missing_information_rule(),
            ),
        )

        # Initial conversation language.
        self.current_language = "en"
        self._language_lock = asyncio.Lock()
        self.language_channel = LanguageChannel(self)
        self._writes_in_flight = 0
        # Handing the customer to a team member (built when the call starts; see human_transfer.py).
        self.human: HumanTransfer | None = None

        # Call history for this one call (set when the call starts; None in unit tests).
        self.tracker = None
        # On-screen contact confirmation and the signed-in profile for this one call.
        self.contact = ContactSession()
        # The business rules for saving a customer and booking a demonstration live in lead_service.py and
        # booking_service.py and know nothing about LiveKit. This class only registers them as tools.
        # The language, tracker and clock are functions because they change during the call (or in tests).
        self.lead = LeadCapture(
            contact=self.contact,
            language=lambda: self.current_language,
            tracker=lambda: self.tracker,
        )
        self.booking = BookingFlow(
            lead=self.lead,
            contact=self.contact,
            tracker=lambda: self.tracker,
            today=lambda: business_today(),
        )

    # The call's saved customer, lead and idempotency keys live in the services above. These names stay
    # readable and writable here because the tests and the human-transfer code use them.
    @property
    def _customer_id(self) -> str | None:
        return self.lead.customer_id

    @_customer_id.setter
    def _customer_id(self, value: str | None) -> None:
        self.lead.customer_id = value

    @property
    def _lead_id(self) -> str | None:
        return self.lead.lead_id

    @_lead_id.setter
    def _lead_id(self, value: str | None) -> None:
        self.lead.lead_id = value

    @property
    def _lead_keys(self):
        return self.lead.keys

    @property
    def _saved_leads(self):
        return self.lead.saved

    @property
    def _booking_keys(self):
        return self.booking.keys

    # ========================================================
    # 4. LANGUAGE SWITCHING LOGIC
    # ========================================================

    @staticmethod
    def _protect_write(context) -> None:
        """Make the assistant's current turn uninterruptible while a write is in flight.

        livekit-agents cancels a running tool when the customer interrupts the turn, which could
        abandon a booking or a save half-way and lose its result. This marks the turn protected
        (RunContext.disallow_interruptions), bounded by the request's own timeout. Reads, such as
        searching knowledge or checking availability, stay interruptible. Safe to call without a
        context (tests) or after the turn was already interrupted (nothing left to protect)."""

        disallow = getattr(context, "disallow_interruptions", None)
        if disallow is None:
            return
        try:
            disallow()
        except RuntimeError:
            logger.info("The turn was interrupted before the write began")

    async def _apply_language(self, language_code: str) -> tuple[bool, str]:
        """Move speech recognition, the Azure voice and the conversation language together.

        Returns (changed, detail). Either all three change, or none do: if the second update fails
        the first is put back, and nothing is reported as changed. Takes effect from the next
        customer utterance. Logs never contain customer information."""

        config = LANGUAGES[language_code]

        async with self._language_lock:
            if self.current_language == language_code:
                return True, "already"

            previous = LANGUAGES[self.current_language]
            stt, tts = self.session.stt, self.session.tts

            if stt is None or tts is None:
                logger.error("Language switch impossible: speech services are not available")
                return False, "unavailable"

            try:
                stt.update_options(
                    language=config["stt_language"],
                    prompt=config["stt_prompt"],
                )
            except Exception:
                logger.exception("Language switch to %s failed: speech recognition not changed", config["name"])
                return False, "failed"

            try:
                tts.update_options(
                    language=config["tts_language"],
                    voice=config["voice"],
                )
            except Exception:
                logger.exception("Language switch to %s failed: voice not changed", config["name"])
                try:
                    stt.update_options(
                        language=previous["stt_language"],
                        prompt=previous["stt_prompt"],
                    )
                except Exception:
                    # Recognition and voice may now disagree: say so, so it can be recovered.
                    logger.error("Language switch could not be undone: recognition and voice may differ")
                    return False, "inconsistent"
                return False, "failed"

            self.current_language = language_code
            if self.tracker:
                self.tracker.set_language(language_code)

        logger.info("Switched recognition and voice to %s", config["name"])
        await self.language_channel.notify(language_code)
        return True, "changed"

    async def _switch_language(
        self,
        language_code: str,
    ) -> str:
        """The switch_to_* tools: the customer asked for another language by voice."""

        config = LANGUAGES[language_code]
        changed, detail = await self._apply_language(language_code)

        if changed and detail == "already":
            return f"The conversation is already in {config['name']}."

        if changed:
            return (
                f"Language successfully changed to {config['name']}: speech recognition and "
                f"the voice both use it from the customer's next words. Continue speaking in "
                f"{config['name']}."
            )

        previous = LANGUAGES[self.current_language]["name"]
        if detail == "inconsistent":
            return (
                "The language could NOT be changed and the voice settings may be out of step. "
                f"Say briefly, in {previous}, that you are having trouble with the language "
                "setting and suggest the customer chooses the language on the screen or "
                "restarts the call. Do not say the language changed."
            )
        return (
            f"The language was NOT changed; the conversation stays in {previous}. Say briefly, "
            f"in {previous}, that you could not change the language right now and carry on. "
            "Do not say it changed."
        )

    async def change_language_from_screen(self, language_code: str) -> bool:
        """The customer picked a language on the website during the call. Same atomic switch as
        the tools; Claude is told so it speaks the new language from now on."""

        if language_code not in LANGUAGES:
            return False
        changed, detail = await self._apply_language(language_code)
        if changed and detail == "changed":
            name = LANGUAGES[language_code]["name"]
            try:
                self.session.generate_reply(
                    instructions=(
                        f"The customer changed the conversation language to {name} on the "
                        f"website. From now on speak {name}. In {name}, say one short friendly "
                        f"sentence that you will continue in {name}, then wait for them."
                    )
                )
            except Exception:
                logger.warning("Could not announce the language change")
        return changed


    # ========================================================
    # 5. LANGUAGE SWITCHING FUNCTION TOOLS
    # ========================================================

    @function_tool
    async def search_company_information(
        self,
        context: RunContext,
        query: str,
    ) -> str:
        """Look up official TaskForce AI company information.

        Use this for any question about TaskForce AI: what the company
        does, its services, voice agents, industries, supported languages,
        demonstrations and how to contact it.

        Args:
            query: A short, complete question in the customer's own
                language (English, Tamil or Sinhala), for example
                "What services do you provide?" or the same question
                in Tamil or Sinhala. Do not translate it.
        """

        return await search_knowledge(query)


    @function_tool
    async def decline_call_summary(self, context: RunContext) -> str:
        """Call this if the caller says they do not want this call summarized or recorded for the team.

        Do not call it otherwise, and never push the caller to change their mind.
        """

        if self.tracker:
            self.tracker.decline_summary()

        return (
            "OK: no summary of this call will be made. Acknowledge briefly in the "
            "caller's language and carry on helping. Do not mention it again."
        )


    @function_tool
    async def check_demo_availability(
        self,
        context: RunContext,
        requested_date: str,
        preferred_period: str | None = None,
    ) -> str:
        """Look up free times for a demonstration on one date. Books nothing.

        Use when the customer asks when a demonstration could happen. Work the
        date out from today's date in your instructions. If the date is unclear,
        ask first instead of calling this.

        Args:
            requested_date: The date as YYYY-MM-DD, for example 2026-11-23.
            preferred_period: morning, afternoon or evening, only if the customer
                said so. Leave out otherwise.
        """

        return await self.booking.availability(requested_date, preferred_period)


    @function_tool
    @guarded_write
    async def book_demo_appointment(
        self,
        context: RunContext,
        requested_date: str,
        start_time: str,
        customer_confirmed_booking: bool,
    ) -> str:
        """Book the demonstration the customer chose: a Google Calendar event with a Meet link.

        Call this ONLY after the customer picked a time that check_demo_availability
        offered, you said the exact date and time back, and the customer clearly said
        yes to booking it. Choosing a time is not confirmation. The customer's details
        must already be saved with capture_customer_lead. Report only the actual result.

        Args:
            requested_date: The date as YYYY-MM-DD.
            start_time: The start time on a 24-hour clock as HH:MM, for example 14:00.
            customer_confirmed_booking: True only if the customer explicitly said yes
                when you asked whether to confirm the booking.
        """

        return await self.booking.book(
            requested_date,
            start_time,
            customer_confirmed_booking,
            protect=lambda: self._protect_write(context),
        )


    @function_tool
    async def confirm_contact_on_screen(
        self,
        context: RunContext,
        full_name: str,
        email: str,
        phone: str,
        company_name: str,
        use_account_email: bool,
        use_saved_phone: bool,
    ) -> str:
        """Show the customer's contact details on their screen so they can check, correct and confirm them.

        Use this on a website call once you have what the customer said (or when a signed-in
        customer wants to use their account details), instead of reading details back by voice.
        Pass only what the customer actually said; never invent anything. Use an empty string for
        anything not said, and false for the two yes/no choices unless the customer agreed.
        Confirming on screen is not permission to save details and not a booking.

        Args:
            full_name: The name the customer said, or an empty string.
            email: An email address the customer said, or an empty string.
            phone: A phone number the customer said, or an empty string.
            company_name: Their company if they mentioned it, or an empty string.
            use_account_email: True if a signed-in customer agreed to use their account email.
            use_saved_phone: True if a signed-in customer agreed their saved phone number is still right.
        """

        return await self.contact.request(
            full_name=full_name,
            email=email,
            phone=phone,
            company_name=company_name,
            use_account_email=use_account_email,
            use_saved_phone=use_saved_phone,
        )


    @function_tool
    @guarded_write
    async def capture_customer_lead(
        self,
        context: RunContext,
        full_name: str,
        permission_to_save_and_share: bool,
        details_confirmed_by_customer: bool,
        email: str | None = None,
        phone: str | None = None,
        company_name: str | None = None,
        enquiry_type: str | None = None,
        interested_service: str | None = None,
        enquiry_notes: str | None = None,
        demo_requested: bool = False,
        follow_up_requested: bool = False,
        contact_choice: str | None = None,
        phone_confirmed: bool | None = False,
    ) -> str:
        """Save a customer's contact details and enquiry so the team can follow up.

        Call this ONLY after the customer has agreed to have their contact
        details saved and shared with the team, AND has confirmed the details
        you read back to them. Never call it for a customer who only wants
        general information, who declined, or whose details are incomplete,
        guessed or not yet confirmed.

        Args:
            full_name: The customer's name, as they said it.
            permission_to_save_and_share: True only if the customer clearly agreed
                to have their contact details saved and shared with the team.
            details_confirmed_by_customer: True only if you read the name and
                contact details back and the customer confirmed they are correct.
            email: The customer's email address, if they gave one.
            phone: The customer's phone number, if they gave one.
            company_name: Their company, only if they mentioned it.
            enquiry_type: What the enquiry is about: general_enquiry, demo_request,
                follow_up_request, pricing_enquiry or other. Leave out if unsure.
            interested_service: The service they are interested in: ai_voice_agents,
                ai_booking_agents, ai_workflow_agents, ai_document_processing,
                business_intelligence, custom_ai_software or not_sure. Leave out if
                they did not say.
            enquiry_notes: One or two short sentences about what they want.
            demo_requested: True if the customer asked for a demonstration.
            follow_up_requested: True if the customer asked for a follow-up.
            contact_choice: Leave out. Only after the result said the email and phone
                cannot be used together: email or phone, whichever the customer chose.
            phone_confirmed: True only if you read the phone number back digit by
                digit (or in small groups) and the customer said it is correct.
        """

        # Saving the customer is a write: it is never cancelled half-way by an interruption.
        self._protect_write(context)

        return await self._capture_lead(
            full_name=full_name,
            permission=permission_to_save_and_share,
            confirmed=details_confirmed_by_customer,
            email=email,
            phone=phone,
            company_name=company_name,
            enquiry_type=one_of(enquiry_type, ENQUIRY_TYPES),
            interested_service=one_of(interested_service, INTERESTED_SERVICES),
            enquiry_notes=enquiry_notes,
            demo_requested=demo_requested,
            follow_up_requested=follow_up_requested,
            contact_choice=one_of(contact_choice, CONTACT_CHOICES),
            phone_confirmed=bool(phone_confirmed),
        )


    async def _capture_lead(
        self,
        *,
        full_name: str,
        permission: bool,
        confirmed: bool,
        email: str | None,
        phone: str | None,
        company_name: str | None,
        enquiry_type: str | None,
        interested_service: str | None,
        enquiry_notes: str | None,
        demo_requested: bool,
        follow_up_requested: bool,
        contact_choice: str | None,
        phone_confirmed: bool = False,
    ) -> str:
        """Save the customer through LeadCapture (lead_service.py), which owns the rules."""

        return await self.lead.capture(
            full_name=full_name,
            permission=permission,
            confirmed=confirmed,
            email=email,
            phone=phone,
            company_name=company_name,
            enquiry_type=enquiry_type,
            interested_service=interested_service,
            enquiry_notes=enquiry_notes,
            demo_requested=demo_requested,
            follow_up_requested=follow_up_requested,
            contact_choice=contact_choice,
            phone_confirmed=phone_confirmed,
        )


    @function_tool
    async def request_human_assistance(
        self,
        context: RunContext,
        reason: str,
        customer_context: str,
    ) -> str:
        """Ask for a team member to take over the call. Use ONLY when the customer clearly asks to speak
        to a person, a human, an agent or a team member. It does not wait for an answer: tell the
        customer you are checking availability and keep talking to them meanwhile.

        Args:
            reason: Why the customer wants a person, in a few words.
            customer_context: One short factual sentence from what the customer actually said, to help
                the team member. An empty string if there is nothing useful. Never invent anything and
                never include phone numbers or email addresses.
        """

        if self.human is None:
            return "UNAVAILABLE: connecting to a team member is not possible on this call. Say so and keep helping."
        return await self.human.request(reason, customer_context)

    @function_tool
    async def cancel_human_assistance(self, context: RunContext) -> str:
        """Cancel a pending request for a team member. Use when the customer says never mind, cancel,
        or that they no longer want to speak to a person while you are checking availability."""

        if self.human is None:
            return "NOTHING TO CANCEL."
        return await self.human.cancel()

    @function_tool
    async def decline_follow_up(self, context: RunContext) -> str:
        """The customer said no to being contacted later after a team member could not be reached. Call it
        so you do not ask again. It saves nothing and creates no customer or lead."""

        if self.human is not None:
            self.human.callback_declined = True
        return "OK: no follow-up will be arranged. Acknowledge briefly in their language and carry on helping."

    @function_tool
    async def switch_to_english(
        self,
        context: RunContext,
    ) -> str:
        """Switch speech recognition and the assistant voice to English. Only when the customer clearly asks for English."""

        return await self._switch_language("en")


    @function_tool
    async def switch_to_tamil(
        self,
        context: RunContext,
    ) -> str:
        """Switch speech recognition and the assistant voice to Sri Lankan Tamil. Only when the customer clearly asks for Tamil."""

        return await self._switch_language("ta")


    @function_tool
    async def switch_to_sinhala(
        self,
        context: RunContext,
    ) -> str:
        """Switch speech recognition and the assistant voice to Sri Lankan Sinhala. Only when the customer clearly asks for Sinhala."""

        return await self._switch_language("si")


# ============================================================
# 6. LIVEKIT AGENT SERVER
# ============================================================

server = AgentServer()


@server.rtc_session(agent_name="my-agent")
async def my_agent(ctx: JobContext):

    ctx.log_context_fields = {
        "room": ctx.room.name,
    }


    # ========================================================
    # 7. GROQ - SPEECH TO TEXT
    # ========================================================

    groq_stt = build_stt()


    # ========================================================
    # 8. AZURE - TEXT TO SPEECH
    # ========================================================

    azure_tts = azure.TTS(

        # Default language: English.
        voice="en-IN-NeerjaNeural",

        language="en-IN",
    )


    # ========================================================
    # 9. SILERO VOICE ACTIVITY DETECTION
    # ========================================================

    # Slightly less eager than the defaults (0.5 / 0.05 s), so a fan, a key click or a
    # distant voice is less likely to count as the customer speaking.
    silero_vad = inference.VAD(
        model="silero",
        activation_threshold=0.6,
        min_speech_duration=0.15,
    )


    # ========================================================
    # 10. LIVEKIT AGENT SESSION
    # ========================================================

    session = AgentSession(

        # Speech recognition.
        stt=groq_stt,

        # Spoken response.
        tts=azure_tts,

        # Local speech activity detection.
        vad=silero_vad,

        # VAD-only turn detection.
        turn_handling=TurnHandlingOptions(

            turn_detection="vad",

            # Wait a little longer after silence before the turn ends (default 0.5 s),
            # so a customer who pauses to think is not answered too early.
            endpointing={
                "min_delay": 0.7,
            },

            # In production mode (`start`) the interruption check is VAD-based. See
            # INTERRUPTION_OPTIONS above for what each value does.
            interruption=INTERRUPTION_OPTIONS,

            # Allow response generation while waiting
            # for the end of the user's turn.
            preemptive_generation={
                "enabled": True,
            },
        ),
    )


    # ========================================================
    # 11. START THE AGENT SESSION
    # ========================================================

    assistant = Assistant()

    # TEMPORARY: timing-only diagnostics for tuning interruptions (no conversation text is logged).
    attach_turn_diagnostics(session, INTERRUPTION_OPTIONS)

    # Call history: one tracker per call. Its work never blocks the conversation.
    tracker = create_tracker(getattr(ctx.job, "id", None), ctx.room.name)
    assistant.tracker = tracker
    session.on("conversation_item_added", tracker.on_item)
    session.on("close", tracker.on_close)
    ctx.add_shutdown_callback(tracker.on_shutdown)

    # The website's End call button sends this just before leaving, so the record can say the
    # customer ended the call themselves.
    def on_call_data(packet) -> None:
        if getattr(packet, "topic", None) == "call.end":
            tracker.user_ended_call()

    ctx.room.on("data_received", on_call_data)

    await session.start(

        agent=assistant,

        room=ctx.room,
    )


    # ========================================================
    # 12. CONNECT TO LIVEKIT ROOM
    # ========================================================

    await ctx.connect()

    # The website's server signs the token, so these attributes can be trusted: the
    # language the caller picked and (if signed in) their website user id.
    attributes: dict[str, str] = {}
    participant = None
    try:
        participant = await asyncio.wait_for(ctx.wait_for_participant(), 10)
        attributes = dict(participant.attributes or {})
    except Exception:
        logger.warning("No caller attributes were available; using defaults")

    tracker.set_user(attributes.get("user_id"))
    tracker.begin()

    # The website marks its calls (client=web). On those, contact details are confirmed on screen.
    await assistant.contact.attach(
        room=ctx.room,
        participant=participant,
        attributes=attributes,
        session=session,
        assistant=assistant,
    )

    # The website's language choice, applied to recognition AND voice before the greeting. If it
    # cannot be applied the call stays consistently in English.
    if assistant.contact.web:
        assistant.language_channel.attach(room=ctx.room, participant=participant)
    chosen = attributes.get("language")
    if chosen in LANGUAGES:
        await assistant._switch_language(chosen)

    # Speech recognition listens only to THIS customer. A team member joining later is a different
    # participant, so their voice never reaches the assistant's speech recognition.
    if assistant.contact.web and participant is not None:
        try:
            session.room_io.set_participant(participant.identity)
        except Exception:
            logger.warning("Could not bind the assistant to the customer explicitly")

        async def leave_after_handoff() -> None:
            await session.aclose()  # the room is left alone: delete_room_on_close stays False
            ctx.shutdown("handed over to a team member")

        assistant.human = HumanTransfer(
            session_getter=lambda: session,
            tracker_getter=lambda: tracker,
            language_getter=lambda: assistant.current_language,
            backend=lambda: (backend_api_url(), agent_api_key()),
            writes_in_flight=lambda: assistant._writes_in_flight,
            on_handed_off=leave_after_handoff,
        )
        assistant.human.attach(room=ctx.room, participant=participant, api=getattr(ctx, "api", None))
        ctx.add_shutdown_callback(lambda *_: assistant.human.close())


    # ========================================================
    # 13. INITIAL GREETING
    # ========================================================

    # A fixed greeting goes straight to Azure TTS (no Claude request first). The voice
    # was already switched above, so it is spoken in the language the caller chose.
    await play_greeting(session, assistant.current_language)


# ============================================================
# 14. APPLICATION ENTRY POINT
# ============================================================

if __name__ == "__main__":

    cli.run_app(server)

