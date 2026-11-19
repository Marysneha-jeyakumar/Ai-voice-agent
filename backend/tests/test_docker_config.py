"""The container setup, checked from the files (no Docker needed), so a careless edit cannot weaken it:
no secrets in images, a non-root user, health checks, migrations run once, ports kept private, the database
and the ChromaDB index kept in volumes, and Docker host names instead of "localhost" between services.

How the containers actually behave (start order, health, persistence) is verified by running them: docs/docker.md.
"""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
SERVICES = COMPOSE["services"]
DOCKERFILES = {
    "backend": ROOT / "backend" / "Dockerfile",
    "frontend": ROOT / "frontend" / "Dockerfile",
    "agent": ROOT / "agent" / "Dockerfile",
}
SECRET_WORDS = re.compile(r"(SECRET|PASSWORD|TOKEN|API_?KEY|PRIVATE)", re.I)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def dockerfile_lines(name: str) -> list[str]:
    text = read(DOCKERFILES[name]).replace("\\\n", " ")
    return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]


def test_the_five_services_exist():
    assert set(SERVICES) == {"postgres", "migrate", "backend", "voice-agent", "frontend"}


def test_a_plain_compose_up_still_starts_only_the_database():
    """The README and the test messages say `docker compose up -d` for the development database."""

    assert "profiles" not in SERVICES["postgres"]
    for name in ("migrate", "backend", "voice-agent", "frontend"):
        assert SERVICES[name]["profiles"] == ["app"], name


def test_postgres_is_pinned_and_keeps_its_original_name_and_volume():
    postgres = SERVICES["postgres"]

    assert re.fullmatch(r"postgres:\d+\.\d+-alpine", postgres["image"]), postgres["image"]  # never "latest" or a moving tag
    assert "taskforce_pgdata" in COMPOSE["volumes"]  # an existing local database stays the same one
    assert "taskforce-postgres" in postgres["container_name"]
    assert any(v.startswith("taskforce_pgdata:/var/lib/postgresql/data") for v in postgres["volumes"])
    assert "healthcheck" in postgres and "pg_isready" in " ".join(postgres["healthcheck"]["test"])


def test_ports_are_private_by_default_and_the_agent_publishes_none():
    assert "ports" not in SERVICES["voice-agent"] and "ports" not in SERVICES["migrate"]
    for name in ("postgres", "backend", "frontend"):
        (mapping,) = SERVICES[name]["ports"]
        assert mapping.startswith("${") and ":-127.0.0.1}:" in mapping, f"{name} must default to 127.0.0.1: {mapping}"


def test_migrations_run_once_in_their_own_service_and_the_backend_waits_for_them():
    assert SERVICES["migrate"]["command"] == ["alembic", "upgrade", "head"]
    assert SERVICES["migrate"]["restart"] == "no"
    assert "alembic" not in str(SERVICES["backend"].get("command", ""))
    assert SERVICES["backend"]["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert SERVICES["backend"]["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert SERVICES["migrate"]["depends_on"]["postgres"]["condition"] == "service_healthy"


def test_start_order_waits_for_health_not_just_for_start():
    assert SERVICES["voice-agent"]["depends_on"]["backend"]["condition"] == "service_healthy"
    assert SERVICES["frontend"]["depends_on"]["backend"]["condition"] == "service_healthy"
    assert "healthcheck" in SERVICES["backend"]


def test_containers_reach_each_other_by_service_name_never_localhost():
    for name in ("voice-agent", "frontend"):
        environment = SERVICES[name]["environment"]
        assert environment["BACKEND_API_URL"] == "http://backend:8000", name
    assert SERVICES["voice-agent"]["environment"]["KNOWLEDGE_API_URL"] == "http://backend:8000"
    assert "@postgres:5432/" in SERVICES["backend"]["environment"]["DATABASE_URL"]
    assert "@postgres:5432/" in SERVICES["migrate"]["environment"]["DATABASE_MIGRATION_URL"]
    assert "localhost" not in str(SERVICES) and "127.0.0.1" not in str(SERVICES).replace(":-127.0.0.1}", "").replace(
        "127.0.0.1:8000/health", ""
    )


def test_the_database_and_the_chroma_index_are_in_named_volumes():
    assert "rag_data" in COMPOSE["volumes"]
    # The app writes its index to /app/backend/data/chroma (backend/app/config.py: BACKEND_DIR/data/chroma).
    assert "rag_data:/app/backend/data" in SERVICES["backend"]["volumes"]
    dockerfile = "\n".join(dockerfile_lines("backend"))
    assert "WORKDIR /app/backend" in dockerfile and "/app/backend/data/chroma" in dockerfile
    config = read(ROOT / "backend" / "app" / "config.py")
    assert 'BACKEND_DIR / "data" / "chroma"' in config


def test_the_backend_runs_one_worker_because_chromadb_is_embedded():
    command = " ".join(dockerfile_lines("backend")[-1:])

    assert "uvicorn" in command and "--workers 1" in command.replace('", "', " ").replace('"', "")


def test_no_secret_is_written_in_the_compose_file():
    for name, service in SERVICES.items():
        for key, value in (service.get("environment") or {}).items():
            if SECRET_WORDS.search(key) and key != "POSTGRES_PASSWORD":
                raise AssertionError(f"{name} sets {key} in compose; keys belong in the env files")
            assert not re.search(r"sk-ant-|AKIA[0-9A-Z]{16}|-----BEGIN", str(value)), f"{name}.{key}"
    assert SERVICES["postgres"]["environment"]["POSTGRES_PASSWORD"].startswith("${")  # from .env, never literal


def test_service_env_files_are_optional_and_not_part_of_the_images():
    for name in ("backend", "voice-agent", "frontend"):
        (entry,) = SERVICES[name]["env_file"]
        assert entry["required"] is False and entry["path"].startswith("${")


def test_every_image_runs_as_a_non_root_user_and_has_a_health_check():
    for name in DOCKERFILES:
        lines = dockerfile_lines(name)
        users = [line for line in lines if line.startswith("USER ")]
        assert users and users[-1] not in {"USER root", "USER 0"}, f"{name} must end as a non-root user"
        assert any(line.startswith("HEALTHCHECK") for line in lines), name


def test_no_dockerfile_bakes_a_secret_or_copies_an_env_file():
    for name in DOCKERFILES:
        for line in dockerfile_lines(name):
            if line.startswith(("ENV ", "ARG ")):
                names = re.findall(r"([A-Z][A-Z0-9_]*)=", line.replace("ENV ", "ENV ", 1)) or [line.split()[1]]
                for variable in names:
                    assert not SECRET_WORDS.search(variable), f"{name}: {line}"
            if line.startswith(("COPY ", "ADD ")):
                assert ".env" not in line.replace(".env.example", ""), f"{name}: {line}"
                assert "secrets" not in line and "credentials" not in line, f"{name}: {line}"


def test_dependencies_come_from_the_lock_files_and_dev_tools_stay_out():
    backend = "\n".join(dockerfile_lines("backend"))
    agent = "\n".join(dockerfile_lines("agent"))
    frontend = "\n".join(dockerfile_lines("frontend"))

    assert "uv export --frozen --no-dev" in backend and "--no-dev" in agent and "--locked" in agent
    assert "npm ci" in frontend and "npm install" not in frontend
    # Nothing is resolved outside uv.lock: the only installs are the locked torch version and the exported lock.
    assert backend.count("uv pip install") == backend.count("pip install") == 2
    assert '"${TORCH}"' in backend and "-r /tmp/requirements.txt" in backend
    assert "download.pytorch.org/whl/cpu" in backend  # the CPU build of the locked torch version, not 6 GB of CUDA


def test_images_are_built_in_stages_and_the_agent_starts_the_same_command():
    for name in ("backend", "frontend", "agent"):
        assert sum(line.startswith("FROM ") for line in dockerfile_lines(name)) >= 2, f"{name} should be multi-stage"
    assert dockerfile_lines("agent")[-1] == 'CMD ["python", "src/agent.py", "start"]'  # = `uv run src/agent.py start`
    assert dockerfile_lines("frontend")[-1] == 'CMD ["node", "server.js"]'


def test_dockerignore_files_keep_secrets_and_generated_files_out_of_every_build():
    for path in (ROOT / ".dockerignore", ROOT / "frontend" / ".dockerignore", ROOT / "agent" / ".dockerignore"):
        text = read(path)
        for needed in (".env", ".git"):
            assert needed in text, f"{path.relative_to(ROOT)} must ignore {needed}"
    root = read(ROOT / ".dockerignore")
    for needed in ("backend/secrets", "**/node_modules", "**/.venv", "backend/data", "**/credentials.json", "**/token.json"):
        assert needed in root, needed
    assert "node_modules" in read(ROOT / "frontend" / ".dockerignore")


def test_the_website_is_built_as_a_standalone_server():
    assert 'output: "standalone"' in read(ROOT / "frontend" / "next.config.ts")


def test_the_root_env_example_documents_the_compose_settings_without_real_secrets():
    text = read(ROOT / ".env.example")
    for name in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB", "FRONTEND_HOST_PORT", "BACKEND_HOST_PORT"):
        assert name in text
    assert not re.search(r"sk-ant-|AKIA[0-9A-Z]{16}|-----BEGIN", text)
