"""Find, read and clean Markdown and TXT knowledge documents.

Rules:
- Only .md and .txt files are read. Other file types are ignored.
- Folders and files that start with "_" or "." are ignored. This keeps
  knowledge/_raw_website/ (unverified scraped pages) out of the index.
- INFORMATION_NEEDED.md and README.md are ignored (notes for people).
- Empty, binary, oversized or unreadable files are skipped with a reason.
  One bad file never stops the others from loading.
"""

import codecs
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger("taskforce-rag")

SUPPORTED_SUFFIXES = {".md", ".txt"}
IGNORED_FILENAMES = {"INFORMATION_NEEDED.md", "README.md"}
MAX_FILE_BYTES = 1_000_000
MIN_TEXT_CHARS = 20

# Zero-width space, BOM and word joiner only. Never remove U+200C / U+200D:
# Sinhala and Tamil text needs them to render correctly.
INVISIBLE_CHARS = re.compile("[​﻿⁠]")
HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
MD_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
BLANK_RUNS = re.compile(r"\n{3,}")


@dataclass
class Document:
    relative_path: str  # POSIX style, for example "mock/pricing_mock.md".
    filename: str
    doc_type: str  # "md" or "txt"
    text: str  # Clean text.
    is_mock: bool


@dataclass
class SkippedFile:
    path: str
    reason: str


@dataclass
class LoadedDocuments:
    documents: list[Document] = field(default_factory=list)
    skipped: list[SkippedFile] = field(default_factory=list)


def discover_files(knowledge_dir: Path) -> list[Path]:
    """Supported files under knowledge_dir, in a stable order."""

    files = []

    for path in sorted(knowledge_dir.rglob("*")):
        if not path.is_file():
            continue

        relative = path.relative_to(knowledge_dir)

        if any(part.startswith(("_", ".")) for part in relative.parts):
            continue
        if path.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        if path.name in IGNORED_FILENAMES:
            continue

        files.append(path)

    return files


def read_text(path: Path) -> str:
    """Read a text file safely. Raises ValueError with a readable reason."""

    size = path.stat().st_size
    if size == 0:
        raise ValueError("file is empty")
    if size > MAX_FILE_BYTES:
        raise ValueError(f"file is larger than {MAX_FILE_BYTES} bytes")

    raw = path.read_bytes()

    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16")

    if b"\x00" in raw:
        raise ValueError("file looks binary")

    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass

    try:
        text = raw.decode("cp1252")
    except UnicodeDecodeError as error:
        raise ValueError("file encoding is not readable") from error

    logger.warning("%s is not UTF-8; read it as Windows-1252", path.name)
    return text


def clean_text(text: str, doc_type: str) -> str:
    """Normalise text for retrieval without changing its meaning."""

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = unicodedata.normalize("NFC", text)
    text = INVISIBLE_CHARS.sub("", text)
    text = HTML_COMMENT.sub("", text)

    if doc_type == "md":
        text = MD_IMAGE.sub("", text)
        text = MD_LINK.sub(r"\1", text)
        text = text.replace("**", "")

    text = text.replace("\t", "    ")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = BLANK_RUNS.sub("\n\n", text)

    return text.strip()


def is_mock_document(relative_path: str, text: str) -> bool:
    parts = relative_path.lower().split("/")
    return "mock" in parts[:-1] or "MOCK DATA" in text[:300]


def load_documents(knowledge_dir: Path, include_mock: bool = True) -> LoadedDocuments:
    result = LoadedDocuments()

    if not knowledge_dir.is_dir():
        result.skipped.append(SkippedFile(str(knowledge_dir), "folder does not exist"))
        return result

    for path in discover_files(knowledge_dir):
        relative_path = path.relative_to(knowledge_dir).as_posix()

        try:
            doc_type = path.suffix.lower().lstrip(".")
            text = clean_text(read_text(path), doc_type)

            if len(text) < MIN_TEXT_CHARS:
                raise ValueError("no usable text after cleaning")

            is_mock = is_mock_document(relative_path, text)

            if is_mock and not include_mock:
                result.skipped.append(
                    SkippedFile(relative_path, "mock data is switched off")
                )
                continue

            result.documents.append(
                Document(
                    relative_path=relative_path,
                    filename=path.name,
                    doc_type=doc_type,
                    text=text,
                    is_mock=is_mock,
                )
            )

        except (OSError, ValueError) as error:
            logger.warning("Skipping %s: %s", relative_path, error)
            result.skipped.append(SkippedFile(relative_path, str(error)))

    return result
