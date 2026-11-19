"""HTTP contract of POST /api/knowledge/search, using a stub knowledge base.

The app is used without its startup hook, so no embedding model is loaded.
"""

import pytest
from app.rag.service import SearchResult as Hit
from fastapi.testclient import TestClient
from main import app


def make_hit(**overrides):
    values = {
        "text": "TaskForce AI offers six service lines.",
        "score": 0.8532,
        "source_file": "services.md",
        "filename": "services.md",
        "title": "TaskForce AI - Services",
        "section": "Service lines",
        "doc_type": "md",
        "chunk_index": 1,
        "chunk_count": 4,
        "unverified": False,
        "is_mock": False,
        "source_urls": ["https://www.taskforceai.tech/"],
    }
    values.update(overrides)
    return Hit(**values)


class StubKnowledgeBase:
    def __init__(self, hits=None, chunks=10, error=None):
        self.hits = hits if hits is not None else [make_hit()]
        self.chunks = chunks
        self.error = error
        self.calls = []

    def search(self, query, top_k=None):
        self.calls.append((query, top_k))
        if self.error:
            raise self.error
        return self.hits

    def stats(self):
        return {"chunks": self.chunks}


@pytest.fixture
def client():
    app.state.knowledge_base = StubKnowledgeBase()
    yield TestClient(app)
    del app.state.knowledge_base


def post(client, body):
    return client.post("/api/knowledge/search", json=body)


def test_returns_content_source_and_score(client):
    response = post(
        client, {"question": "What services does TaskForce AI provide?", "top_k": 4}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["message"] is None
    assert body["results"] == [
        {
            "content": "TaskForce AI offers six service lines.",
            "source": "services.md",
            "relevance_score": 0.8532,
            "title": "TaskForce AI - Services",
            "section": "Service lines",
            "chunk_index": 1,
            "chunk_count": 4,
            "unverified": False,
            "is_mock": False,
            "source_urls": ["https://www.taskforceai.tech/"],
        }
    ]


def test_question_and_top_k_reach_the_search(client):
    post(client, {"question": "  opening hours  ", "top_k": 3})
    post(client, {"question": "pricing"})

    assert app.state.knowledge_base.calls == [("opening hours", 3), ("pricing", None)]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"question": ""},
        {"question": "   "},
        {"question": "x" * 501},
        {"question": 123},
        {"question": "ok", "top_k": 0},
        {"question": "ok", "top_k": 11},
        {"question": "ok", "top_k": "many"},
        {"query": "old field name"},
    ],
)
def test_invalid_requests_are_rejected_before_searching(client, body):
    response = post(client, body)

    assert response.status_code == 422
    assert app.state.knowledge_base.calls == []


def test_no_match_is_a_normal_empty_answer(client):
    app.state.knowledge_base = StubKnowledgeBase(hits=[])

    response = post(client, {"question": "something unrelated"})

    assert response.status_code == 200
    assert response.json() == {
        "results": [],
        "message": "No matching company information was found.",
    }


def test_empty_knowledge_base_is_explained(client):
    app.state.knowledge_base = StubKnowledgeBase(hits=[], chunks=0)

    response = post(client, {"question": "anything"})

    assert response.status_code == 200
    assert response.json()["message"] == "The knowledge base has no documents yet."


def test_search_failure_returns_503_without_leaking_details(client):
    app.state.knowledge_base = StubKnowledgeBase(
        error=RuntimeError("secret path C:/private/key")
    )

    response = post(client, {"question": "anything"})

    assert response.status_code == 503
    assert response.json() == {"detail": "Knowledge search is temporarily unavailable."}
    assert "secret" not in response.text


def test_missing_knowledge_base_returns_503():
    # The startup hook never produced a knowledge base.
    if hasattr(app.state, "knowledge_base"):
        del app.state.knowledge_base

    response = post(TestClient(app), {"question": "anything"})

    assert response.status_code == 503


def test_relevance_score_is_kept_between_zero_and_one(client):
    app.state.knowledge_base = StubKnowledgeBase(hits=[make_hit(score=-0.2)])

    assert post(client, {"question": "q"}).json()["results"][0]["relevance_score"] == 0


def test_only_the_expected_endpoints_exist():
    paths = set(app.openapi()["paths"])

    assert paths == {"/", "/health", "/api/knowledge/search", "/api/leads/capture", "/api/calendar/availability", "/api/calendar/book", "/api/appointments/{appointment_id}/retry-notification", "/api/calls", "/api/calls/start", "/api/calls/stats", "/api/calls/{call_id}", "/api/employees/availability", "/api/employees/heartbeat", "/api/transfers/request", "/api/transfers/pending", "/api/transfers/{transfer_id}", "/api/transfers/{transfer_id}/accept", "/api/transfers/{transfer_id}/decline", "/api/transfers/{transfer_id}/cancel", "/api/transfers/{transfer_id}/join", "/api/transfers/{transfer_id}/connected", "/api/transfers/{transfer_id}/complete", "/api/transfers/{transfer_id}/resolution", "/api/admin/stats", "/api/admin/leads", "/api/admin/leads/{lead_id}", "/api/admin/appointments",
        "/api/admin/appointments/{appointment_id}", "/api/users/sync", "/api/portal/appointments", "/api/portal/profile", "/api/portal/contact", "/api/contacts/validate"}
