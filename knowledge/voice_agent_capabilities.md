# TaskForce AI - Voice Agent Capabilities

Status: draft for internal review.
This file has two separate parts: Part A is what the company ADVERTISES on its website. Part B is what OUR CURRENT PROTOTYPE actually does, taken from agent/src/agent.py. Do not present Part A as something the prototype can do.
Tag legend: [CONFIRM] = needs internal confirmation.

## Part A - Advertised capabilities (website)
The website describes AI voice agents as conversational AI that handles phone calls with natural, human-like voices. They are said to understand context, respond intelligently and connect to business systems to act during a call.

Advertised abilities:
- Answer incoming calls and make outbound calls.
- Be available 24/7, including after hours.
- Answer FAQs, product, pricing and availability questions.
- Check calendars, book, confirm and reschedule appointments.
- Qualify leads on outbound calls and pass promising leads to sales with notes.
- Make appointment reminder, payment reminder and customer satisfaction survey calls.
- Re-engage dormant customers.
- Give order status and tracking information.
- Route calls between locations.
- Transfer a call to a person with the conversation context (warm transfer).

Advertised setup process:
- Learn the client's call flow; train on business knowledge, FAQs and scripts.
- Client chooses voice, tone and personality.
- Multi-language setup.
- Integration with calendar, CRM and booking systems.
- Review of call analytics to improve the agent over time.
- Remote support with monthly updates and quarterly strategy meetings. [CONFIRM]

Advertised top use cases: call centres for banks, hospitality reservations, product information and pricing enquiries.

Blog statements [CONFIRM before stating]:
- Voice agents handle inbound and outbound calls in English, Sinhala, Tamil and Arabic.
- The company built its own Sinhala voice engine, in production since July 2026.
- Agents work with Dialog and Mobitel SIP lines.

Website figures not included here: the website shows many numbers (for example latency, uptime, accuracy, cost savings, no-show reduction). They are not confirmed, so they are not stated as facts. See the review list.

## Part B - Current prototype (internal, from agent/src/agent.py)
Do not read this section to customers.
- Framework: LiveKit Agents voice agent (agent name "my-agent").
- Language model: Anthropic Claude (model set in code as claude-sonnet-4-6).
- Speech to text: Groq Whisper (whisper-large-v3-turbo) with automatic language detection.
- Text to speech: Azure voices - English en-IN-NeerjaNeural, Tamil ta-LK-SaranyaNeural, Sinhala si-LK-ThiliniNeural.
- Voice activity detection: Silero. Turn detection: voice activity only, with preemptive generation on.
- Languages: English, Tamil, Sinhala. The agent starts in English, tells the caller the three languages are available, and switches voice with three tools (switch_to_english, switch_to_tamil, switch_to_sinhala).
- Behaviour set in its instructions: friendly and professional, short answers, one question at a time, no Markdown in speech, do not invent company information, say politely when it does not know.
- The prototype is a voice pipeline demonstration. Its instructions say not to claim it has booked appointments, checked calendars, sent emails or transferred calls.
- Not implemented in agent.py: company knowledge base, calendar or booking integration, CRM, email, call transfer, outbound calling, telephony (SIP), Arabic, call analytics.
- Knowledge base: not connected yet. The instructions say it will be added in a later stage.

## Gaps between advertised and prototype
- Arabic: advertised, not in the prototype.
- Phone calls (inbound/outbound), SIP: advertised, not in the prototype.
- Booking, calendar, CRM, transfers, reminders, surveys: advertised, not in the prototype.
- The advertised "own Sinhala voice engine" is not what the prototype uses; it uses an Azure Sinhala voice. [CONFIRM] which voice should be used in demos.

## Sources
- https://www.taskforceai.tech/service/ai-voice-agents/ (knowledge/_raw_website/voice_agents.md)
- https://www.taskforceai.tech/ (homepage.md)
- https://www.taskforceai.tech/blog/ai-company-in-sri-lanka/ (faq_blog_draft.md)
- Internal: agent/src/agent.py (Part B only)
