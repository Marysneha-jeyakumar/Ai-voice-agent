"""The agent's layering, checked from the source so it cannot erode unnoticed.

  LiveKit adapter   agent.py (session, tools, language switching), contact_confirmation.py (on-screen
                    RPC to the browser) and human_transfer.py (the real participant removal)
  Voice / business  languages, prompts, call_tracking, language_channel, turn_diagnostics, lead_service,
                    booking_service, knowledge_client: no LiveKit
  Configuration     backend_config: environment only

See docs/architecture.md.
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"

LIVEKIT_ADAPTERS = {"agent", "contact_confirmation", "human_transfer"}
LIVEKIT_FREE = {
    "backend_config",
    "booking_service",
    "call_summary",
    "call_tracking",
    "knowledge_client",
    "language_channel",
    "languages",
    "lead_service",
    "prompts",
    "turn_diagnostics",
}
PROVIDER_PACKAGES = ("livekit", "anthropic", "groq", "azure")
# The one business-side module that talks to an AI provider, and which one (see docs/architecture.md).
PROVIDER_ACCESS = {"call_summary": {"anthropic"}}


def modules() -> dict[str, Path]:
    return {path.stem: path for path in SRC.glob("*.py") if path.stem != "__init__"}


def imported(path: Path) -> list[str]:
    """Every module name imported anywhere in the file, including inside functions."""

    names: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.append(node.module)
    return names


def test_every_module_is_classified():
    assert set(modules()) == LIVEKIT_ADAPTERS | LIVEKIT_FREE, "a new module needs a place in the layering"


def test_only_the_adapter_modules_import_livekit():
    for name, path in modules().items():
        uses = [m for m in imported(path) if m.split(".")[0] == "livekit"]
        assert bool(uses) == (name in LIVEKIT_ADAPTERS), f"{name}: {uses}"


def test_business_modules_import_no_ai_provider_or_framework():
    for name in LIVEKIT_FREE:
        for module in imported(modules()[name]):
            package = module.split(".")[0]
            allowed = PROVIDER_ACCESS.get(name, set())
            assert package not in PROVIDER_PACKAGES or package in allowed, f"{name} imports {module}"


def test_business_modules_never_import_the_adapter():
    for name in LIVEKIT_FREE:
        for module in imported(modules()[name]):
            assert module.split(".")[0] not in LIVEKIT_ADAPTERS, f"{name} imports the adapter {module}"


def test_there_are_no_import_cycles_between_the_agent_modules():
    names = set(modules())
    graph = {n: {m.split(".")[0] for m in imported(p) if m.split(".")[0] in names} - {n} for n, p in modules().items()}

    done: set[str] = set()

    def visit(node: str, trail: tuple[str, ...]) -> None:
        assert node not in trail, f"import cycle: {' -> '.join((*trail, node))}"
        if node in done:
            return
        for dependency in graph[node]:
            visit(dependency, (*trail, node))
        done.add(node)

    for name in graph:
        visit(name, ())


def test_the_agent_never_talks_to_the_database():
    for name, path in modules().items():
        for module in imported(path):
            assert module.split(".")[0] not in {"sqlalchemy", "psycopg", "psycopg2", "asyncpg", "alembic"}, f"{name}: {module}"


def test_addresses_and_keys_are_never_hardcoded_in_the_business_modules():
    for name in LIVEKIT_FREE:
        source = modules()[name].read_text(encoding="utf-8")
        for forbidden in ("localhost", "127.0.0.1", "sk-ant-"):
            assert forbidden not in source, f"{name} contains {forbidden}"


def test_the_backend_address_and_key_are_read_in_one_place_only():
    for name, path in modules().items():
        if name == "backend_config":
            continue
        source = path.read_text(encoding="utf-8")
        for variable in ("BACKEND_API_URL", "AGENT_API_KEY", "KNOWLEDGE_API_URL"):
            assert f'"{variable}"' not in source, f"{name} reads {variable} itself"
