# TaskForce AI - Supported Languages

Status: draft for internal review.
Part A = what the company advertises. Part B = what our current prototype does (agent/src/agent.py).
Tag legend: [CONFIRM] = needs internal confirmation.

## Part A - Advertised languages
- The voice agents page says agents can be set up for multiple languages, without naming them.
- The blog and homepage say TaskForce AI agents work in four languages: English, Sinhala, Tamil and Arabic. [CONFIRM]
- The About page says it handles customer communication in both Arabic and English.
- The blog says an agent can switch language based on the caller. [CONFIRM]
- The blog says the company built its own Sinhala voice engine, running in production since July 2026. [CONFIRM]
- The blog says the demo front desk can be called in Sinhala, Tamil, Arabic or English, but the demo page lists English as the voice language for the Hatton Hills demo. [CONFIRM which is correct]
- Gulf clients are served through the Muscat office; Sri Lankan clients through Colombo.

## Part B - Current prototype (internal)
Do not read this section to customers.
- English (Azure voice en-IN-NeerjaNeural, Indian English).
- Tamil (Azure voice ta-LK-SaranyaNeural, Sri Lankan Tamil).
- Sinhala (Azure voice si-LK-ThiliniNeural).
- Arabic: not supported in the prototype.
- Speech recognition uses Groq Whisper with automatic language detection; the agent switches voice by calling a language tool.

## What the voice agent should say
- Until confirmed otherwise, the prototype may say it supports English, Tamil and Sinhala.
- For Arabic or any other language, it should say it cannot confirm support and offer to connect the caller with the team. [CONFIRM wording]

## Not stated on the website
- Any language other than the four above.
- Dialect coverage, accent quality, or how well mixed-language speech is handled.
- A list of languages per service (for example whether WhatsApp agents support all four).

## Sources
- https://www.taskforceai.tech/ (knowledge/_raw_website/homepage.md)
- https://www.taskforceai.tech/about/ (about.md)
- https://www.taskforceai.tech/service/ai-voice-agents/ (voice_agents.md)
- https://www.taskforceai.tech/book-demo/ (demo_information.md)
- https://www.taskforceai.tech/blog/ai-company-in-sri-lanka/ (faq_blog_draft.md)
- Internal: agent/src/agent.py (Part B only)
