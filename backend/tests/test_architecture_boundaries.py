"""The backend's layering, checked from the source so it cannot erode unnoticed.

  HTTP edge   main.py, app/routers/*, app/errors.py, app/security.py   (FastAPI lives only here)
  Services    app/booking, availability, transfers, transfer_cleanup, call_timeline, notifications,
              google_calendar, google_oauth, leads/*, rag/*            (business rules, no FastAPI)
  Data        app/db/*                                                  (models, sessions; no services)
  Providers   the backend has no AI or LiveKit SDK. LiveKit is reached by REST in app/livekit_admin.py
              only, through app/transfer_cleanup.py.

See docs/architecture.md.
"""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
EDGE_FILES = {"errors.py", "security.py"}


def sources() -> dict[str, Path]:
    return {
        path.relative_to(APP).as_posix(): path
        for path in APP.rglob("*.py")
        if "__pycache__" not in path.parts
    }


def imported(path: Path) -> list[str]:
    names: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module)
            # "from app import transfer_cleanup" imports the module app.transfer_cleanup
            names += [f"{node.module}.{alias.name}" for alias in node.names]
    return names


def services() -> dict[str, Path]:
    return {
        name: path
        for name, path in sources().items()
        if not name.startswith("routers/") and name not in EDGE_FILES and not name.startswith("db/")
    }


def test_services_do_not_depend_on_the_web_framework_or_the_routers():
    for name, path in services().items():
        for module in imported(path):
            assert module.split(".")[0] not in {"fastapi", "starlette"}, f"{name} imports {module}"
            assert not module.startswith("app.routers"), f"{name} imports {module}"


def test_the_data_layer_does_not_depend_on_services_or_the_web_framework():
    # app.errors is the one shared error type (ApiError), used by every layer.
    allowed = {"app.db", "app.config", "app.errors"}
    for name, path in sources().items():
        if not name.startswith("db/"):
            continue
        for module in imported(path):
            assert module.split(".")[0] not in {"fastapi", "starlette"}, f"{name} imports {module}"
            if module.startswith("app."):
                assert any(module == a or module.startswith(a + ".") for a in allowed), f"{name} imports {module}"


def test_the_backend_has_no_ai_provider_or_livekit_sdk():
    for name, path in sources().items():
        for module in imported(path):
            assert module.split(".")[0] not in {"livekit", "anthropic", "groq", "azure", "openai"}, f"{name} imports {module}"


def test_livekit_is_reached_only_through_the_cleanup_module():
    users = {name for name, path in sources().items() if any(m == "app.livekit_admin" for m in imported(path))}

    assert users == {"transfer_cleanup.py"}


def test_the_transfer_rules_reach_livekit_only_through_transfer_cleanup():
    transfers = imported(sources()["transfers.py"])

    assert "app.transfer_cleanup" in transfers and "app.livekit_admin" not in transfers


def test_the_voice_agents_services_stay_independent_of_each_other_where_they_should():
    """Call history helpers must not pull in booking or RAG, and RAG must not know about customers."""

    assert not any(m.startswith(("app.booking", "app.rag", "app.transfers")) for m in imported(sources()["call_timeline.py"]))
    for name, path in sources().items():
        if name.startswith("rag/"):
            for module in imported(path):
                assert not module.startswith(("app.leads", "app.booking", "app.transfers", "app.db.models")), f"{name}: {module}"
