"""ChromaDB-backed knowledge base using local multilingual-e5 embeddings.

How the index stays current:
- Chunk IDs come from the chunk text (see chunking.make_chunk_id).
- ingest() compares the chunks on disk with the chunks already in ChromaDB:
    new ID        -> embed and add
    ID is gone    -> delete
    same ID       -> keep the stored embedding (metadata is refreshed if it changed)
- Unchanged text is never embedded again, and a search never touches the index.
- A full rebuild happens only when forced, or when the embedding model changes.
"""

import contextlib
import json
import logging
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path

import chromadb
from chromadb.api import ClientAPI
from chromadb.api.models.Collection import Collection
from chromadb.api.shared_system_client import SharedSystemClient
from chromadb.config import Settings as ChromaSettings
from sentence_transformers import SentenceTransformer

from app.config import Settings
from app.rag.chunking import Chunk, load_chunks

logger = logging.getLogger("taskforce-rag")

STATE_FILE = "index_state.json"

# Bump when the stored metadata layout or ID scheme changes.
SCHEMA_VERSION = 2

# multilingual-e5 was trained with these prefixes. Without them quality drops.
PASSAGE_PREFIX = "passage: "
QUERY_PREFIX = "query: "


@dataclass
class SearchResult:
    text: str
    score: float  # Cosine similarity, higher is better.
    source_file: str
    filename: str
    title: str
    section: str
    doc_type: str
    chunk_index: int
    chunk_count: int
    unverified: bool
    is_mock: bool
    source_urls: list[str]


def chunk_metadata(chunk: Chunk) -> dict:
    return {
        "source_file": chunk.source_file,
        "filename": chunk.filename,
        "doc_type": chunk.doc_type,
        "title": chunk.title,
        "section": chunk.section,
        "chunk_index": chunk.chunk_index,
        "chunk_count": chunk.chunk_count,
        "unverified": chunk.unverified,
        "is_mock": chunk.is_mock,
        "source_urls": " ".join(chunk.source_urls),
    }


class KnowledgeBase:
    def __init__(
        self, settings: Settings, embedder: SentenceTransformer | None = None
    ) -> None:
        """`embedder` is for tests only: any object with a SentenceTransformer-style
        encode(). Normally the real model is loaded on first use."""

        self.settings = settings
        self._model = embedder
        self._lock = threading.Lock()

        settings.chroma_dir.mkdir(parents=True, exist_ok=True)
        self._client = self._open_client()

        # Changes whenever the index on disk is rewritten. ChromaDB keeps its vector
        # index in memory, so a process that did not write the change (for example
        # the API while scripts/ingest_knowledge.py runs) must reopen the database.
        self._loaded_generation = self._read_state().get("generation")

    def _open_client(self) -> ClientAPI:
        return chromadb.PersistentClient(
            path=str(self.settings.chroma_dir),
            settings=ChromaSettings(anonymized_telemetry=False),
        )

    def _reload_client(self) -> None:
        SharedSystemClient.clear_system_cache()
        self._client = self._open_client()
        self._loaded_generation = self._read_state().get("generation")
        logger.info("Reopened the knowledge index")

    def _reload_if_index_changed(self) -> None:
        if self._read_state().get("generation") != self._loaded_generation:
            self._reload_client()

    # ---- embeddings -------------------------------------------------

    @property
    def model(self) -> SentenceTransformer:
        """Load the embedding model from the local cache; download only once."""

        if self._model is None:
            name = self.settings.embedding_model
            try:
                self._model = SentenceTransformer(
                    name, device="cpu", local_files_only=True
                )
                logger.info("Loaded embedding model %s from local cache", name)
            except Exception:
                logger.info("Downloading embedding model %s (first run only)", name)
                self._model = SentenceTransformer(name, device="cpu")
        return self._model

    def _embed(self, texts: list[str], prefix: str) -> list[list[float]]:
        vectors = self.model.encode(
            [f"{prefix}{text}" for text in texts],
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return vectors.tolist()

    # ---- index state --------------------------------------------------

    def _state_path(self) -> Path:
        return self.settings.chroma_dir / STATE_FILE

    def _read_state(self) -> dict:
        try:
            return json.loads(self._state_path().read_text())
        except (OSError, ValueError):
            return {}

    def _write_state(self, new_generation: bool) -> None:
        generation = self._read_state().get("generation")
        if new_generation or generation is None:
            generation = uuid.uuid4().hex

        self._state_path().write_text(
            json.dumps(
                {
                    "schema": SCHEMA_VERSION,
                    "embedding_model": self.settings.embedding_model,
                    "generation": generation,
                }
            )
        )
        self._loaded_generation = generation  # This process made the change.

    def _get_collection(self) -> Collection | None:
        try:
            return self._client.get_collection(self.settings.chroma_collection)
        except Exception:
            return None

    def _collection_count(self) -> int:
        collection = self._get_collection()
        return collection.count() if collection else 0

    # ---- indexing ---------------------------------------------------

    def ingest(self, force: bool = False, dry_run: bool = False) -> dict:
        """Bring the index in line with the knowledge files.

        With dry_run=True nothing is written and the embedding model is not even
        loaded: the report only says what a real run would do.
        """

        loaded = load_chunks(
            self.settings.knowledge_dir,
            include_mock=self.settings.include_mock_knowledge,
            chunk_size=self.settings.chunk_size,
            chunk_overlap=self.settings.chunk_overlap,
        )
        chunks = loaded.chunks

        chunks_per_file: dict[str, int] = {}
        for chunk in chunks:
            chunks_per_file[chunk.source_file] = (
                chunks_per_file.get(chunk.source_file, 0) + 1
            )

        report = {
            "dry_run": dry_run,
            "documents": {
                "loaded": len(loaded.document_paths),
                "skipped": len(loaded.skipped),
            },
            "per_file": [
                {"path": path, "chunks": chunks_per_file.get(path, 0)}
                for path in loaded.document_paths
            ],
            "skipped": [{"path": i.path, "reason": i.reason} for i in loaded.skipped],
            "duplicates": loaded.duplicates,
        }

        if not chunks:
            # Keep any existing index rather than wiping it with nothing.
            logger.warning("No usable knowledge documents were found")
            return {"status": "no_documents", "chunks": 0, **report}

        with self._lock:
            state = self._read_state()
            collection = self._get_collection()

            rebuild = (
                force
                or collection is None
                or state.get("schema") != SCHEMA_VERSION
                or state.get("embedding_model") != self.settings.embedding_model
            )

            if rebuild or collection is None:
                existing: dict[str, dict] = {}
            else:
                stored = collection.get(include=["metadatas"])
                existing = dict(zip(stored["ids"], stored["metadatas"], strict=True))

            wanted = {chunk.id: chunk_metadata(chunk) for chunk in chunks}
            to_add = [chunk for chunk in chunks if chunk.id not in existing]
            to_remove = [chunk_id for chunk_id in existing if chunk_id not in wanted]
            to_refresh = [
                chunk_id
                for chunk_id, meta in wanted.items()
                if chunk_id in existing and existing[chunk_id] != meta
            ]
            changed = bool(to_add or to_remove or to_refresh)

            if not dry_run:
                collection = self._apply(
                    collection, rebuild, wanted, to_add, to_remove, to_refresh
                )
                self._write_state(new_generation=changed or rebuild)

        if dry_run:
            status = (
                "would_rebuild"
                if rebuild
                else "would_update"
                if changed
                else "up_to_date"
            )
        else:
            status = "rebuilt" if rebuild else "updated" if changed else "up_to_date"
            if changed or rebuild:
                logger.info(
                    "Knowledge index %s: +%d -%d ~%d",
                    status,
                    len(to_add),
                    len(to_remove),
                    len(to_refresh),
                )

        return {
            "status": status,
            "chunks": len(chunks),
            "added": len(to_add),
            "removed": len(to_remove),
            "metadata_updated": len(to_refresh),
            "unchanged": len(chunks) - len(to_add),
            **report,
        }

    def _apply(
        self,
        collection: Collection | None,
        rebuild: bool,
        wanted: dict[str, dict],
        to_add: list[Chunk],
        to_remove: list[str],
        to_refresh: list[str],
    ) -> Collection:
        """Write the planned changes to ChromaDB."""

        if rebuild:
            with contextlib.suppress(Exception):  # Nothing to delete on first run.
                self._client.delete_collection(self.settings.chroma_collection)
            collection = self._client.create_collection(
                self.settings.chroma_collection,
                metadata={"hnsw:space": "cosine"},
            )

        if to_remove:
            collection.delete(ids=to_remove)

        if to_add:
            collection.add(
                ids=[chunk.id for chunk in to_add],
                documents=[chunk.text for chunk in to_add],
                embeddings=self._embed(
                    [chunk.embed_text for chunk in to_add], PASSAGE_PREFIX
                ),
                metadatas=[wanted[chunk.id] for chunk in to_add],
            )

        if to_refresh:
            # Same text, new position or label: no new embedding needed.
            collection.update(ids=to_refresh, metadatas=[wanted[i] for i in to_refresh])

        return collection

    def is_index_usable(self) -> bool:
        """True if the stored index was built with the current model and format.

        Searching an index made by a different model would return nonsense.
        """

        state = self._read_state()
        return (
            self._get_collection() is not None
            and state.get("schema") == SCHEMA_VERSION
            and state.get("embedding_model") == self.settings.embedding_model
        )

    # ---- retrieval --------------------------------------------------

    def search(self, query: str, top_k: int | None = None) -> list[SearchResult]:
        query = query.strip()
        if not query:
            return []

        self._reload_if_index_changed()

        if not self.is_index_usable():
            logger.warning(
                "Knowledge index is missing or built with another model. "
                "Run scripts/ingest_knowledge.py"
            )
            return []

        embedding = self._embed([query], QUERY_PREFIX)
        count = top_k or self.settings.rag_top_k

        try:
            return self._search_once(embedding, count)
        except Exception:
            # Most likely the index was rewritten while this query ran.
            logger.warning("Search failed; reopening the index to retry", exc_info=True)
            self._reload_client()
            return self._search_once(embedding, count)

    def _search_once(
        self, embedding: list[list[float]], count: int
    ) -> list[SearchResult]:
        collection = self._get_collection()
        if collection is None:
            return []

        response = collection.query(
            query_embeddings=embedding,
            n_results=count,
            include=["documents", "metadatas", "distances"],
        )

        results: list[SearchResult] = []

        for text, meta, distance in zip(
            response["documents"][0],
            response["metadatas"][0],
            response["distances"][0],
            strict=True,
        ):
            if meta is None:
                raise RuntimeError("index is out of date with the database on disk")

            score = 1.0 - distance  # Cosine distance -> similarity.
            if score < self.settings.rag_min_score:
                continue

            results.append(
                SearchResult(
                    text=text,
                    score=round(score, 4),
                    source_file=meta["source_file"],
                    filename=meta.get("filename", meta["source_file"]),
                    title=meta.get("title", ""),
                    section=meta["section"],
                    doc_type=meta.get("doc_type", ""),
                    chunk_index=int(meta.get("chunk_index", 0)),
                    chunk_count=int(meta.get("chunk_count", 1)),
                    unverified=bool(meta["unverified"]),
                    is_mock=bool(meta.get("is_mock", False)),
                    source_urls=meta["source_urls"].split(),
                )
            )

        return results

    def stats(self) -> dict:
        return {
            "embedding_model": self.settings.embedding_model,
            "chunks": self._collection_count(),
            "knowledge_dir": str(self.settings.knowledge_dir),
        }
