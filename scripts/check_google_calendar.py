"""Check that Google Calendar works: sign-in, the primary calendar, and busy times.

From the project root:

    uv run --project backend python scripts/check_google_calendar.py
    uv run --project backend python scripts/check_google_calendar.py --date 2026-12-01

It uses the authorization saved by scripts/authorize_google_calendar.py, renews it if it
has expired, and asks Google when your primary calendar is busy on that day. It reads
only busy time slots (no event titles or details) and changes nothing.

Exit code: 0 when all three checks pass, 1 otherwise.
"""

import argparse
import sys
from datetime import date, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from zoneinfo import ZoneInfo  # noqa: E402

from app.config import settings  # noqa: E402
from app.google_calendar import (  # noqa: E402
    CalendarError,
    day_window,
    get_busy_periods,
    load_credentials,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Check Google Calendar access.")
    parser.add_argument(
        "--date",
        type=date.fromisoformat,
        help="Day to check, as YYYY-MM-DD (default: today in the calendar timezone).",
    )
    args = parser.parse_args()

    timezone = ZoneInfo(settings.google_calendar_timezone)
    day = args.date or datetime.now(timezone).date()

    try:
        print("1. OAuth sign-in ... ", end="", flush=True)
        credentials = load_credentials()
        print("OK (saved authorization loaded; renewed if it had expired)")

        print(f"2. Calendar '{settings.google_calendar_id}' ... ", end="", flush=True)
        start, end = day_window(day, timezone)
        periods = get_busy_periods(start, end, credentials=credentials)
        print("OK (Google answered; the calendar is accessible)")
    except CalendarError as error:
        print("FAILED")
        print(f"\n{error}", file=sys.stderr)
        return 1

    print(
        f"3. Busy periods on {day.isoformat()} ({settings.google_calendar_timezone}) ... OK"
    )

    if not periods:
        print("   none: the calendar is free all day")

    for period in periods:
        print(f"   busy {period.start:%H:%M} - {period.end:%H:%M}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
