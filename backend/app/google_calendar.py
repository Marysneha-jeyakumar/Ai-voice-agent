"""Reading your Google Calendar availability (FreeBusy) with the saved authorization.

Uses the token that scripts/authorize_google_calendar.py saved (see app/google_oauth.py).
The token is renewed automatically when it has expired and the renewed token is saved
back to the same file. Only busy time slots are read: no event titles, guests or
details. It also creates the demonstration event with a Google Meet link (last section);
it never deletes events.

Every problem is raised as a CalendarError whose message is safe to show to a person:
it never contains a token, a client secret or any detail from the calendar.
"""

import logging
import os
import time as time_module
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests
from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials

from app.config import settings
from app.google_oauth import GOOGLE_CALENDAR_SCOPES, is_authorized

logger = logging.getLogger("taskforce-ai-backend")

FREEBUSY_URL = "https://www.googleapis.com/calendar/v3/freeBusy"
REQUEST_TIMEOUT_SECONDS = 15
AUTHORIZE_COMMAND = (
    "uv run --project backend python scripts/authorize_google_calendar.py --force"
)


class CalendarError(Exception):
    """Base class. The message is plain language and contains no secrets."""


class CalendarNotAuthorizedError(CalendarError):
    """There is no usable authorization: the person must authorize again."""


class CalendarApiError(CalendarError):
    """Google could not be reached or did not answer properly."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class BusyPeriod:
    """A time when the calendar owner is busy. Both times are timezone-aware."""

    start: datetime
    end: datetime


# ---- the saved authorization ------------------------------------------------------------


def _save_token(credentials: Credentials, token_file: Path) -> None:
    """Replace token.json with the renewed token, so a crash cannot leave half a file."""

    temporary = token_file.with_name(token_file.name + ".tmp")

    try:
        temporary.write_text(credentials.to_json(), encoding="utf-8")
        try:
            os.chmod(temporary, 0o600)  # Owner only, where the system supports it.
        except OSError:
            logger.debug("Could not restrict permissions on the token file")
        os.replace(temporary, token_file)
    except OSError:
        # The renewed token still works for this request; it will just be renewed again.
        logger.warning("Could not save the renewed Google token to disk")
        temporary.unlink(missing_ok=True)


def load_credentials(token_file: Path | None = None) -> Credentials:
    """Load the saved authorization, renewing it first if it has expired.

    Raises CalendarNotAuthorizedError when the person has to authorize again, and
    CalendarApiError when Google could not be reached to renew it.
    """

    token_file = token_file or settings.google_token_file

    if not token_file.is_file():
        if not settings.google_credentials_file.is_file():
            raise CalendarNotAuthorizedError(
                "Google Calendar is not set up: the credentials file is missing. "
                "Follow 'Google Calendar setup' in the README."
            )
        raise CalendarNotAuthorizedError(
            "Google Calendar has not been authorized yet. Run: "
            + AUTHORIZE_COMMAND.replace(" --force", "")
        )

    if not is_authorized(token_file):
        raise CalendarNotAuthorizedError(
            "The saved Google authorization does not include both calendar "
            "permissions (or the file is damaged). Run: " + AUTHORIZE_COMMAND
        )

    try:
        credentials = Credentials.from_authorized_user_file(
            str(token_file), list(GOOGLE_CALENDAR_SCOPES)
        )
    except (ValueError, KeyError, OSError):
        raise CalendarNotAuthorizedError(
            "The saved Google authorization could not be read. Run: "
            + AUTHORIZE_COMMAND
        ) from None

    if credentials.valid:
        return credentials

    if not credentials.refresh_token:
        raise CalendarNotAuthorizedError(
            "The saved Google authorization has expired and cannot be renewed. Run: "
            + AUTHORIZE_COMMAND
        )

    try:
        credentials.refresh(Request())
    except RefreshError:
        raise CalendarNotAuthorizedError(
            "The Google authorization has expired or was revoked. Run: "
            + AUTHORIZE_COMMAND
        ) from None
    except (TransportError, requests.RequestException):
        raise CalendarApiError(
            "Could not reach Google to renew the authorization. Try again shortly."
        ) from None

    _save_token(credentials, token_file)
    return credentials


# ---- reading busy times ------------------------------------------------------------------


def _require_aware(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware (give it a tzinfo)")


def _rfc3339(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _error_for(response: requests.Response) -> CalendarError:
    """Turn a Google error response into a safe message. Only the reason code is used."""

    reason = ""
    try:
        errors = response.json().get("error", {}).get("errors", [])
        reason = str(errors[0].get("reason", "")) if errors else ""
    except (ValueError, AttributeError, IndexError):
        pass

    status = response.status_code
    logger.warning(
        "Google Calendar request failed: HTTP %s (%s)", status, reason or "no reason"
    )

    if status == 401 or reason in {"authError", "insufficientPermissions"}:
        return CalendarNotAuthorizedError(
            "Google rejected the saved authorization. Run: " + AUTHORIZE_COMMAND
        )
    if reason == "accessNotConfigured":
        return CalendarApiError(
            "The Google Calendar API is not enabled for this Google Cloud project.",
            status,
        )
    if status == 429 or reason in {
        "rateLimitExceeded",
        "userRateLimitExceeded",
        "quotaExceeded",
    }:
        return CalendarApiError(
            "Google Calendar is busy right now. Try again shortly.", status
        )
    if status == 404:
        return CalendarApiError("Google could not find that calendar.", status)
    if status == 400:
        return CalendarApiError(
            "Google did not accept the time range that was asked for.", status
        )
    if status >= 500:
        return CalendarApiError(
            "Google Calendar is having problems. Try again shortly.", status
        )

    return CalendarApiError(
        f"Google Calendar returned an unexpected error (HTTP {status}).", status
    )


def _parse_busy(data: object, calendar_id: str, display_tz: tzinfo) -> list[BusyPeriod]:
    calendars = data.get("calendars") if isinstance(data, dict) else None
    entry = calendars.get(calendar_id) if isinstance(calendars, dict) else None

    if not isinstance(entry, dict):
        raise CalendarApiError(
            "Google Calendar sent an answer that could not be understood."
        )

    if entry.get("errors"):
        # For example a calendar that does not exist or that cannot be read.
        raise CalendarApiError(
            "The calendar could not be read (not found or not accessible)."
        )

    periods = []
    for item in entry.get("busy", []):
        try:
            start = datetime.fromisoformat(item["start"]).astimezone(display_tz)
            end = datetime.fromisoformat(item["end"]).astimezone(display_tz)
        except (KeyError, TypeError, ValueError):
            raise CalendarApiError(
                "Google Calendar sent a busy time that could not be understood."
            ) from None
        periods.append(BusyPeriod(start=start, end=end))

    return sorted(periods, key=lambda period: period.start)


def get_busy_periods(
    start: datetime,
    end: datetime,
    *,
    calendar_id: str | None = None,
    credentials: Credentials | None = None,
    session: requests.Session | None = None,
) -> list[BusyPeriod]:
    """The times between start and end when the calendar is busy, in order.

    start and end must be timezone-aware. The result uses start's timezone. The calendar
    is "primary" (your main calendar) unless the settings say otherwise. `credentials`
    and `session` exist so tests can supply fakes; normally leave them out.
    """

    _require_aware(start, "start")
    _require_aware(end, "end")

    if end <= start:
        raise ValueError("end must be after start")

    calendar_id = calendar_id or settings.google_calendar_id

    if session is None:
        session = AuthorizedSession(credentials or load_credentials())

    body = {
        "timeMin": _rfc3339(start),
        "timeMax": _rfc3339(end),
        "items": [{"id": calendar_id}],
    }

    try:
        response = session.post(
            FREEBUSY_URL, json=body, timeout=REQUEST_TIMEOUT_SECONDS
        )
    except RefreshError:
        raise CalendarNotAuthorizedError(
            "The Google authorization has expired or was revoked. Run: "
            + AUTHORIZE_COMMAND
        ) from None
    except (TransportError, requests.RequestException):
        logger.warning("Could not reach Google Calendar")
        raise CalendarApiError(
            "Could not reach Google Calendar. Try again shortly."
        ) from None

    if response.status_code != 200:
        raise _error_for(response)

    try:
        data = response.json()
    except ValueError:
        raise CalendarApiError(
            "Google Calendar sent an answer that could not be understood."
        ) from None

    assert start.tzinfo is not None  # Checked above; helps the type checker.
    return _parse_busy(data, calendar_id, start.tzinfo)


def day_window(
    day: date, timezone: tzinfo | str | None = None
) -> tuple[datetime, datetime]:
    """Midnight to midnight of one calendar day in a timezone (daylight saving safe)."""

    if timezone is None:
        timezone = settings.google_calendar_timezone

    if isinstance(timezone, str):
        try:
            timezone = ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"unknown timezone: {timezone!r}") from None

    start = datetime.combine(day, time.min, tzinfo=timezone)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=timezone)

    return start, end


def get_busy_periods_for_day(
    day: date, timezone: tzinfo | str | None = None, **options: object
) -> list[BusyPeriod]:
    """The busy periods during one whole day, for example the day a caller asks about."""

    start, end = day_window(day, timezone)

    return get_busy_periods(start, end, **options)  # type: ignore[arg-type]


# ---- creating a demonstration event with a Google Meet link ---------------------------------
#
# The same authorization is used (scope calendar.events.owned). Nothing here deletes an
# event. The event id is chosen by the caller, so repeating a request addresses the
# same event instead of creating another.

EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/{calendar}/events"
MEET_WAIT_SECONDS = 15.0
MEET_POLL_SECONDS = 1.0


class MeetCreationError(CalendarError):
    """Google reported that it could not create the Meet conference."""


def _events_url(calendar_id: str, event_id: str | None = None) -> str:
    url = EVENTS_URL.format(calendar=quote(calendar_id, safe=""))

    return f"{url}/{quote(event_id, safe='')}" if event_id else url


def _open_session(session: requests.Session | None) -> requests.Session:
    return session or AuthorizedSession(load_credentials())


def _send(
    session: requests.Session, method: str, url: str, **options: object
) -> requests.Response:
    try:
        return session.request(method, url, timeout=REQUEST_TIMEOUT_SECONDS, **options)  # type: ignore[arg-type]
    except RefreshError:
        raise CalendarNotAuthorizedError(
            "The Google authorization has expired or was revoked. Run: "
            + AUTHORIZE_COMMAND
        ) from None
    except (TransportError, requests.RequestException):
        logger.warning("Could not reach Google Calendar")
        raise CalendarApiError(
            "Could not reach Google Calendar. Try again shortly."
        ) from None


def _json(response: requests.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        data = None

    if not isinstance(data, dict):
        raise CalendarApiError(
            "Google Calendar sent an answer that could not be understood."
        )

    return data


def get_event(
    event_id: str,
    *,
    calendar_id: str | None = None,
    session: requests.Session | None = None,
) -> dict | None:
    """The event, or None when there is no such event (or it was cancelled)."""

    calendar_id = calendar_id or settings.google_calendar_id
    response = _send(
        _open_session(session),
        "GET",
        _events_url(calendar_id, event_id),
        params={"conferenceDataVersion": 1},
    )

    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise _error_for(response)

    event = _json(response)

    return None if event.get("status") == "cancelled" else event


def insert_event(
    body: dict,
    *,
    calendar_id: str | None = None,
    session: requests.Session | None = None,
) -> dict:
    """Create the event (no invitations are sent yet). body["id"] must be set.

    If an event with that id already exists, for example because an earlier attempt
    timed out after Google created it, that event is returned instead of an error.
    """

    calendar_id = calendar_id or settings.google_calendar_id
    session = _open_session(session)
    response = _send(
        session,
        "POST",
        _events_url(calendar_id),
        params={"conferenceDataVersion": 1, "sendUpdates": "none"},
        json=body,
    )

    if response.status_code == 409:
        existing = get_event(body["id"], calendar_id=calendar_id, session=session)
        if existing is None:
            raise CalendarApiError("The calendar event could not be created.", 409)
        return existing
    if response.status_code != 200:
        raise _error_for(response)

    return _json(response)


def patch_event(
    event_id: str,
    body: dict,
    *,
    send_updates: str = "none",
    calendar_id: str | None = None,
    session: requests.Session | None = None,
) -> dict:
    calendar_id = calendar_id or settings.google_calendar_id
    response = _send(
        _open_session(session),
        "PATCH",
        _events_url(calendar_id, event_id),
        params={"conferenceDataVersion": 1, "sendUpdates": send_updates},
        json=body,
    )

    if response.status_code != 200:
        raise _error_for(response)

    return _json(response)


def meet_state(event: dict) -> tuple[str, str | None]:
    """("ready", url), ("pending", None), ("failed", None) or ("none", None).

    The URL comes only from the event's video entry point. It is never built by hand.
    """

    conference = event.get("conferenceData")
    if not isinstance(conference, dict):
        return "none", None

    for entry in conference.get("entryPoints") or []:
        if (
            isinstance(entry, dict)
            and entry.get("entryPointType") == "video"
            and isinstance(entry.get("uri"), str)
            and entry["uri"].startswith("https://")
        ):
            return "ready", entry["uri"]

    request = conference.get("createRequest")
    code = (
        (request.get("status") or {}).get("statusCode")
        if isinstance(request, dict)
        else None
    )

    if code == "failure":
        return "failed", None

    return ("pending", None) if request else ("none", None)


def wait_for_meet(
    event: dict,
    *,
    calendar_id: str | None = None,
    session: requests.Session | None = None,
    max_wait: float = MEET_WAIT_SECONDS,
    interval: float = MEET_POLL_SECONDS,
    sleep: Callable[[float], None] | None = None,
) -> tuple[dict, str]:
    """Wait until the Meet conference is ready. Returns (event, meet_url).

    Raises MeetCreationError if Google reports a failure, and CalendarApiError if the
    link is still not ready after max_wait (it may still become ready later: a retry
    with the same event id picks it up).
    """

    session = _open_session(session)
    waited = 0.0

    while True:
        state, url = meet_state(event)

        if state == "ready" and url:
            return event, url
        if state == "failed":
            raise MeetCreationError("Google could not create the Meet link.")
        if waited >= max_wait:
            raise CalendarApiError("The Meet link is not ready yet. Try again shortly.")

        (sleep or time_module.sleep)(interval)
        waited += interval
        refreshed = get_event(event["id"], calendar_id=calendar_id, session=session)
        if refreshed is None:
            raise CalendarApiError("The calendar event could not be found.")
        event = refreshed
