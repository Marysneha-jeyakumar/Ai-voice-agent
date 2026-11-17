"""Tamil and Sinhala questions must find the English company documents.

This uses the real embedding model and the real index in backend/data/chroma, so it
is skipped automatically when the model is not downloaded or the index is not built
(run scripts/ingest_knowledge.py first). It needs no network.
"""

import pytest
from app.config import settings
from app.rag.service import KnowledgeBase

TOP_K = 3

# (topic, files that really answer it, English, Tamil, Sinhala).
# Mock files are accepted as alternatives while the real answers are missing.
CASES = [
    (
        "company",
        {"company_overview.md"},
        "What is TaskForce AI?",
        "TaskForce AI என்றால் என்ன?",
        "TaskForce AI කියන්නේ මොකක්ද?",
    ),
    (
        "services",
        {"services.md"},
        "What services do you provide?",
        "நீங்கள் என்ன சேவைகளை வழங்குகிறீர்கள்?",
        "ඔබ සපයන සේවාවන් මොනවාද?",
    ),
    (
        "voice agent",
        {"voice_agent_capabilities.md"},
        "What is an AI voice agent?",
        "AI குரல் முகவர் என்றால் என்ன?",
        "AI හඬ නියෝජිතයා යනු කුමක්ද?",
    ),
    (
        "languages",
        {"supported_languages.md"},
        "Can your voice agent speak Tamil and Sinhala?",
        "உங்கள் குரல் முகவர் தமிழிலும் சிங்களத்திலும் பேச முடியுமா?",
        "ඔබේ හඬ නියෝජිතයාට දෙමළ සහ සිංහලෙන් කතා කළ හැකිද?",
    ),
    (
        "industries",
        {"industry_use_cases.md"},
        "Which industries can benefit?",
        "எந்தத் தொழில்துறைகள் இதனால் பயனடையலாம்?",
        "මෙයින් ප්‍රයෝජන ලබන කර්මාන්ත මොනවාද?",
    ),
    (
        "demo",
        {"demo_information.md"},
        "Can I request a demonstration?",
        "நான் ஒரு டெமோ கேட்கலாமா?",
        "මට ඩෙමෝ එකක් ඉල්ලන්න පුළුවන්ද?",
    ),
    (
        "location",
        {"company_overview.md", "mock/company_facts_mock.md"},
        "Where is your office?",
        "உங்கள் அலுவலகம் எங்கே உள்ளது?",
        "ඔබේ කාර්යාලය පිහිටා ඇත්තේ කොහෙද?",
    ),
    (
        "pricing",
        {"faq.md", "mock/pricing_and_packages_mock.md"},
        "How much does it cost?",
        "இதன் விலை என்ன?",
        "මිල කීයද?",
    ),
]

LANGUAGES = {"english": 2, "tamil": 3, "sinhala": 4}


@pytest.fixture(scope="module")
def knowledge_base():
    kb = KnowledgeBase(settings)

    try:
        _ = kb.model  # Loads from the local cache only if it is already downloaded.
    except Exception:
        pytest.skip("embedding model is not available offline")

    if not kb.is_index_usable():
        pytest.skip("knowledge index is not built; run scripts/ingest_knowledge.py")

    return kb


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("case", CASES, ids=[case[0] for case in CASES])
def test_question_finds_the_right_document(knowledge_base, case, language):
    topic, expected = case[0], case[1]
    question = case[LANGUAGES[language]]

    found = [hit.source_file for hit in knowledge_base.search(question, TOP_K)]

    assert expected & set(found), (
        f"{language} question about {topic} found {found}, expected one of {expected}"
    )
