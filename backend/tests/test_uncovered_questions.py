"""Questions the knowledge base does not cover.

The real index must not contain the answer, and the API must respond calmly. Skipped
if the index is not built (run scripts/ingest_knowledge.py first).
"""

import main
import pytest
from app.config import settings
from app.rag.service import KnowledgeBase
from fastapi.testclient import TestClient

# (question in English, Tamil, Sinhala, word that would only appear in a real answer)
UNCOVERED = [
    (
        "Do you integrate with Salesforce?",
        "நீங்கள் Salesforce உடன் இணைக்க முடியுமா?",
        "ඔබට Salesforce සමඟ ඒකාබද්ධ විය හැකිද?",
        "salesforce",
    ),
    (
        "Do you have an office in Singapore?",
        "உங்களுக்கு சிங்கப்பூரில் அலுவலகம் உள்ளதா?",
        "ඔබට සිංගප්පූරුවේ කාර්යාලයක් තිබෙනවාද?",
        "singapore",
    ),
    (
        "What is the weather in Colombo today?",
        "இன்று கொழும்பில் வானிலை எப்படி?",
        "අද කොළඹ කාලගුණය කොහොමද?",
        "weather",
    ),
]


@pytest.fixture(scope="module")
def kb() -> KnowledgeBase:
    knowledge_base = KnowledgeBase(settings)

    try:
        _ = knowledge_base.model
    except Exception:
        pytest.skip("embedding model is not available offline")

    if not knowledge_base.is_index_usable():
        pytest.skip("knowledge index is not built; run scripts/ingest_knowledge.py")

    return knowledge_base


@pytest.mark.parametrize("language", [0, 1, 2], ids=["english", "tamil", "sinhala"])
@pytest.mark.parametrize("case", UNCOVERED, ids=["salesforce", "singapore", "weather"])
def test_the_knowledge_base_does_not_contain_the_answer(
    kb: KnowledgeBase, case: tuple[str, ...], language: int
) -> None:
    hits = kb.search(case[language], top_k=6)
    text = " ".join(hit.text.lower() for hit in hits)

    assert case[3] not in text


def test_the_api_answers_calmly_when_nothing_matches(kb: KnowledgeBase) -> None:
    main.app.state.knowledge_base = kb

    try:
        response = TestClient(main.app).post(
            "/api/knowledge/search",
            json={"question": "Do you integrate with Salesforce?"},
        )
    finally:
        del main.app.state.knowledge_base

    assert response.status_code == 200
    body = response.json()
    # Retrieval always returns the closest passages. Claude decides they do not answer
    # the question, so the API must never present them as a confirmed answer to it.
    assert all(
        0 <= hit["relevance_score"] <= 1 and hit["source"] for hit in body["results"]
    )
    assert "salesforce" not in " ".join(
        hit["content"].lower() for hit in body["results"]
    )
