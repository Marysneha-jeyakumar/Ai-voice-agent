"""Google Calendar busy times and the saved authorization, with a fake Google.

No network and no real token: the HTTP session and the token refresh are faked.
The real thing is checked with scripts/check_google_calendar.py.
"""

import json
import logging
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import requests
from app import google_calendar as calendar
from app.config import settings
from app.google_oauth import GOOGLE_CALENDAR_SCOPES
from google.auth.exceptions import RefreshError, TransportError
from google.oauth2.credentials import Credentials

COLOMBO = ZoneInfo("Asia/Colombo")
SECRET_TOKEN = "ya29.SECRET-ACCESS-TOKEN"
SECRET_REFRESH = "1//SECRET-REFRESH-TOKEN"
SECRET_CLIENT = "SECRET-CLIENT-SECRET"


# ---- fakes ---------------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, status=200, body=None, text_body=None):
        self.status_code = status
        self._body = body
        self._text_body = text_body

    def json(self):
        if self._text_body is not None:
            raise ValueError("not json")
        return self._body


class FakeSession:
    def __init__(self, response=None, error=None):
        self.response = response or FakeResponse(200, free_answer())
        self.error = error
        self.calls = []

    def post(self, url, json=None, timeout=None):
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        if self.error:
            raise self.error
        return self.response


def free_answer(busy=None, calendar_id="primary"):
    return {"calendars": {calendar_id: {"busy": busy or []}}}


def google_error(status, reason):
    return FakeResponse(
        status,
        {
            "error": {
                "code": status,
                "message": "SECRET DETAIL",
                "errors": [{"reason": reason}],
            }
        },
    )


DAY_START = datetime(2026, 11, 20, 0, 0, tzinfo=COLOMBO)
DAY_END = datetime(2026, 11, 21, 0, 0, tzinfo=COLOMBO)


# ---- asking Google ------------------------------------------------------------------------


def test_the_request_asks_the_primary_calendar_in_utc_and_with_a_timeout():
    session = FakeSession()

    calendar.get_busy_periods(DAY_START, DAY_END, session=session)

    call = session.calls[0]
    assert call["url"] == "https://www.googleapis.com/calendar/v3/freeBusy"
    assert (
        call["json"]
        == {
            "timeMin": "2026-11-19T18:30:00Z",  # midnight in Colombo (+05:30), written in UTC
            "timeMax": "2026-11-20T18:30:00Z",
            "items": [{"id": "primary"}],
        }
    )
    assert call["timeout"] == calendar.REQUEST_TIMEOUT_SECONDS


def test_the_calendar_is_primary_by_default_and_can_be_named():
    first, second = (
        FakeSession(),
        FakeSession(FakeResponse(200, free_answer(calendar_id="work@example.com"))),
    )

    calendar.get_busy_periods(DAY_START, DAY_END, session=first)
    calendar.get_busy_periods(
        DAY_START, DAY_END, calendar_id="work@example.com", session=second
    )

    assert first.calls[0]["json"]["items"] == [{"id": "primary"}]
    assert second.calls[0]["json"]["items"] == [{"id": "work@example.com"}]


def test_busy_periods_come_back_timezone_aware_in_the_requested_zone_and_sorted():
    answer = free_answer(
        [
            {"start": "2026-11-20T08:00:00Z", "end": "2026-11-20T09:00:00Z"},
            {"start": "2026-11-20T03:30:00Z", "end": "2026-11-20T04:00:00Z"},
        ]
    )

    periods = calendar.get_busy_periods(
        DAY_START, DAY_END, session=FakeSession(FakeResponse(200, answer))
    )

    assert [
        (p.start.hour, p.start.minute, p.end.hour, p.end.minute) for p in periods
    ] == [(9, 0, 9, 30), (13, 30, 14, 30)]
    assert all(p.start.utcoffset() == timedelta(hours=5, minutes=30) for p in periods)
    assert all(p.end.tzinfo is not None for p in periods)
    assert periods[0].start == datetime(2026, 11, 20, 3, 30, tzinfo=UTC)  # same instant


def test_a_free_calendar_gives_an_empty_list():
    assert calendar.get_busy_periods(DAY_START, DAY_END, session=FakeSession()) == []


@pytest.mark.parametrize(
    "zone", [UTC, COLOMBO, ZoneInfo("America/New_York"), timezone(timedelta(hours=-3))]
)
def test_any_timezone_is_accepted_for_the_window(zone):
    start = datetime(2026, 11, 20, 9, 0, tzinfo=zone)
    session = FakeSession()

    calendar.get_busy_periods(start, start + timedelta(hours=2), session=session)

    sent = session.calls[0]["json"]
    assert sent["timeMin"].endswith("Z") and sent["timeMax"].endswith("Z")
    assert datetime.fromisoformat(sent["timeMax"]) - datetime.fromisoformat(
        sent["timeMin"]
    ) == timedelta(hours=2)


def test_naive_datetimes_are_refused():
    with pytest.raises(ValueError, match="timezone-aware"):
        calendar.get_busy_periods(
            datetime(2026, 11, 20), DAY_END, session=FakeSession()
        )
    with pytest.raises(ValueError, match="timezone-aware"):
        calendar.get_busy_periods(
            DAY_START, datetime(2026, 11, 21), session=FakeSession()
        )


def test_an_end_that_is_not_after_the_start_is_refused():
    with pytest.raises(ValueError, match="after start"):
        calendar.get_busy_periods(DAY_END, DAY_START, session=FakeSession())
    with pytest.raises(ValueError, match="after start"):
        calendar.get_busy_periods(DAY_START, DAY_START, session=FakeSession())


# ---- one requested day ----------------------------------------------------------------------


def test_a_day_is_midnight_to_midnight_in_the_calendar_timezone():
    start, end = calendar.day_window(date(2026, 11, 20))

    assert settings.google_calendar_timezone == "Asia/Colombo"
    assert start == datetime(2026, 11, 20, 0, 0, tzinfo=COLOMBO)
    assert end == datetime(2026, 11, 21, 0, 0, tzinfo=COLOMBO)
    assert start.utcoffset() is not None


def test_a_day_with_a_daylight_saving_change_is_not_24_hours():
    new_york = ZoneInfo("America/New_York")

    spring = calendar.day_window(date(2026, 3, 8), new_york)  # clocks go forward
    autumn = calendar.day_window(date(2026, 11, 1), new_york)  # clocks go back

    assert spring[1].astimezone(UTC) - spring[0].astimezone(UTC) == timedelta(hours=23)
    assert autumn[1].astimezone(UTC) - autumn[0].astimezone(UTC) == timedelta(hours=25)


def test_the_timezone_can_be_given_by_name_and_a_bad_name_is_explained():
    assert calendar.day_window(date(2026, 11, 20), "Europe/London")[
        0
    ].tzinfo == ZoneInfo("Europe/London")

    with pytest.raises(ValueError, match="unknown timezone"):
        calendar.day_window(date(2026, 11, 20), "Not/AZone")


def test_busy_periods_for_a_day_asks_for_that_whole_day():
    session = FakeSession()

    calendar.get_busy_periods_for_day(date(2026, 11, 20), session=session)

    assert session.calls[0]["json"]["timeMin"] == "2026-11-19T18:30:00Z"
    assert session.calls[0]["json"]["timeMax"] == "2026-11-20T18:30:00Z"


# ---- Google failures ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("response", "error_type", "words"),
    [
        (
            google_error(401, "authError"),
            calendar.CalendarNotAuthorizedError,
            "rejected the saved authorization",
        ),
        (
            google_error(403, "insufficientPermissions"),
            calendar.CalendarNotAuthorizedError,
            "authorization",
        ),
        (
            google_error(403, "accessNotConfigured"),
            calendar.CalendarApiError,
            "not enabled",
        ),
        (
            google_error(403, "rateLimitExceeded"),
            calendar.CalendarApiError,
            "busy right now",
        ),
        (google_error(429, ""), calendar.CalendarApiError, "busy right now"),
        (google_error(404, "notFound"), calendar.CalendarApiError, "could not find"),
        (google_error(400, "badRequest"), calendar.CalendarApiError, "time range"),
        (
            google_error(500, "backendError"),
            calendar.CalendarApiError,
            "having problems",
        ),
        (google_error(503, ""), calendar.CalendarApiError, "having problems"),
        (google_error(418, ""), calendar.CalendarApiError, "HTTP 418"),
        (
            FakeResponse(502, text_body="<html>Bad gateway SECRET DETAIL</html>"),
            calendar.CalendarApiError,
            "having problems",
        ),
    ],
)
def test_google_errors_become_safe_messages(response, error_type, words):
    with pytest.raises(error_type) as error:
        calendar.get_busy_periods(DAY_START, DAY_END, session=FakeSession(response))

    assert words in str(error.value)
    assert "SECRET DETAIL" not in str(
        error.value
    )  # Google's own wording is never passed on


def test_a_google_error_keeps_the_status_code_for_callers():
    with pytest.raises(calendar.CalendarApiError) as error:
        calendar.get_busy_periods(
            DAY_START, DAY_END, session=FakeSession(google_error(503, ""))
        )

    assert error.value.status_code == 503


@pytest.mark.parametrize(
    "failure",
    [
        requests.ConnectionError("SECRET host"),
        requests.Timeout("SECRET slow"),
        TransportError("SECRET transport"),
    ],
    ids=["connection", "timeout", "transport"],
)
def test_network_problems_are_reported_without_details(failure):
    with pytest.raises(
        calendar.CalendarApiError, match="Could not reach Google Calendar"
    ) as error:
        calendar.get_busy_periods(
            DAY_START, DAY_END, session=FakeSession(error=failure)
        )

    assert "SECRET" not in str(error.value)


def test_a_revoked_authorization_during_a_request_says_to_authorize_again():
    with pytest.raises(
        calendar.CalendarNotAuthorizedError, match="expired or was revoked"
    ):
        calendar.get_busy_periods(
            DAY_START,
            DAY_END,
            session=FakeSession(error=RefreshError("invalid_grant SECRET")),
        )


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {"calendars": {}},
        {"calendars": {"someone-else": {"busy": []}}},
        {"calendars": {"primary": {"errors": [{"reason": "notFound"}]}}},
        {
            "calendars": {
                "primary": {
                    "busy": [{"start": "garbage", "end": "2026-11-20T09:00:00Z"}]
                }
            }
        },
        {"calendars": {"primary": {"busy": [{"end": "2026-11-20T09:00:00Z"}]}}},
        ["not", "a", "dict"],
    ],
    ids=[
        "empty",
        "no_calendars",
        "other_calendar",
        "calendar_error",
        "bad_time",
        "missing_start",
        "wrong_shape",
    ],
)
def test_an_answer_that_cannot_be_understood_is_an_error_not_a_crash(answer):
    with pytest.raises(calendar.CalendarApiError):
        calendar.get_busy_periods(
            DAY_START, DAY_END, session=FakeSession(FakeResponse(200, answer))
        )


# ---- the saved authorization -----------------------------------------------------------------------


def token_json(
    expiry, *, token=SECRET_TOKEN, refresh=SECRET_REFRESH, scopes=GOOGLE_CALENDAR_SCOPES
):
    return {
        "token": token,
        "refresh_token": refresh,
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "fake-id.apps.googleusercontent.com",
        "client_secret": SECRET_CLIENT,
        "scopes": list(scopes),
        "expiry": expiry,
    }


FUTURE = (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
PAST = "2020-01-01T00:00:00Z"


@pytest.fixture
def token_file(tmp_path, monkeypatch):
    path = tmp_path / "google" / "token.json"
    path.parent.mkdir()
    monkeypatch.setattr(settings, "google_token_file", path)
    monkeypatch.setattr(
        settings, "google_credentials_file", tmp_path / "google" / "credentials.json"
    )
    return path


def write_token(path: Path, **kwargs) -> None:
    path.write_text(json.dumps(token_json(**kwargs)), encoding="utf-8")


def test_a_valid_saved_token_is_used_without_contacting_google(token_file, monkeypatch):
    write_token(token_file, expiry=FUTURE)
    monkeypatch.setattr(
        Credentials,
        "refresh",
        lambda *a, **k: pytest.fail("must not refresh a valid token"),
    )

    credentials = calendar.load_credentials()

    assert credentials.valid and credentials.token == SECRET_TOKEN


def test_an_expired_token_is_renewed_and_the_new_one_is_saved(token_file, monkeypatch):
    write_token(token_file, expiry=PAST)

    def fake_refresh(self, request):
        self.token = "ya29.NEW-ACCESS-TOKEN"
        self.expiry = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1)

    monkeypatch.setattr(Credentials, "refresh", fake_refresh)

    credentials = calendar.load_credentials()

    saved = json.loads(token_file.read_text(encoding="utf-8"))
    assert credentials.token == "ya29.NEW-ACCESS-TOKEN"
    assert saved["token"] == "ya29.NEW-ACCESS-TOKEN"
    assert saved["refresh_token"] == SECRET_REFRESH  # the long-lived key is kept
    assert set(saved["scopes"]) == set(GOOGLE_CALENDAR_SCOPES)
    assert not list(token_file.parent.glob("*.tmp"))  # no half-written leftovers


def test_a_revoked_refresh_token_says_to_authorize_again_and_keeps_the_file(
    token_file, monkeypatch
):
    write_token(token_file, expiry=PAST)
    before = token_file.read_text(encoding="utf-8")

    def revoked(self, request):
        raise RefreshError("invalid_grant: Token has been expired or revoked. SECRET")

    monkeypatch.setattr(Credentials, "refresh", revoked)

    with pytest.raises(calendar.CalendarNotAuthorizedError) as error:
        calendar.load_credentials()

    assert "expired or was revoked" in str(error.value)
    assert "authorize_google_calendar.py --force" in str(error.value)
    assert "SECRET" not in str(error.value)
    assert token_file.read_text(encoding="utf-8") == before


def test_google_being_unreachable_during_renewal_is_an_api_error_not_a_revocation(
    token_file, monkeypatch
):
    write_token(token_file, expiry=PAST)

    def offline(self, request):
        raise TransportError("SECRET host")

    monkeypatch.setattr(Credentials, "refresh", offline)

    with pytest.raises(calendar.CalendarApiError, match="Could not reach Google"):
        calendar.load_credentials()


def test_an_expired_token_without_a_refresh_token_cannot_be_renewed(token_file):
    write_token(token_file, expiry=PAST, refresh=None)

    with pytest.raises(calendar.CalendarNotAuthorizedError, match="cannot be renewed"):
        calendar.load_credentials()


def test_no_token_file_says_to_authorize(token_file):
    settings.google_credentials_file.write_text("{}", encoding="utf-8")

    with pytest.raises(
        calendar.CalendarNotAuthorizedError, match="has not been authorized yet"
    ) as error:
        calendar.load_credentials()

    assert "--force" not in str(error.value)  # first time: the plain command


def test_missing_credentials_file_points_to_the_setup_guide(token_file):
    with pytest.raises(
        calendar.CalendarNotAuthorizedError, match="credentials file is missing"
    ):
        calendar.load_credentials()


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        json.dumps({"scopes": []}),
        json.dumps(token_json(FUTURE, scopes=[GOOGLE_CALENDAR_SCOPES[0]])),
    ],
    ids=["garbage", "no_scopes", "only_one_permission"],
)
def test_a_damaged_or_incomplete_token_file_says_to_authorize_again(
    token_file, content
):
    token_file.write_text(content, encoding="utf-8")

    with pytest.raises(
        calendar.CalendarNotAuthorizedError,
        match=r"authorize_google_calendar.py --force",
    ):
        calendar.load_credentials()


def test_a_token_missing_its_client_details_is_reported_not_crashed(token_file):
    broken = token_json(FUTURE)
    del broken["client_id"]
    token_file.write_text(json.dumps(broken), encoding="utf-8")

    with pytest.raises(calendar.CalendarNotAuthorizedError):
        calendar.load_credentials()


# ---- secrets stay secret ---------------------------------------------------------------------------------


def test_no_secret_reaches_the_logs_or_messages_in_any_failure(
    token_file, monkeypatch, caplog
):
    write_token(token_file, expiry=PAST)
    messages = []

    def revoked(self, request):
        raise RefreshError(f"invalid_grant {SECRET_REFRESH} {SECRET_CLIENT}")

    monkeypatch.setattr(Credentials, "refresh", revoked)

    with caplog.at_level(logging.DEBUG):
        for attempt in (
            lambda: calendar.load_credentials(),
            lambda: calendar.get_busy_periods(
                DAY_START,
                DAY_END,
                session=FakeSession(google_error(403, "rateLimitExceeded")),
            ),
            lambda: calendar.get_busy_periods(
                DAY_START,
                DAY_END,
                session=FakeSession(error=requests.ConnectionError(SECRET_TOKEN)),
            ),
        ):
            with pytest.raises(calendar.CalendarError) as error:
                attempt()
            messages.append(str(error.value))

    everything = caplog.text + " ".join(messages)
    for secret in (SECRET_TOKEN, SECRET_REFRESH, SECRET_CLIENT):
        assert secret not in everything


def test_the_module_has_no_credentials_in_it_and_never_deletes_events():
    source = Path(calendar.__file__).read_text(encoding="utf-8")

    assert "client_secret" not in source and "refresh_token=" not in source
    # Step 6 creates events with Meet links; nothing may delete or list them.
    assert '"DELETE"' not in source and "events.list" not in source
    assert "service_account" not in source.lower()
