"""Google Calendar sign-in (OAuth 2.0 with a local "Desktop app" client).

This module only gets your permission and saves it. It does not read or change any
calendar yet. Checking availability and creating events come in a later step and will
load the token this module saves.

Two files are involved, both outside Git (see .gitignore):
  credentials.json  downloaded from Google Cloud Console: identifies THIS APPLICATION
  token.json        created by authorizing once: lets the application use YOUR calendar
Anyone who has token.json can use your calendar within the granted scopes. Keep it private.
"""

import json
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

logger = logging.getLogger("taskforce-ai-backend")

# Exactly what the application asks for, and nothing more:
#   freebusy      shows when you are busy, without event details
#   events.owned  create and change events on calendars you own (your primary calendar)
GOOGLE_CALENDAR_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/calendar.freebusy",
    "https://www.googleapis.com/auth/calendar.events.owned",
)

FlowFactory = Callable[[str, list[str]], Any]


class AuthorizationError(RuntimeError):
    """Something to fix before authorizing. The message says what, in plain words."""


def check_client_file(credentials_file: Path) -> None:
    """Make sure credentials.json is there and is a Desktop app client."""

    if not credentials_file.is_file():
        raise AuthorizationError(
            f"The Google credentials file was not found at:\n  {credentials_file}\n"
            "Download the OAuth client JSON from Google Cloud Console and save it there "
            "as credentials.json (see the README, 'Google Calendar setup')."
        )

    try:
        content = json.loads(credentials_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise AuthorizationError(
            f"{credentials_file} is not a valid Google client JSON file. "
            "Download it again from Google Cloud Console."
        ) from None

    if "installed" not in content:
        kind = "a Web application" if "web" in content else "an unrecognised"
        raise AuthorizationError(
            f"{credentials_file.name} is {kind} client, but a Desktop app client is needed. "
            "In Google Cloud Console create a new OAuth client with the application type "
            "'Desktop app' and download that one."
        )


def granted_scopes(token_file: Path) -> set[str]:
    """The permissions recorded in token.json (empty if there is no usable token)."""

    try:
        content = json.loads(token_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()

    scopes = content.get("scopes") or []
    return {scope for scope in scopes if isinstance(scope, str)}


def is_authorized(token_file: Path) -> bool:
    """True if token.json exists and carries both required permissions.

    This only reads the file. It does not contact Google, so it cannot tell whether the
    permission has since been revoked.
    """

    return set(GOOGLE_CALENDAR_SCOPES) <= granted_scopes(token_file)


def authorize(
    credentials_file: Path,
    token_file: Path,
    *,
    flow_factory: FlowFactory = InstalledAppFlow.from_client_secrets_file,
    open_browser: bool = True,
) -> Credentials:
    """Open the Google sign-in page, wait for approval, and save token.json.

    Sign in with the Google account whose calendar should be used, and tick every
    permission box on the consent screen. Google sends the answer back to a temporary
    web address on this computer (http://localhost:<port>); nothing leaves it.
    """

    check_client_file(credentials_file)

    flow = flow_factory(str(credentials_file), list(GOOGLE_CALENDAR_SCOPES))

    credentials = flow.run_local_server(
        port=0,  # Any free port. A Desktop client accepts any local port.
        open_browser=open_browser,
        access_type="offline",  # Ask for a refresh token, so this is needed only once.
        prompt="consent",  # Always show the consent screen, so a refresh token is issued.
        authorization_prompt_message=(
            "A browser window should open. Sign in and allow access. If it does not "
            "open, visit this address:\n{url}"
        ),
        success_message="Authorization complete. You can close this window.",
    )

    missing = set(GOOGLE_CALENDAR_SCOPES) - set(
        credentials.granted_scopes or credentials.scopes or []
    )
    if missing:
        raise AuthorizationError(
            "Not every permission was allowed, so nothing was saved. Missing: "
            + ", ".join(sorted(missing))
            + ". Run the authorization again and tick every permission box."
        )

    if not credentials.refresh_token:
        raise AuthorizationError(
            "Google did not return a refresh token, so nothing was saved. Remove this "
            "application at https://myaccount.google.com/permissions and run the "
            "authorization again."
        )

    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text(credentials.to_json(), encoding="utf-8")

    try:
        os.chmod(token_file, 0o600)  # Owner only, where the system supports it.
    except OSError:
        logger.debug("Could not restrict permissions on the token file")

    return credentials
