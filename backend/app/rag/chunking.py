"""Split loaded documents into overlapping, metadata-rich retrieval chunks."""

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from app.rag.loader import Document, SkippedFile, load_documents

# Developer-only sections. They are never indexed.
EXCLUDED_HEADINGS = (
    "Part B",
    "Gaps between",
    "Known source problem",
    "Not stated on the website",  # Gap lists for reviewers; they match everything.
    "Sources",
)

# Reviewer notes at the top of a file that mean nothing to a caller.
EXCLUDED_LINE_PREFIXES = (
    "Status:",
    "Tag legend:",
    "Part A =",
    "This file has two separate parts",
)

DEFAULT_CHUNK_SIZE = 900
DEFAULT_CHUNK_OVERLAP = 120

URL_PATTERN = re.compile(r"https?://[^\s)]+")
# A TXT heading is a short line that ends with a colon and nothing after it.
TXT_HEADING = re.compile(r"^[^\s.!?][^.!?]{1,60}:$")


@dataclass
class Chunk:
    id: str
    text: str  # What Claude reads.
    embed_text: str  # What is embedded (adds document and section context).
    source_file: str  # Path relative to knowledge/, for example "faq.md".
    filename: str
    doc_type: str
    title: str
    section: str
    chunk_index: int = 0
    chunk_count: int = 1
    unverified: bool = False
    is_mock: bool = False
    source_urls: list[str] = field(default_factory=list)


@dataclass
class LoadResult:
    chunks: list[Chunk]
    skipped: list[SkippedFile]
    duplicates: list[dict] = field(default_factory=list)
    document_paths: list[str] = field(default_factory=list)


def make_chunk_id(relative_path: str, embed_text: str) -> str:
    """ID from the file and the text itself.

    An unchanged chunk keeps its ID even when other chunks are added or removed
    before it, so the vector database only re-embeds text that really changed.
    """

    digest = hashlib.sha256(embed_text.encode("utf-8")).hexdigest()[:16]
    return f"{relative_path}:{digest}"


# ---- splitting a document into sections ----------------------------------


def _is_heading(line: str, doc_type: str) -> str | None:
    if doc_type == "md" and line.startswith("## "):
        return line[3:].strip()
    if doc_type == "txt" and TXT_HEADING.match(line.strip()):
        return line.strip().removesuffix(":")
    return None


def split_sections(
    document: Document,
) -> tuple[str, list[tuple[str, list[str]]], list[str]]:
    """Return (title, [(section heading, lines)], source_urls)."""

    title = ""
    sections: list[tuple[str, list[str]]] = [("Overview", [])]
    urls: list[str] = []
    skipping = False
    in_sources = False

    for line in document.text.splitlines():
        if document.doc_type == "md" and line.startswith("# ") and not title:
            title = line[2:].strip()
            continue

        if (
            document.doc_type == "txt"
            and not title
            and line.strip()
            and len(line) <= 80
        ):
            title = line.strip()
            continue

        heading = _is_heading(line, document.doc_type)
        if heading is not None:
            in_sources = heading.startswith("Sources")
            skipping = heading.startswith(EXCLUDED_HEADINGS)
            if not skipping:
                sections.append((heading, []))
            continue

        if in_sources:
            urls.extend(URL_PATTERN.findall(line))

        if skipping or line.startswith(EXCLUDED_LINE_PREFIXES):
            continue

        sections[-1][1].append(line)

    return (
        title or Path(document.filename).stem.replace("_", " ").title(),
        sections,
        urls,
    )


# ---- packing text into chunks ---------------------------------------------


def _blocks(lines: list[str]) -> list[str]:
    """Group lines into blocks separated by blank lines."""

    blocks: list[str] = []
    current: list[str] = []

    for line in lines:
        if line.strip():
            current.append(line)
        elif current:
            blocks.append("\n".join(current))
            current = []

    if current:
        blocks.append("\n".join(current))

    return blocks


def _split_long_line(line: str, size: int) -> list[str]:
    """Split one very long line on word boundaries."""

    pieces: list[str] = []
    current = ""

    for word in line.split(" "):
        if current and len(current) + len(word) + 1 > size:
            pieces.append(current)
            current = word
        else:
            current = f"{current} {word}" if current else word

    if current:
        pieces.append(current)

    return pieces


def _pack(blocks: list[str], size: int) -> list[str]:
    """Pack blocks into pieces of at most `size` characters.

    Each FAQ question ("Q: ...") always starts a new piece so one chunk holds
    one question and its answer.
    """

    packed: list[str] = []
    current = ""

    def flush() -> None:
        nonlocal current
        if current:
            packed.append(current)
            current = ""

    for block in blocks:
        if block.startswith("Q:") or len(current) + len(block) + 2 > size:
            flush()

        if len(block) <= size:
            current = f"{current}\n\n{block}" if current else block
            continue

        # An oversized block (long bullet list or paragraph) is split by line.
        for line in block.splitlines():
            for piece in _split_long_line(line, size):
                if current and len(current) + len(piece) + 1 > size:
                    flush()
                current = f"{current}\n{piece}" if current else piece

    flush()
    return packed


def _overlap_tail(previous: str, overlap: int) -> str:
    """Last `overlap` characters of `previous`, starting at a word boundary."""

    if overlap <= 0 or len(previous) <= overlap:
        return previous if overlap > 0 else ""

    tail = previous[-overlap:]
    boundary = re.search(r"\s", tail)

    return tail[boundary.end() :].strip() if boundary else tail.strip()


def chunk_document(
    document: Document,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> list[Chunk]:
    title, sections, urls = split_sections(document)
    chunks: list[Chunk] = []

    for heading, lines in sections:
        previous = ""

        for piece in _pack(_blocks(lines), chunk_size):
            body = piece.strip()
            if not body:
                continue

            # Overlap only joins continuing text. A FAQ answer stands alone.
            if previous and not body.startswith("Q:"):
                tail = _overlap_tail(previous, chunk_overlap)
                if tail:
                    body = f"{tail}\n{body}"

            previous = piece
            embed_text = f"{title} - {heading}\n{body}"
            chunks.append(
                Chunk(
                    id=make_chunk_id(document.relative_path, embed_text),
                    text=body,
                    embed_text=embed_text,
                    source_file=document.relative_path,
                    filename=document.filename,
                    doc_type=document.doc_type,
                    title=title,
                    section=heading,
                    unverified="[CONFIRM]" in body,
                    is_mock=document.is_mock,
                    source_urls=urls,
                )
            )

    for index, chunk in enumerate(chunks):
        chunk.chunk_index = index
        chunk.chunk_count = len(chunks)

    return chunks


def load_chunks(
    knowledge_dir: Path,
    include_mock: bool = True,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> LoadResult:
    loaded = load_documents(knowledge_dir, include_mock=include_mock)
    chunks: list[Chunk] = []
    duplicates: list[dict] = []
    seen: dict[str, Chunk] = {}

    for document in loaded.documents:
        for chunk in chunk_document(document, chunk_size, chunk_overlap):
            # The same text in two places is stored once.
            key = " ".join(chunk.text.lower().split())

            if key in seen:
                duplicates.append(
                    {
                        "path": chunk.source_file,
                        "section": chunk.section,
                        "duplicate_of": seen[key].source_file,
                    }
                )
                continue

            seen[key] = chunk
            chunks.append(chunk)

    # Renumber positions per file now that duplicates are gone.
    per_file: dict[str, list[Chunk]] = {}
    for chunk in chunks:
        per_file.setdefault(chunk.source_file, []).append(chunk)

    for file_chunks in per_file.values():
        for index, chunk in enumerate(file_chunks):
            chunk.chunk_index = index
            chunk.chunk_count = len(file_chunks)

    return LoadResult(
        chunks=chunks,
        skipped=loaded.skipped,
        duplicates=duplicates,
        document_paths=[doc.relative_path for doc in loaded.documents],
    )
