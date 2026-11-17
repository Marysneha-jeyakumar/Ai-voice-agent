"""Loader behaviour on temporary files: formats, cleaning, overlap, bad input."""

from app.rag.chunking import chunk_document, load_chunks
from app.rag.loader import clean_text, load_documents


def _write(folder, name, content, binary=False):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if binary:
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def test_reads_markdown_and_txt_with_metadata(tmp_path):
    _write(tmp_path, "a.md", "# Alpha\n\n## Facts\n- The sky is blue today.\n")
    _write(
        tmp_path,
        "b.txt",
        "Beta Notes\n\nOpening hours:\nMonday to Friday nine to five.\n",
    )

    result = load_chunks(tmp_path)

    assert {chunk.source_file for chunk in result.chunks} == {"a.md", "b.txt"}
    by_file = {chunk.source_file: chunk for chunk in result.chunks}
    assert by_file["a.md"].title == "Alpha" and by_file["a.md"].section == "Facts"
    assert by_file["b.txt"].title == "Beta Notes"
    assert by_file["b.txt"].section == "Opening hours"
    assert by_file["b.txt"].doc_type == "txt"


def test_empty_binary_and_unsupported_files_are_handled_safely(tmp_path):
    _write(tmp_path, "good.md", "# Good\n\nThis file has enough real text to keep.\n")
    _write(tmp_path, "empty.md", "")
    _write(tmp_path, "blank.txt", "   \n\n  ")
    _write(tmp_path, "binary.txt", b"abc\x00\x01\x02def" * 10, binary=True)
    _write(tmp_path, "scan.pdf", b"%PDF-1.4 not read", binary=True)

    loaded = load_documents(tmp_path)

    assert [doc.filename for doc in loaded.documents] == ["good.md"]
    skipped = {item.path: item.reason for item in loaded.skipped}
    assert set(skipped) == {"empty.md", "blank.txt", "binary.txt"}
    assert "empty" in skipped["empty.md"]
    assert "binary" in skipped["binary.txt"]


def test_missing_folder_does_not_crash(tmp_path):
    loaded = load_documents(tmp_path / "nope")
    assert loaded.documents == [] and loaded.skipped


def test_underscore_and_dot_folders_are_ignored(tmp_path):
    _write(
        tmp_path,
        "_raw_website/page.md",
        "# Raw\n\nUnverified scraped page text here.\n",
    )
    _write(
        tmp_path,
        ".hidden/x.md",
        "# Hidden\n\nHidden folder text that is long enough.\n",
    )
    _write(
        tmp_path,
        "INFORMATION_NEEDED.md",
        "# Todo\n\nChecklist for the owner, not for callers.\n",
    )

    assert load_documents(tmp_path).documents == []


def test_cleaning_removes_noise_but_keeps_meaning():
    raw = (
        "﻿# Title\r\n\r\n<!-- hidden note -->\r\n"
        "Visit [our site](https://example.com) now.​\r\n"
        "![logo](logo.png)\r\n**Bold** text   \r\n\r\n\r\n\r\nEnd"
    )
    text = clean_text(raw, "md")

    assert "hidden note" not in text and "logo" not in text
    assert "Visit our site now." in text
    assert "Bold text" in text and "**" not in text
    assert "\r" not in text and "​" not in text and "\n\n\n" not in text


def test_sinhala_and_tamil_joiners_are_preserved():
    sinhala = "ශ්‍රී"  # contains ZWJ
    assert clean_text(sinhala, "txt") == sinhala


def test_latin1_file_is_read_without_crashing(tmp_path):
    path = tmp_path / "old.txt"
    path.write_bytes(
        "Caf\xe9 opening hours are nine to five every weekday.".encode("latin-1")
    )

    assert load_documents(tmp_path).documents[0].text.startswith("Café")


def test_long_section_is_split_with_overlap(tmp_path):
    sentences = [
        f"Fact number {n} about the company is stated here." for n in range(60)
    ]
    _write(
        tmp_path,
        "long.md",
        "# Long\n\n## Facts\n" + "\n".join(f"- {s}" for s in sentences),
    )

    document = load_documents(tmp_path).documents[0]
    chunks = chunk_document(document, chunk_size=300, chunk_overlap=80)

    assert len(chunks) > 3
    assert all(len(chunk.text) <= 300 + 80 + 5 for chunk in chunks)
    assert [chunk.chunk_index for chunk in chunks] == list(range(len(chunks)))
    assert all(chunk.chunk_count == len(chunks) for chunk in chunks)

    # The start of each chunk repeats the end of the one before it.
    for earlier, later in zip(chunks, chunks[1:], strict=False):
        shared = later.text.split("\n")[0]
        assert shared in earlier.text


def test_overlap_is_not_added_between_faq_answers(tmp_path):
    _write(
        tmp_path,
        "faq.md",
        "# FAQ\n\nQ: First question?\nA: First answer here.\n\nQ: Second question?\nA: Second answer here.\n",
    )

    chunks = load_chunks(tmp_path).chunks

    assert len(chunks) == 2
    assert "First" not in chunks[1].text


def test_mock_detection_by_folder_and_banner(tmp_path):
    _write(
        tmp_path,
        "mock/sample.txt",
        "Sample data inside the mock folder, long enough.\n",
    )
    _write(
        tmp_path,
        "banner.md",
        "# Banner\n\nMOCK DATA: placeholder text that is long enough.\n",
    )
    _write(
        tmp_path, "real.md", "# Real\n\nThis is ordinary verified company text here.\n"
    )

    flags = {
        doc.relative_path: doc.is_mock for doc in load_documents(tmp_path).documents
    }
    assert flags == {"mock/sample.txt": True, "banner.md": True, "real.md": False}
