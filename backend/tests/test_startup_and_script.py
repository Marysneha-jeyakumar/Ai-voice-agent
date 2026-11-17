"""Backend startup behaviour and the ingestion command."""

import os
import subprocess
import sys
from pathlib import Path

import main
import pytest
from app.config import Settings
from app.rag.service import KnowledgeBase
from fakes import FakeEmbedder
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = PROJECT_ROOT / "scripts" / "ingest_knowledge.py"


@pytest.fixture
def knowledge(tmp_path):
    folder = tmp_path / "knowledge"
    folder.mkdir()
    (folder / "alpha.md").write_text(
        "# Alpha\n\n## Hours\n- The office opens at nine every weekday morning.\n",
        encoding="utf-8",
    )
    return folder


def start_app(monkeypatch, tmp_path, knowledge, auto_ingest):
    settings = Settings(
        knowledge_dir=knowledge,
        chroma_dir=tmp_path / "chroma",
        auto_ingest_on_startup=auto_ingest,
    )
    embedder = FakeEmbedder()
    monkeypatch.setattr(main, "settings", settings)
    monkeypatch.setattr(
        main, "KnowledgeBase", lambda s: KnowledgeBase(s, embedder=embedder)
    )
    return embedder


def test_auto_ingest_is_off_by_default():
    assert Settings().auto_ingest_on_startup is False


def test_startup_does_not_ingest_by_default(monkeypatch, tmp_path, knowledge, caplog):
    embedder = start_app(monkeypatch, tmp_path, knowledge, auto_ingest=False)

    with TestClient(main.app) as client:
        assert client.get("/health").status_code == 200
        assert main.app.state.knowledge_base.stats()["chunks"] == 0
        body = client.post("/api/knowledge/search", json={"question": "office hours"})

    assert embedder.texts == []
    assert body.json()["results"] == []
    assert "scripts/ingest_knowledge.py" in caplog.text


def test_startup_ingests_when_enabled_by_configuration(
    monkeypatch, tmp_path, knowledge
):
    embedder = start_app(monkeypatch, tmp_path, knowledge, auto_ingest=True)

    with TestClient(main.app) as client:
        assert main.app.state.knowledge_base.stats()["chunks"] == 1
        results = client.post(
            "/api/knowledge/search", json={"question": "office opens nine"}
        ).json()["results"]

    assert results[0]["source"] == "alpha.md"
    assert any(text.startswith("passage: ") for text in embedder.texts)


def test_startup_uses_an_existing_index_without_ingesting(
    monkeypatch, tmp_path, knowledge
):
    settings = Settings(knowledge_dir=knowledge, chroma_dir=tmp_path / "chroma")
    KnowledgeBase(settings, embedder=FakeEmbedder()).ingest()
    embedder = start_app(monkeypatch, tmp_path, knowledge, auto_ingest=False)

    with TestClient(main.app) as client:
        results = client.post(
            "/api/knowledge/search", json={"question": "office opens nine"}
        ).json()["results"]

    assert results[0]["source"] == "alpha.md"
    assert not [t for t in embedder.texts if t.startswith("passage: ")]


def run_script(knowledge, chroma, *args):
    env = {
        **os.environ,
        "KNOWLEDGE_DIR": str(knowledge),
        "CHROMA_DIR": str(chroma),
        "PYTHONIOENCODING": "utf-8",
    }
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=PROJECT_ROOT,
        timeout=300,
    )


def test_script_dry_run_reports_documents_and_chunks(tmp_path, knowledge):
    result = run_script(knowledge, tmp_path / "chroma", "--dry-run")

    assert result.returncode == 0, result.stderr
    assert "dry run (nothing is written)" in result.stdout
    assert "Documents: 1 found, 1 processed, 0 skipped" in result.stdout
    assert "alpha.md" in result.stdout and "1 chunks" in result.stdout
    assert "would be rebuilt" in result.stdout
    assert not (tmp_path / "chroma" / "index_state.json").exists()


def test_script_exits_with_an_error_when_there_are_no_documents(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()

    result = run_script(empty, tmp_path / "chroma")

    assert result.returncode == 1
    assert "No usable documents found" in result.stdout
