"""Chunking rules checked against the real knowledge folder. No model download.

Run from backend/:  uv run --with pytest python -m pytest tests
"""

from app.config import settings
from app.rag.chunking import DEFAULT_CHUNK_OVERLAP, DEFAULT_CHUNK_SIZE, load_chunks

REAL_FILES = {
    "company_overview.md",
    "services.md",
    "voice_agent_capabilities.md",
    "supported_languages.md",
    "industry_use_cases.md",
    "demo_information.md",
    "faq.md",
}


def _all():
    return load_chunks(settings.knowledge_dir, include_mock=True).chunks


def _real():
    return [chunk for chunk in _all() if not chunk.is_mock]


def test_every_curated_file_is_indexed():
    assert {chunk.source_file for chunk in _real()} == REAL_FILES


def test_raw_website_and_notes_are_not_indexed():
    for chunk in _all():
        assert "_raw_website" not in chunk.source_file
        assert chunk.filename not in {"INFORMATION_NEEDED.md", "README.md"}


def test_internal_sections_are_not_indexed():
    for chunk in _all():
        assert not chunk.section.startswith(("Part B", "Gaps between", "Sources"))
        assert "agent/src/agent.py" not in chunk.text
        assert not chunk.text.startswith(("Status:", "Tag legend:"))


def test_no_pricing_or_performance_figures_in_real_documents():
    text = " ".join(chunk.text for chunk in _real())
    for figure in ("LKR", "99.99", "65%", "45 ms", "SOC-2 compliant"):
        assert figure not in text


def test_mock_documents_are_flagged_and_can_be_switched_off():
    mock = [chunk for chunk in _all() if chunk.is_mock]
    assert mock
    assert all(chunk.source_file.startswith("mock/") for chunk in mock)
    assert {chunk.doc_type for chunk in mock} == {"md", "txt"}

    without = load_chunks(settings.knowledge_dir, include_mock=False)
    assert not any(chunk.is_mock for chunk in without.chunks)


def test_each_faq_question_is_its_own_chunk():
    questions = [
        chunk
        for chunk in _real()
        if chunk.source_file == "faq.md" and chunk.text.startswith("Q:")
    ]
    assert len(questions) >= 10
    assert all("\nQ:" not in chunk.text for chunk in questions)


def test_unverified_flag_follows_confirm_marker():
    for chunk in _all():
        assert chunk.unverified == ("[CONFIRM]" in chunk.text)


def test_real_documents_keep_source_urls():
    assert all(chunk.source_urls for chunk in _real())


def test_metadata_is_complete_and_consistent():
    for chunk in _all():
        assert chunk.filename and chunk.doc_type in {"md", "txt"}
        assert chunk.title and chunk.section
        assert 0 <= chunk.chunk_index < chunk.chunk_count


def test_chunks_respect_the_size_limit():
    limit = DEFAULT_CHUNK_SIZE + DEFAULT_CHUNK_OVERLAP + 5
    assert all(0 < len(chunk.text) <= limit for chunk in _all())
