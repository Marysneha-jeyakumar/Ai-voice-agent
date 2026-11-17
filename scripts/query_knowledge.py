"""Try retrieval from the command line (no server needed).

    uv run --project backend python scripts/query_knowledge.py "What services do you provide?"

With no arguments it runs a set of sample customer questions.
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.config import settings  # noqa: E402
from app.rag.service import KnowledgeBase  # noqa: E402

SAMPLE_QUESTIONS = [
    "What is TaskForce AI?",
    "What services do you provide?",
    "What is an AI voice agent?",
    "What are the features of your voice agent solutions?",
    "What industries can benefit from your solutions?",
    "Can your voice agent communicate in Tamil and Sinhala?",
    "Can I request a demonstration?",
    "How much does it cost?",
    "Do you support Arabic?",
]


def main() -> None:
    questions = sys.argv[1:] or SAMPLE_QUESTIONS

    knowledge_base = KnowledgeBase(settings)
    knowledge_base.ingest()

    for question in questions:
        print(f"\n=== {question}")
        for result in knowledge_base.search(question):
            flag = " [UNVERIFIED]" if result.unverified else ""
            flag += " [MOCK]" if result.is_mock else ""
            preview = result.text.replace("\n", " ")[:110]
            print(
                f"  {result.score:.3f}  {result.source_file} > "
                f"{result.section}{flag}\n         {preview}"
            )


if __name__ == "__main__":
    main()
