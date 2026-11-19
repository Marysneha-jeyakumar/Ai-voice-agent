"""The three conversation languages: voices, recognition settings and the greeting for each.

Plain data with no LiveKit or provider imports, so it can be read and tested on its own.
The LiveKit agent applies it (agent.py, Assistant._apply_language)."""

# One entry per language: the Azure voice AND the Groq Whisper recognition language move together
# (see Assistant._apply_language). stt_prompt is a short VOCABULARY hint only (names and terms, never
# a sentence or a command such as "book a demo"), because Whisper can repeat a prompt back on noise or
# silence. For Tamil and Sinhala it holds only Latin brand terms, so it does not pull speech towards
# English.
LANGUAGES = {
    "en": {
        "name": "English",
        "tts_language": "en-IN",
        "voice": "en-IN-NeerjaNeural",
        "stt_language": "en",
        "stt_prompt": (
            "TaskForce AI, demonstration, AI voice agent, appointment, "
            "Google Meet, customer enquiries, calendar availability."
        ),
    },

    "ta": {
        "name": "Tamil",
        "tts_language": "ta-LK",
        "voice": "ta-LK-SaranyaNeural",
        "stt_language": "ta",
        "stt_prompt": "TaskForce AI, Google Meet.",
    },

    "si": {
        "name": "Sinhala",
        "tts_language": "si-LK",
        "voice": "si-LK-ThiliniNeural",
        "stt_language": "si",
        "stt_prompt": "TaskForce AI, Google Meet.",
    },
}


# The first thing the caller hears, spoken directly by Azure TTS without asking Claude.
GREETINGS = {
    "en": "Hello! Welcome to TaskForce AI. How can I help you today?",
    "ta": "வணக்கம்! TaskForce AI நிறுவனத்திற்கு உங்களை வரவேற்கிறோம். இன்று நான் உங்களுக்கு எப்படி உதவலாம்?",
    "si": "ආයුබෝවන්! TaskForce AI වෙත ඔබව සාදරයෙන් පිළිගනිමු. අද මම ඔබට කෙසේ උදව් කළ හැකිද?",
}
