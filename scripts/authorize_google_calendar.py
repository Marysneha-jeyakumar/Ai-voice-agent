"""Authorize this application to use YOUR Google Calendar (run once).

From the project root:

    uv run --project backend python scripts/authorize_google_calendar.py
    uv run --project backend python scripts/authorize_google_calendar.py --force

It opens your browser. Sign in with your own Google account and allow both permissions.
The result is saved as backend/secrets/google/token.json (outside Git). Nothing is read
from, or written to, your calendar by this script.

Exit code: 0 when authorized, 1 when something needs fixing.
"""

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.config import settings  # noqa: E402
from app.google_oauth import (  # noqa: E402
    GOOGLE_CALENDAR_SCOPES,
    AuthorizationError,
    authorize,
    check_client_file,
    is_authorized,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Authorize Google Calendar access.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Authorize again even if a valid token file already exists.",
    )
    args = parser.parse_args()

    credentials_file = settings.google_credentials_file
    token_file = settings.google_token_file

    print(f"Credentials file: {credentials_file}")
    print(f"Token file:       {token_file}")
    print(f"Calendar:         {settings.google_calendar_id}")
    print("Permissions asked for:")
    for scope in GOOGLE_CALENDAR_SCOPES:
        print(f"  {scope}")

    try:
        check_client_file(credentials_file)

        if is_authorized(token_file) and not args.force:
            print("\nAlready authorized. Use --force to authorize again.")
            return 0

        authorize(credentials_file, token_file)
    except AuthorizationError as error:
        print(f"\nNot authorized: {error}", file=sys.stderr)
        return 1

    print(f"\nAuthorized. Saved {token_file}")
    print("Keep that file private and out of Git.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
