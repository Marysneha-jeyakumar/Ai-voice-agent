"""Company knowledge for the assistant: the backend search client and what the assistant may offer.

No LiveKit imports. The FastAPI backend owns the ChromaDB index; this module only asks it."""

import logging

import aiohttp

from backend_config import KNOWLEDGE_API_URL_VARIABLE, knowledge_api_url

logger = logging.getLogger("taskforce-ai-agent")

# A voice caller will not wait long. Fail fast and answer without the lookup.
KNOWLEDGE_TIMEOUT_SECONDS = 4

# What this assistant can really do today. Offer a demonstration or a handover to
# the company team only after the feature exists AND the flag is switched to True.
CAN_ARRANGE_DEMO = False
CAN_CONNECT_TO_TEAM = False

# The assistant can record a customer's details and request through the backend
# (capture_customer_lead). That is only a record for the team: it books nothing,
# sends nothing and contacts nobody.
CAN_RECORD_FOLLOW_UP_REQUESTS = True


def next_step_rule() -> str:
    """What the assistant may offer when it cannot answer."""

    offers = []

    if CAN_ARRANGE_DEMO:
        offers.append("arranging a demonstration")

    if CAN_CONNECT_TO_TEAM:
        offers.append("connecting the caller with the company team")

    if not offers:
        rule = (
            "Do not offer or suggest arranging a demonstration, and do not "
            "suggest contacting, calling or connecting the caller with the "
            "company team, because this assistant cannot do that yet. If the "
            "caller asks how to reach the company or try a demonstration, give "
            "only the details found in the company information. "
        )

        if CAN_RECORD_FOLLOW_UP_REQUESTS:
            return rule + (
                "Only if the caller asks for a demonstration or a follow-up, or "
                "wants the team to look into something you cannot answer, you "
                "may offer to record their details and request for the team "
                "(capture_customer_lead). Never offer it after answering a "
                "question, when the caller says thanks or goodbye, or just to "
                "end the conversation. Never say anyone has been contacted or "
                "that anything has been booked, and never promise when the team "
                "will respond."
            )

        return rule + "Otherwise offer to help with another question."

    return "You may offer " + " or ".join(offers) + "."


def missing_information_rule() -> str:
    return (
        "Say politely, in the language the caller is using, that this "
        "information is not currently available. Do not guess. "
        + next_step_rule()
    )


def no_match_message() -> str:
    return "No matching company information was found. " + missing_information_rule()


def unavailable_message() -> str:
    # While the system is struggling, do not offer to record details either: the
    # same backend that saves them may be the part that is down.
    return (
        "The company knowledge lookup is unavailable right now. "
        "Tell the caller you cannot check that at the moment. "
        "Do not guess. Do not offer or suggest arranging a demonstration, "
        "contacting the team or recording their details while the lookup is "
        "unavailable. Offer to help with another question."
    )



async def search_knowledge(query: str) -> str:
    """Ask the backend for the passages that best match the question."""

    base_url = knowledge_api_url()

    if base_url is None:
        logger.error(
            "%s is not set to an http(s) URL; company lookups are disabled",
            KNOWLEDGE_API_URL_VARIABLE,
        )
        return unavailable_message()

    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=KNOWLEDGE_TIMEOUT_SECONDS)
        ) as http, http.post(
            f"{base_url}/api/knowledge/search",
            json={"question": query},
        ) as response:
            response.raise_for_status()
            data = await response.json()

    except Exception:
        logger.exception("Knowledge search failed")
        return unavailable_message()

    results = data.get("results", [])

    if not results:
        return no_match_message()

    lines = [
        "Company information, most relevant first. Answer only from this.",
        "Reply in the language the caller is using, in at most three plain "
        "spoken sentences. Every sentence must be in that language: never copy "
        "an English sentence from the passages. No lists, numbering, bold, "
        "headings or emoji. "
        "Keep product and technical terms such as TaskForce AI, AI, voice "
        "agent, WhatsApp and CRM in English. For a long topic, give the two "
        "or three main points and offer to say more.",
        "If these passages do not answer the question, say the information is "
        "not currently available and do not guess. " + next_step_rule(),
        "Passages marked UNVERIFIED are not confirmed: say 'according to "
        "the company website' and do not state them as certain.",
        "Passages marked MOCK-SAMPLE are made-up test data: if you use one, "
        "say it is sample information that is not confirmed.",
    ]

    for number, item in enumerate(results, start=1):
        marker = " MOCK-SAMPLE" if item.get("is_mock") else ""
        marker += " UNVERIFIED" if item["unverified"] else ""
        lines.append(f"\n[{number}]{marker} {item['section']}\n{item['content']}")

    return "\n".join(lines)
