"""Embedding generation with the real multilingual-e5-small model.

Skipped automatically if the model has not been downloaded yet. It needs no network:
the model is loaded from the local cache only.
"""

import numpy as np
import pytest
from app.config import settings
from app.rag.service import PASSAGE_PREFIX, QUERY_PREFIX, KnowledgeBase

SERVICES = (
    "TaskForce AI offers AI voice agents, booking agents, workflow automation, "
    "document processing, business intelligence and custom software."
)
UNRELATED = "Parking is free for visitors behind the building on weekday mornings."


@pytest.fixture(scope="module")
def kb() -> KnowledgeBase:
    knowledge_base = KnowledgeBase(settings)

    try:
        _ = knowledge_base.model
    except Exception:
        pytest.skip("embedding model is not available offline")

    return knowledge_base


def similarity(a: list[float], b: list[float]) -> float:
    return float(np.dot(a, b))  # Vectors are normalised, so this is the cosine.


def test_embeddings_have_the_expected_shape_and_are_normalised(
    kb: KnowledgeBase,
) -> None:
    vectors = kb._embed([SERVICES, UNRELATED], PASSAGE_PREFIX)

    assert len(vectors) == 2
    assert all(len(vector) == 384 for vector in vectors)
    assert all(abs(np.linalg.norm(vector) - 1.0) < 1e-3 for vector in vectors)


def test_the_same_text_always_gives_the_same_embedding(kb: KnowledgeBase) -> None:
    first = kb._embed([SERVICES], PASSAGE_PREFIX)[0]
    second = kb._embed([SERVICES], PASSAGE_PREFIX)[0]

    assert similarity(first, second) == pytest.approx(1.0, abs=1e-4)


def test_query_and_passage_prefixes_change_the_embedding(kb: KnowledgeBase) -> None:
    as_passage = kb._embed([SERVICES], PASSAGE_PREFIX)[0]
    as_query = kb._embed([SERVICES], QUERY_PREFIX)[0]

    assert similarity(as_passage, as_query) < 0.999


def test_prefixes_are_the_ones_e5_was_trained_with() -> None:
    assert PASSAGE_PREFIX == "passage: "
    assert QUERY_PREFIX == "query: "


@pytest.mark.parametrize(
    "question",
    [
        "What services do you provide?",
        "நீங்கள் என்ன சேவைகளை வழங்குகிறீர்கள்?",
        "ඔබ සපයන සේවාවන් මොනවාද?",
    ],
    ids=["english", "tamil", "sinhala"],
)
def test_a_question_is_closer_to_the_matching_english_passage(
    kb: KnowledgeBase, question: str
) -> None:
    query = kb._embed([question], QUERY_PREFIX)[0]
    services, unrelated = kb._embed([SERVICES, UNRELATED], PASSAGE_PREFIX)

    assert similarity(query, services) > similarity(query, unrelated)
