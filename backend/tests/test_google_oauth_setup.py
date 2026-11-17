"""Google Calendar OAuth setup: settings, scopes, secret handling and the sign-in helper.

Nothing here contacts Google or opens a browser: the sign-in flow is replaced by a fake.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from app.config import BACKEND_DIR, PROJECT_ROOT, Settings
from app.google_oauth import (
    GOOGLE_CALENDAR_SCOPES,
    AuthorizationError,
    authorize,
    check_client_file,
    granted_scopes,
    is_authorized,
)

DESKTOP_CLIENT = {
    "installed": {
        "client_id": "fake-id.apps.googleusercontent.com",
        "client_secret": "fake-secret",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": ["http://localhost"],
    }
}


# ---- settings and scopes -----------------------------------------------------------


def test_the_two_requested_scopes_are_exactly_these():
    assert GOOGLE_CALENDAR_SCOPES == (
        "https://www.googleapis.com/auth/calendar.freebusy",
        "https://www.googleapis.com/auth/calendar.events.owned",
    )


def test_the_default_files_are_in_the_git_ignored_secrets_folder():
    settings = Settings(_env_file=None)

    assert (
        settings.google_credentials_file
        == BACKEND_DIR / "secrets" / "google" / "credentials.json"
    )
    assert (
        settings.google_token_file == BACKEND_DIR / "secrets" / "google" / "token.json"
    )
    assert settings.google_calendar_id == "primary"


def test_the_locations_can_be_changed_with_environment_variables(monkeypatch, tmp_path):
    monkeypatch.setenv("GOOGLE_CREDENTIALS_FILE", str(tmp_path / "client.json"))
    monkeypatch.setenv("GOOGLE_TOKEN_FILE", "somewhere/token.json")

    settings = Settings(_env_file=None)

    assert settings.google_credentials_file == tmp_path / "client.json"
    assert settings.google_token_file == BACKEND_DIR / "somewhere" / "token.json"


# ---- nothing secret can reach Git ----------------------------------------------------


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
@pytest.mark.parametrize(
    "path",
    [
        "backend/secrets/google/credentials.json",
        "backend/secrets/google/token.json",
        "backend/secrets/google/whatever-it-is-called.json",
        "credentials.json",
        "token.json",
        "client_secret_123-abc.apps.googleusercontent.com.json",
        "backend/client_secret_123.json",
    ],
)
def test_credential_and_token_files_are_ignored_by_git(path):
    done = subprocess.run(
        ["git", "check-ignore", "-q", path], cwd=PROJECT_ROOT, check=False
    )

    assert done.returncode == 0, f"{path} is NOT ignored by git"


def test_the_example_env_file_has_only_placeholders_and_no_duplicate_names():
    lines = (BACKEND_DIR / ".env.example").read_text(encoding="utf-8").splitlines()
    names = [
        line.lstrip("# ").split("=", 1)[0]
        for line in lines
        if "=" in line and line.lstrip("# ")[:1].isupper()
    ]
    google = [line for line in lines if "GOOGLE_" in line and "=" in line]

    assert len(names) == len(set(names)), "a variable is listed twice"
    assert {line.lstrip("# ").split("=", 1)[0] for line in google} == {
        "GOOGLE_CREDENTIALS_FILE",
        "GOOGLE_TOKEN_FILE",
        "GOOGLE_CALENDAR_ID",
        "GOOGLE_CALENDAR_TIMEZONE",
    }
    assert all(line.startswith("#") for line in google)  # optional: defaults work
    assert not any("apps.googleusercontent.com" in line for line in lines)


# ---- checking the downloaded client file ------------------------------------------------


def write_json(path: Path, content: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content), encoding="utf-8")
    return path


def test_a_missing_credentials_file_says_where_to_put_it(tmp_path):
    with pytest.raises(AuthorizationError) as error:
        check_client_file(tmp_path / "secrets" / "credentials.json")

    assert "not found" in str(error.value)
    assert str(tmp_path) in str(error.value)
    assert "README" in str(error.value)


def test_a_web_application_client_is_rejected_with_the_fix(tmp_path):
    path = write_json(tmp_path / "credentials.json", {"web": {"client_id": "x"}})

    with pytest.raises(AuthorizationError) as error:
        check_client_file(path)

    assert "Desktop app" in str(error.value) and "Web application" in str(error.value)


def test_a_file_that_is_not_json_is_rejected(tmp_path):
    path = tmp_path / "credentials.json"
    path.write_text("not json at all", encoding="utf-8")

    with pytest.raises(AuthorizationError, match="not a valid Google client JSON"):
        check_client_file(path)


def test_a_desktop_client_file_is_accepted(tmp_path):
    check_client_file(write_json(tmp_path / "credentials.json", DESKTOP_CLIENT))


def test_the_client_secret_is_never_put_in_an_error_message(tmp_path):
    path = write_json(
        tmp_path / "credentials.json", {"web": {"client_secret": "very-secret-value"}}
    )

    with pytest.raises(AuthorizationError) as error:
        check_client_file(path)

    assert "very-secret-value" not in str(error.value)


# ---- signing in (with a fake Google) ---------------------------------------------------------


class FakeCredentials:
    def __init__(self, scopes, refresh_token="refresh-token-value"):
        self.granted_scopes = list(scopes)
        self.scopes = list(scopes)
        self.refresh_token = refresh_token

    def to_json(self) -> str:
        return json.dumps(
            {
                "token": "access",
                "refresh_token": self.refresh_token,
                "scopes": self.scopes,
            }
        )


class FakeFlow:
    def __init__(self, credentials):
        self.credentials = credentials
        self.run_arguments = {}

    def run_local_server(self, **arguments):
        self.run_arguments = arguments
        return self.credentials


def fake_factory(credentials):
    created = {}

    def factory(client_file, scopes):
        created["client_file"], created["scopes"] = client_file, scopes
        created["flow"] = FakeFlow(credentials)
        return created["flow"]

    return factory, created


@pytest.fixture
def client_file(tmp_path):
    return write_json(tmp_path / "secrets" / "credentials.json", DESKTOP_CLIENT)


def test_authorizing_asks_for_exactly_the_two_scopes_and_saves_the_token(
    client_file, tmp_path
):
    token = tmp_path / "secrets" / "google" / "token.json"
    factory, created = fake_factory(FakeCredentials(GOOGLE_CALENDAR_SCOPES))

    authorize(client_file, token, flow_factory=factory, open_browser=False)

    assert created["scopes"] == list(GOOGLE_CALENDAR_SCOPES)
    assert created["client_file"] == str(client_file)
    assert token.is_file() and is_authorized(token)
    assert granted_scopes(token) == set(GOOGLE_CALENDAR_SCOPES)


def test_the_sign_in_runs_on_this_computer_and_asks_for_a_refresh_token(
    client_file, tmp_path
):
    factory, created = fake_factory(FakeCredentials(GOOGLE_CALENDAR_SCOPES))

    authorize(
        client_file, tmp_path / "token.json", flow_factory=factory, open_browser=False
    )

    arguments = created["flow"].run_arguments
    assert arguments["port"] == 0  # any free local port: right for a Desktop client
    assert arguments["access_type"] == "offline"
    assert arguments["prompt"] == "consent"
    assert arguments["open_browser"] is False


def test_a_partly_allowed_sign_in_saves_nothing(client_file, tmp_path):
    token = tmp_path / "token.json"
    factory, _ = fake_factory(FakeCredentials([GOOGLE_CALENDAR_SCOPES[0]]))

    with pytest.raises(AuthorizationError) as error:
        authorize(client_file, token, flow_factory=factory, open_browser=False)

    assert "calendar.events.owned" in str(error.value)
    assert not token.exists()


def test_no_refresh_token_saves_nothing(client_file, tmp_path):
    token = tmp_path / "token.json"
    factory, _ = fake_factory(
        FakeCredentials(GOOGLE_CALENDAR_SCOPES, refresh_token=None)
    )

    with pytest.raises(AuthorizationError, match="refresh token"):
        authorize(client_file, token, flow_factory=factory, open_browser=False)

    assert not token.exists()


def test_a_bad_client_file_stops_before_any_sign_in(tmp_path):
    called = []

    with pytest.raises(AuthorizationError):
        authorize(
            tmp_path / "missing.json",
            tmp_path / "token.json",
            flow_factory=lambda *args: called.append(args),
            open_browser=False,
        )

    assert called == []


def test_an_error_never_prints_the_token(client_file, tmp_path):
    factory, _ = fake_factory(FakeCredentials([GOOGLE_CALENDAR_SCOPES[0]]))

    with pytest.raises(AuthorizationError) as error:
        authorize(
            client_file,
            tmp_path / "token.json",
            flow_factory=factory,
            open_browser=False,
        )

    assert "refresh-token-value" not in str(error.value)


@pytest.mark.parametrize(
    "content",
    [None, "not json", {"scopes": []}, {"scopes": [GOOGLE_CALENDAR_SCOPES[0]]}],
    ids=["missing", "garbage", "no_scopes", "one_scope"],
)
def test_a_token_with_missing_permissions_does_not_count_as_authorized(
    tmp_path, content
):
    token = tmp_path / "token.json"
    if isinstance(content, str):
        token.write_text(content, encoding="utf-8")
    elif content is not None:
        write_json(token, content)

    assert is_authorized(token) is False


# ---- the command-line script -----------------------------------------------------------------


def test_the_script_explains_a_missing_credentials_file_without_a_traceback(tmp_path):
    done = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "authorize_google_calendar.py"),
        ],
        cwd=PROJECT_ROOT,
        env={
            **os.environ,
            "GOOGLE_CREDENTIALS_FILE": str(tmp_path / "nothing-here.json"),
            "GOOGLE_TOKEN_FILE": str(tmp_path / "token.json"),
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert done.returncode == 1
    assert "Not authorized" in done.stderr and "not found" in done.stderr
    assert "calendar.freebusy" in done.stdout and "calendar.events.owned" in done.stdout
    assert "Traceback" not in done.stderr
