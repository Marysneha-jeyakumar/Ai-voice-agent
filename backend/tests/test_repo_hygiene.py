"""Guards for the repository's safety rules (secrets, CI). They read files only."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_environment_files_and_keys_are_ignored_but_examples_are_kept():
    ignore = _read(".gitignore").splitlines()

    for pattern in (".env", ".env.*", "!.env.example", "*.pem", "*.key", "backend/secrets/"):
        assert pattern in ignore, pattern
    assert "credentials.json" in ignore
    assert "token.json" in ignore


def test_example_environment_files_hold_no_real_looking_secrets():
    for name in (".env.example", "backend/.env.example", "agent/.env.example", "frontend/.env.example"):
        path = ROOT / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith("#") or "=" not in line:
                continue
            value = line.split("=", 1)[1].strip()
            assert not re.search(r"sk-ant-|AKIA[0-9A-Z]{16}|-----BEGIN", value), name


def test_ci_workflow_has_least_privilege_and_pinned_actions():
    workflow = _read(".github/workflows/ci.yml")

    assert re.search(r"^permissions:\n  contents: read\n", workflow, re.MULTILINE)
    assert "pull_request_target" not in workflow  # would expose secrets to forks
    assert "deploy" not in workflow.lower().replace("no deployment", "")
    for action in re.findall(r"uses:\s*(\S+)", workflow):
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", action), f"not pinned to a commit: {action}"


def test_only_the_dependency_audit_may_fail_without_blocking():
    workflow = _read(".github/workflows/ci.yml")
    jobs = re.split(r"^  (?=\w+:\n)", workflow.split("\njobs:\n", 1)[1], flags=re.MULTILINE)

    for job in jobs:
        name = job.split(":", 1)[0]
        if name != "audit":
            assert "continue-on-error" not in job, f"job '{name}' must be blocking"


def test_secret_scanning_is_configured_for_commits_and_ci():
    assert "gitleaks" in _read(".pre-commit-config.yaml")
    assert "gitleaks git" in _read(".github/workflows/ci.yml")
    assert "useDefault = true" in _read(".gitleaks.toml")
