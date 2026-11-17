"""Build or refresh the ChromaDB knowledge index.

Run from the project root:

    uv run --project backend python scripts/ingest_knowledge.py
    uv run --project backend python scripts/ingest_knowledge.py --dry-run
    uv run --project backend python scripts/ingest_knowledge.py --force

It reads every .md and .txt file in knowledge/ (folders starting with "_", such
as knowledge/_raw_website/, are ignored), splits them into chunks, embeds them
with multilingual-e5-small and stores them in ChromaDB. Re-running is safe:
only chunks whose text changed are embedded again.

Exit code: 0 on success, 1 if no usable documents were found.
"""

import argparse
import logging
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.config import settings  # noqa: E402
from app.rag.service import KnowledgeBase  # noqa: E402

RESULT_TEXT = {
    "up_to_date": "Index is up to date. Nothing to do.",
    "updated": "Index updated.",
    "rebuilt": "Index rebuilt from scratch.",
    "would_update": "Dry run: the index would be updated.",
    "would_rebuild": "Dry run: the index would be rebuilt from scratch.",
    "no_documents": "No usable documents found. The existing index was left alone.",
}


def print_summary(result: dict) -> None:
    documents = result["documents"]
    total_documents = documents["loaded"] + documents["skipped"]

    print()
    print(
        f"Mode:      {'dry run (nothing is written)' if result['dry_run'] else 'ingest'}"
    )
    print(f"Knowledge: {settings.knowledge_dir}")
    print(f"Index:     {settings.chroma_dir}")
    print()
    print(
        f"Documents: {total_documents} found, "
        f"{documents['loaded']} processed, {documents['skipped']} skipped"
    )

    for item in result["per_file"]:
        print(f"  {item['path']:<45} {item['chunks']:>3} chunks")

    for item in result["skipped"]:
        print(f"  SKIPPED {item['path']}: {item['reason']}")

    for item in result["duplicates"]:
        print(
            f"  DUPLICATE {item['path']} ({item['section']}) "
            f"matches {item['duplicate_of']}; stored once"
        )

    if result["status"] != "no_documents":
        print()
        print(f"Chunks:    {result['chunks']} in total")
        print(
            f"           {result['added']} added, {result['removed']} removed, "
            f"{result['metadata_updated']} metadata updated, "
            f"{result['unchanged']} unchanged"
        )

    print()
    print(RESULT_TEXT.get(result["status"], result["status"]))


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build or refresh the knowledge index.",
        epilog="Documents are read from knowledge/. Run this whenever they change.",
    )
    parser.add_argument(
        "--force", action="store_true", help="Rebuild everything, even if unchanged."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would change without loading the model or writing anything.",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(message)s")

    knowledge_base = KnowledgeBase(settings)
    result = knowledge_base.ingest(force=args.force, dry_run=args.dry_run)

    print_summary(result)

    return 1 if result["status"] == "no_documents" else 0


if __name__ == "__main__":
    sys.exit(main())
