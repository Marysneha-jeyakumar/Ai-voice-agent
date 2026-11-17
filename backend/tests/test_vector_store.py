"""Vector store behaviour with a fake embedder (no model download).

See fakes.py for the fake embedder.
"""

import pytest
from app.config import Settings
from app.rag.service import KnowledgeBase
from fakes import FakeEmbedder


@pytest.fixture
def env(tmp_path):
    knowledge = tmp_path / "knowledge"
    knowledge.mkdir()
    (knowledge / "alpha.md").write_text(
        "# Alpha\n\n## Hours\n- The office opens at nine every weekday morning.\n\n"
        "## Parking\n- Free parking is available behind the building for visitors.\n",
        encoding="utf-8",
    )
    (knowledge / "beta.txt").write_text(
        "Beta Notes\n\nLanguages:\nThe assistant speaks English, Sinhala and Tamil.\n",
        encoding="utf-8",
    )

    def make(embedder=None, **overrides):
        settings = Settings(
            knowledge_dir=knowledge,
            chroma_dir=tmp_path / "chroma",
            chunk_size=400,
            chunk_overlap=60,
            **overrides,
        )
        embedder = embedder or FakeEmbedder()
        return KnowledgeBase(settings, embedder=embedder), embedder

    return knowledge, make


def passages(embedder):
    return [t for t in embedder.texts if t.startswith("passage: ")]


def test_first_ingest_embeds_every_chunk_with_the_passage_prefix(env):
    _, make = env
    kb, embedder = make()

    report = kb.ingest()

    assert report["status"] == "rebuilt"
    assert report["added"] == report["chunks"] == len(embedder.texts) == 3
    assert all(text.startswith("passage: ") for text in embedder.texts)


def test_search_uses_the_query_prefix_and_returns_metadata(env):
    _, make = env
    kb, embedder = make()
    kb.ingest()
    before = len(embedder.texts)

    results = kb.search("office opens nine weekday morning")

    assert embedder.texts[before:] == ["query: office opens nine weekday morning"]
    assert results[0].source_file == "alpha.md"
    assert results[0].section == "Hours"


def test_search_never_re_embeds_documents(env):
    _, make = env
    kb, embedder = make()
    kb.ingest()
    count = len(passages(embedder))

    for _ in range(5):
        kb.search("parking")

    assert len(passages(embedder)) == count


def test_unchanged_files_are_not_embedded_again(env):
    _, make = env
    kb, embedder = make()
    kb.ingest()
    embedded = len(embedder.texts)

    report = kb.ingest()

    assert report["status"] == "up_to_date"
    assert report["added"] == report["removed"] == 0
    assert len(embedder.texts) == embedded


def test_index_survives_a_restart_without_re_embedding(env):
    _, make = env
    first, _ = make()
    first.ingest()

    second, embedder = make()
    report = second.ingest()

    assert report["status"] == "up_to_date"
    assert embedder.texts == []
    assert second.search("languages spoken")[0].source_file == "beta.txt"


def test_editing_a_file_embeds_only_the_changed_chunk(env):
    knowledge, make = env
    kb, embedder = make()
    kb.ingest()
    before = len(embedder.texts)

    path = knowledge / "alpha.md"
    path.write_text(
        path.read_text(encoding="utf-8").replace("nine", "eight"), encoding="utf-8"
    )
    report = kb.ingest()

    assert report["status"] == "updated"
    assert report["added"] == 1 and report["removed"] == 1
    assert len(embedder.texts) - before == 1
    assert "eight" in kb.search("office opens")[0].text
    assert kb.stats()["chunks"] == 3


def test_adding_a_file_only_embeds_the_new_file(env):
    knowledge, make = env
    kb, embedder = make()
    kb.ingest()
    before = len(embedder.texts)

    (knowledge / "gamma.md").write_text(
        "# Gamma\n\n## Refunds\n- Refunds are handled within seven days of the request.\n",
        encoding="utf-8",
    )
    report = kb.ingest()

    assert report["added"] == 1 and report["removed"] == 0
    assert len(embedder.texts) - before == 1
    assert kb.stats()["chunks"] == 4


def test_deleting_a_file_removes_its_chunks(env):
    knowledge, make = env
    kb, embedder = make()
    kb.ingest()
    before = len(embedder.texts)

    (knowledge / "beta.txt").unlink()
    report = kb.ingest()

    assert report["removed"] == 1 and report["added"] == 0
    assert len(embedder.texts) == before
    assert {r.source_file for r in kb.search("languages", top_k=10)} == {"alpha.md"}


def test_inserting_a_section_does_not_re_embed_the_others(env):
    knowledge, make = env
    kb, embedder = make()
    kb.ingest()
    before = len(embedder.texts)

    path = knowledge / "alpha.md"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "## Parking",
            "## Phones\n- Call the front desk on extension twelve.\n\n## Parking",
        ),
        encoding="utf-8",
    )
    report = kb.ingest()

    assert report["added"] == 1 and report["removed"] == 0
    assert report["metadata_updated"] >= 1  # later chunks moved down one place
    assert len(embedder.texts) - before == 1


def test_duplicate_text_in_two_files_is_stored_once(env):
    knowledge, make = env
    (knowledge / "copy.txt").write_text(
        "Copy\n\nHours:\n- The office opens at nine every weekday morning.\n",
        encoding="utf-8",
    )
    kb, _ = make()

    report = kb.ingest()

    assert len(report["duplicates"]) == 1
    assert report["duplicates"][0]["path"] == "copy.txt"
    assert report["duplicates"][0]["duplicate_of"] == "alpha.md"
    assert report["chunks"] == 3


def test_force_rebuilds_everything(env):
    _, make = env
    kb, embedder = make()
    kb.ingest()
    before = len(embedder.texts)

    report = kb.ingest(force=True)

    assert report["status"] == "rebuilt"
    assert len(embedder.texts) - before == 3


def test_changing_the_embedding_model_rebuilds_the_index(env):
    _, make = env
    kb, _ = make()
    kb.ingest()

    other, embedder = make(embedding_model="intfloat/another-model")
    report = other.ingest()

    assert report["status"] == "rebuilt"
    assert len(embedder.texts) == 3


def test_empty_knowledge_folder_keeps_the_existing_index(env):
    knowledge, make = env
    kb, _ = make()
    kb.ingest()

    for path in knowledge.iterdir():
        path.unlink()
    report = kb.ingest()

    assert report["status"] == "no_documents"
    assert kb.stats()["chunks"] == 3


def test_search_before_any_ingest_returns_nothing(env):
    _, make = env
    kb, _ = make()

    assert kb.search("anything") == []


def test_dry_run_changes_nothing_and_loads_no_model(env):
    knowledge, make = env
    kb, embedder = make()

    fresh = kb.ingest(dry_run=True)

    assert fresh["status"] == "would_rebuild" and fresh["added"] == 3
    assert fresh["dry_run"] is True
    assert embedder.texts == []
    assert kb.stats()["chunks"] == 0 and kb.search("hours") == []

    kb.ingest()
    embedded = len(embedder.texts)
    assert kb.ingest(dry_run=True)["status"] == "up_to_date"

    path = knowledge / "alpha.md"
    path.write_text(
        path.read_text(encoding="utf-8").replace("nine", "eight"), encoding="utf-8"
    )
    plan = kb.ingest(dry_run=True)

    assert plan["status"] == "would_update"
    assert plan["added"] == 1 and plan["removed"] == 1
    assert len(embedder.texts) == embedded  # Nothing was embedded or written.
    assert "nine" in kb.search("office opens")[0].text


def test_dry_run_prediction_matches_the_real_run(env):
    knowledge, make = env
    kb, _ = make()
    kb.ingest()
    (knowledge / "gamma.md").write_text(
        "# Gamma\n\n## Refunds\n- Refunds are handled within seven days of the request.\n",
        encoding="utf-8",
    )
    (knowledge / "beta.txt").unlink()

    plan = kb.ingest(dry_run=True)
    actual = kb.ingest()

    for key in ("added", "removed", "metadata_updated", "unchanged", "chunks"):
        assert plan[key] == actual[key]


def test_report_lists_documents_and_chunks_per_file(env):
    knowledge, make = env
    (knowledge / "empty.md").write_text("", encoding="utf-8")
    kb, _ = make()

    report = kb.ingest()

    assert report["documents"] == {"loaded": 2, "skipped": 1}
    assert {item["path"]: item["chunks"] for item in report["per_file"]} == {
        "alpha.md": 2,
        "beta.txt": 1,
    }
    assert report["skipped"][0]["path"] == "empty.md"


def test_search_ignores_an_index_built_by_another_model(env):
    _, make = env
    old, _ = make()
    old.ingest()

    other, embedder = make(embedding_model="intfloat/another-model")

    assert other.is_index_usable() is False
    assert other.search("office hours") == []
    assert embedder.texts == []  # Not even the question was embedded.


def test_a_process_that_did_not_write_the_index_reloads_it_after_a_change(
    env, monkeypatch
):
    knowledge, make = env
    writer, _ = make()
    writer.ingest()
    reader, _ = make()  # Stands in for the API process.
    reloads = []
    original = reader._reload_client
    monkeypatch.setattr(
        reader, "_reload_client", lambda: (reloads.append(1), original())[1]
    )

    reader.search("parking")
    assert reloads == []  # Nothing changed yet.

    path = knowledge / "alpha.md"
    path.write_text(
        path.read_text(encoding="utf-8").replace("nine", "eight"), encoding="utf-8"
    )
    writer.ingest()

    assert "eight" in reader.search("office opens eight weekday")[0].text
    assert reloads == [1]

    reader.search("parking")
    assert reloads == [1]  # Only reloads when the index changes again.


def test_an_unchanged_ingest_does_not_trigger_reloads(env):
    _, make = env
    writer, _ = make()
    writer.ingest()
    generation = writer._read_state()["generation"]

    writer.ingest()

    assert writer._read_state()["generation"] == generation


def test_search_retries_once_if_the_index_was_rewritten_during_the_query(
    env, monkeypatch
):
    _, make = env
    kb, _ = make()
    kb.ingest()
    real = kb._search_once
    calls = []

    def flaky(embedding, count):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("index is out of date with the database on disk")
        return real(embedding, count)

    monkeypatch.setattr(kb, "_search_once", flaky)

    assert kb.search("parking")[0].source_file == "alpha.md"
    assert len(calls) == 2
