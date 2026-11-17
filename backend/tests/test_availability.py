"""Demonstration availability: the slot calculation and POST /api/calendar/availability.

Google is replaced by a fake list of busy periods, so these tests are deterministic and
touch no calendar. The real FreeBusy call is checked by scripts/check_google_calendar.py.
"""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import main
import pytest
from app import availability as availability_module
from app.availability import (
    AvailabilityConfig,
    AvailabilityConfigError,
    AvailabilityRequestError,
    get_availability,
)
from app.config import Settings, settings
from app.google_calendar import (
    BusyPeriod,
    CalendarApiError,
    CalendarNotAuthorizedError,
)
from fastapi.testclient import TestClient
from lead_helpers import AGENT_KEY
from pydantic import SecretStr

COLOMBO = ZoneInfo("Asia/Colombo")
URL = "/api/calendar/availability"
HEADERS = {"X-Agent-API-Key": AGENT_KEY}


def config(**overrides) -> AvailabilityConfig:
    values = {"business_working_days": "Mon,Tue,Wed,Thu,Fri", **overrides}
    return AvailabilityConfig.from_settings(Settings(_env_file=None, **values))


def on(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=COLOMBO)


def busy(day: date, start: tuple[int, int], end: tuple[int, int]) -> BusyPeriod:
    return BusyPeriod(on(day, *start), on(day, *end))


def next_weekday(weekday: int) -> date:
    """A date at least 30 days ahead on the given weekday (0 = Monday)."""

    day = date.today() + timedelta(days=30)
    return day + timedelta(days=(weekday - day.weekday()) % 7)


MONDAY, SATURDAY, SUNDAY = next_weekday(0), next_weekday(5), next_weekday(6)
EARLY = on(date.today(), 1)  # "now" is long before MONDAY, so nothing is in the past


def slots_for(
    day, busy_periods=(), *, now=EARLY, period=None, duration=None, **config_overrides
):
    result = get_availability(
        day,
        period,
        duration,
        now=now,
        config=config(**config_overrides),
        busy_provider=lambda start, end: list(busy_periods),
    )
    return [
        (s.start.strftime("%H:%M"), s.end.strftime("%H:%M")) for s in result.slots
    ], result


# ---- the calculation ------------------------------------------------------------------------


def test_an_empty_calendar_offers_the_first_three_slots_of_the_day():
    slots, result = slots_for(MONDAY)

    assert slots == [("09:30", "10:00"), ("10:00", "10:30"), ("10:30", "11:00")]
    assert result.reason is None
    assert result.duration_minutes == 30 and result.timezone == "Asia/Colombo"


def test_slots_are_timezone_aware_and_in_the_business_timezone():
    _, result = slots_for(MONDAY)

    assert all(
        slot.start.utcoffset() == timedelta(hours=5, minutes=30)
        for slot in result.slots
    )
    assert all(slot.end.tzinfo is not None for slot in result.slots)


def test_a_partly_busy_calendar_skips_the_busy_time():
    slots, _ = slots_for(MONDAY, [busy(MONDAY, (10, 0), (11, 0))])

    assert slots == [("09:30", "10:00"), ("11:00", "11:30"), ("11:30", "12:00")]


def test_a_fully_busy_day_has_no_slots_and_says_so():
    slots, result = slots_for(MONDAY, [busy(MONDAY, (9, 0), (18, 0))])

    assert slots == [] and result.reason == "no_availability"


def test_overlapping_busy_periods_in_any_order_block_everything_they_cover():
    slots, _ = slots_for(
        MONDAY, [busy(MONDAY, (10, 15), (11, 15)), busy(MONDAY, (9, 30), (10, 30))]
    )

    assert slots == [("11:30", "12:00"), ("12:00", "12:30"), ("12:30", "13:00")]


def test_a_busy_period_inside_another_changes_nothing_extra():
    slots, _ = slots_for(
        MONDAY, [busy(MONDAY, (9, 30), (12, 0)), busy(MONDAY, (10, 0), (10, 15))]
    )

    assert slots[0] == ("12:00", "12:30")


def test_meetings_that_only_touch_a_slot_do_not_block_it():
    slots, _ = slots_for(
        MONDAY,
        [busy(MONDAY, (9, 30), (10, 0)), busy(MONDAY, (10, 30), (11, 0))],
    )

    assert slots[:2] == [("10:00", "10:30"), ("11:00", "11:30")]


def test_a_busy_period_that_started_before_opening_still_blocks_the_first_slot():
    slots, _ = slots_for(MONDAY, [busy(MONDAY, (8, 0), (9, 45))])

    assert slots[0] == ("10:00", "10:30")


def test_busy_times_given_in_another_timezone_are_compared_correctly():
    same_time_in_utc = BusyPeriod(
        on(MONDAY, 10).astimezone(UTC), on(MONDAY, 11).astimezone(UTC)
    )

    slots, _ = slots_for(MONDAY, [same_time_in_utc])

    assert slots == [("09:30", "10:00"), ("11:00", "11:30"), ("11:30", "12:00")]


def test_the_whole_working_day_is_covered_with_nothing_outside_it():
    slots, _ = slots_for(MONDAY, max_availability_slots=100)

    assert slots[0] == ("09:30", "10:00")
    assert slots[-1] == ("17:00", "17:30")  # ends exactly at closing time
    assert len(slots) == 16
    assert all(start >= "09:30" and end <= "17:30" for start, end in slots)


@pytest.mark.parametrize(
    ("duration", "last"),
    [
        (15, ("17:00", "17:15")),
        (60, ("16:30", "17:30")),
        (45, ("16:30", "17:15")),
        (240, ("13:30", "17:30")),
    ],
)
def test_a_longer_meeting_must_finish_before_closing(duration, last):
    slots, result = slots_for(MONDAY, duration=duration, max_availability_slots=100)

    assert slots[-1] == last
    assert result.duration_minutes == duration


def test_the_maximum_number_of_slots_can_be_changed():
    assert len(slots_for(MONDAY, max_availability_slots=1)[0]) == 1
    assert len(slots_for(MONDAY, max_availability_slots=5)[0]) == 5


def test_a_slot_that_would_overrun_the_end_of_a_busy_gap_is_not_offered():
    slots, _ = slots_for(
        MONDAY,
        [busy(MONDAY, (9, 30), (10, 15)), busy(MONDAY, (10, 45), (17, 30))],
        duration=30,
    )

    assert (
        slots == []
    )  # the 30 minutes between 10:15 and 10:45 do not line up with the grid


# ---- parts of the day ----------------------------------------------------------------------------


def test_morning_only_offers_slots_that_finish_by_noon():
    slots, result = slots_for(MONDAY, period="morning", max_availability_slots=100)

    assert slots[0] == ("09:30", "10:00") and slots[-1] == ("11:30", "12:00")
    assert result.preferred_period == "morning"


def test_afternoon_runs_from_noon_to_five():
    slots, _ = slots_for(MONDAY, period="afternoon", max_availability_slots=100)

    assert slots[0] == ("12:00", "12:30") and slots[-1] == ("16:30", "17:00")


def test_evening_is_the_last_half_hour_only():
    slots, _ = slots_for(MONDAY, period="evening", max_availability_slots=100)

    assert slots == [("17:00", "17:30")]


def test_a_meeting_too_long_for_the_period_gets_no_slots():
    slots, result = slots_for(MONDAY, period="evening", duration=60)

    assert slots == [] and result.reason == "no_availability"


def test_a_busy_morning_gives_nothing_for_morning_but_the_afternoon_is_still_open():
    morning_busy = [busy(MONDAY, (9, 0), (12, 0))]

    assert slots_for(MONDAY, morning_busy, period="morning")[0] == []
    assert slots_for(MONDAY, morning_busy, period="afternoon")[0][0] == (
        "12:00",
        "12:30",
    )
    assert slots_for(MONDAY, morning_busy)[0][0] == ("12:00", "12:30")


def test_the_parts_of_the_day_can_be_reconfigured():
    slots, _ = slots_for(
        MONDAY,
        period="morning",
        period_morning="10:00-11:00",
        max_availability_slots=100,
    )

    assert slots == [("10:00", "10:30"), ("10:30", "11:00")]


# ---- working days -------------------------------------------------------------------------------------


@pytest.mark.parametrize("day", [SATURDAY, SUNDAY])
def test_a_day_that_is_not_a_working_day_has_no_slots_and_never_asks_google(day):
    calls = []

    result = get_availability(
        day, now=EARLY, config=config(), busy_provider=lambda *a: calls.append(a) or []
    )

    assert result.slots == [] and result.reason == "not_working_day"
    assert calls == []


def test_working_days_come_from_the_settings_not_from_the_code():
    saturday_open = config(business_working_days="Sat")

    assert get_availability(
        SATURDAY, now=EARLY, config=saturday_open, busy_provider=lambda *a: []
    ).slots
    assert (
        get_availability(
            MONDAY, now=EARLY, config=saturday_open, busy_provider=lambda *a: []
        ).reason
        == "not_working_day"
    )


@pytest.mark.parametrize(
    "value", ["monday tuesday", "MON;tue", "Mon, Tue ,Wed", "mon,tuesday"]
)
def test_working_days_can_be_written_in_several_ways(value):
    assert len(config(business_working_days=value).working_days) >= 2


@pytest.mark.parametrize("value", [None, "", "  ", "Funday", "Mon,Xyz"])
def test_working_days_must_be_set_and_valid(value):
    with pytest.raises(AvailabilityConfigError):
        config(business_working_days=value)


# ---- the past ------------------------------------------------------------------------------------------


def test_a_past_date_has_no_slots_and_never_asks_google():
    calls = []
    now = on(MONDAY, 10)

    result = get_availability(
        MONDAY - timedelta(days=7),
        now=now,
        config=config(),
        busy_provider=lambda *a: calls.append(a) or [],
    )

    assert result.slots == [] and result.reason == "past_date" and calls == []


@pytest.mark.parametrize(
    ("now", "first"),
    [
        (on(MONDAY, 7, 0), "09:30"),  # before opening: the whole day is ahead
        (on(MONDAY, 11, 10), "11:30"),  # the 11:00 slot has already started
        (on(MONDAY, 11, 0), "11:30"),  # a slot starting right now is too late
        (on(MONDAY, 10, 59), "11:00"),
    ],
)
def test_slots_that_have_already_started_today_are_left_out(now, first):
    slots, _ = slots_for(MONDAY, now=now)

    assert slots[0][0] == first


def test_after_closing_time_today_has_nothing_left():
    slots, result = slots_for(MONDAY, now=on(MONDAY, 18, 0))

    assert slots == [] and result.reason == "no_availability"


def test_now_in_another_timezone_is_converted_to_the_business_timezone():
    now_in_utc = on(MONDAY, 11, 10).astimezone(UTC)

    assert slots_for(MONDAY, now=now_in_utc)[0][0][0] == "11:30"


def test_a_naive_now_is_refused():
    with pytest.raises(ValueError, match="timezone-aware"):
        get_availability(
            MONDAY,
            now=datetime(2026, 1, 1),
            config=config(),
            busy_provider=lambda *a: [],
        )


# ---- asking Google ---------------------------------------------------------------------------------------


def test_google_is_asked_about_opening_hours_only_in_the_business_timezone():
    asked = []

    get_availability(
        MONDAY,
        now=EARLY,
        config=config(),
        busy_provider=lambda start, end: asked.append((start, end)) or [],
    )

    assert asked == [(on(MONDAY, 9, 30), on(MONDAY, 17, 30))]
    assert all(
        t.utcoffset() == timedelta(hours=5, minutes=30) for pair in asked for t in pair
    )


@pytest.mark.parametrize(
    "failure", [CalendarApiError("down"), CalendarNotAuthorizedError("expired")]
)
def test_a_google_failure_is_raised_never_turned_into_a_free_calendar(failure):
    def broken(start, end):
        raise failure

    with pytest.raises(type(failure)):
        get_availability(MONDAY, now=EARLY, config=config(), busy_provider=broken)


# ---- bad requests and bad settings ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"preferred_period": "night"}, "preferred_period"),
        ({"duration_minutes": 5}, "duration_minutes"),
        ({"duration_minutes": 241}, "duration_minutes"),
    ],
)
def test_invalid_request_values_are_named(kwargs, field):
    with pytest.raises(AvailabilityRequestError) as error:
        get_availability(
            MONDAY, now=EARLY, config=config(), busy_provider=lambda *a: [], **kwargs
        )

    assert error.value.field == field


def test_a_date_more_than_a_year_ahead_is_refused():
    with pytest.raises(AvailabilityRequestError) as error:
        get_availability(
            date.today() + timedelta(days=400),
            now=EARLY,
            config=config(),
            busy_provider=lambda *a: [],
        )

    assert error.value.field == "requested_date"


@pytest.mark.parametrize(
    "overrides",
    [
        {"business_hours_start": "9.30"},
        {"business_hours_end": "later"},
        {"business_hours_start": "18:00"},
        {"period_morning": "09:30"},
        {"period_evening": "17:30-17:00"},
        {"google_calendar_timezone": "Not/AZone"},
        {"slot_interval_minutes": 1},
        {"demo_duration_minutes": 5},
        {"max_availability_slots": 0},
    ],
)
def test_wrong_settings_are_explained(overrides):
    with pytest.raises(AvailabilityConfigError):
        config(**overrides)


def test_the_defaults_are_the_agreed_business_rules():
    default = config()

    assert (default.opens.isoformat(), default.closes.isoformat()) == (
        "09:30:00",
        "17:30:00",
    )
    assert default.default_duration_minutes == 30
    assert default.slot_interval == timedelta(minutes=30)
    assert default.max_slots == 3
    assert default.calendar_id == "primary"
    assert str(default.timezone) == "Asia/Colombo"
    assert {
        k: (v[0].isoformat("minutes"), v[1].isoformat("minutes"))
        for k, v in default.periods.items()
    } == {
        "morning": ("09:30", "12:00"),
        "afternoon": ("12:00", "17:00"),
        "evening": ("17:00", "17:30"),
    }


# ---- the endpoint ----------------------------------------------------------------------------------------------


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(settings, "agent_api_key", SecretStr(AGENT_KEY))
    monkeypatch.setattr(settings, "business_working_days", "Mon,Tue,Wed,Thu,Fri")
    state = {"busy": [], "error": None, "asked": []}

    def fake_busy(start, end, **kwargs):
        state["asked"].append((start, end, kwargs))
        if state["error"]:
            raise state["error"]
        return state["busy"]

    monkeypatch.setattr(availability_module, "get_busy_periods", fake_busy)
    client = TestClient(main.app)
    client.state = state
    return client


def ask(client, body=None, headers=HEADERS, **fields):
    payload = {"requested_date": MONDAY.isoformat(), **fields} if body is None else body
    return client.post(URL, json=payload, headers=headers)


def test_the_endpoint_returns_up_to_three_free_slots(api):
    response = ask(api)

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["requested_date"] == MONDAY.isoformat()
    assert body["weekday"] == "Monday"
    assert body["timezone"] == "Asia/Colombo"
    assert body["duration_minutes"] == 30 and body["preferred_period"] is None
    assert body["reason"] is None
    assert [(s["start_time"], s["end_time"]) for s in body["slots"]] == [
        ("09:30", "10:00"),
        ("10:00", "10:30"),
        ("10:30", "11:00"),
    ]
    assert body["slots"][0]["start"].endswith("+05:30")  # timezone-aware on the wire


def test_the_endpoint_asks_google_about_the_configured_calendar(api):
    ask(api)

    start, end, kwargs = api.state["asked"][0]
    assert kwargs == {"calendar_id": "primary"}
    assert (start.hour, start.minute, end.hour, end.minute) == (9, 30, 17, 30)


def test_period_and_duration_are_passed_through(api):
    body = ask(api, preferred_period="Afternoon", duration_minutes=60).json()

    assert body["preferred_period"] == "afternoon" and body["duration_minutes"] == 60
    assert (
        body["slots"][0]["start_time"] == "12:00"
        and body["slots"][0]["end_time"] == "13:00"
    )


def test_a_busy_calendar_and_a_full_calendar_through_the_endpoint(api):
    api.state["busy"] = [BusyPeriod(on(MONDAY, 9, 30), on(MONDAY, 10, 30))]
    assert ask(api).json()["slots"][0]["start_time"] == "10:30"

    api.state["busy"] = [BusyPeriod(on(MONDAY, 9), on(MONDAY, 18))]
    full = ask(api)
    assert full.status_code == 200
    assert full.json()["slots"] == [] and full.json()["reason"] == "no_availability"


def test_past_and_non_working_days_are_a_normal_empty_answer(api):
    past = ask(api, requested_date="2020-01-06").json()
    weekend = ask(api, requested_date=SATURDAY.isoformat()).json()

    assert (past["slots"], past["reason"]) == ([], "past_date")
    assert (weekend["slots"], weekend["reason"]) == ([], "not_working_day")
    assert api.state["asked"] == []  # Google was not even asked


def test_the_response_has_no_private_calendar_details(api):
    api.state["busy"] = [BusyPeriod(on(MONDAY, 10), on(MONDAY, 11))]

    text = ask(api).text.lower()

    for private in (
        "summary",
        "description",
        "attendee",
        "organizer",
        "location",
        "creator",
        "title",
    ):
        assert private not in text


# ---- the endpoint: bad requests ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({}, "requested_date"),
        ({"requested_date": None}, "requested_date"),
        ({"requested_date": "23/11/2026"}, "requested_date"),
        ({"requested_date": "2026-13-45"}, "requested_date"),
        ({"requested_date": "tomorrow"}, "requested_date"),
        ({"requested_date": 20261123}, "requested_date"),
        ({"requested_date": "2026-11-23T10:00:00"}, "requested_date"),
        (
            {"requested_date": MONDAY.isoformat(), "preferred_period": "night"},
            "preferred_period",
        ),
        (
            {"requested_date": MONDAY.isoformat(), "duration_minutes": 0},
            "duration_minutes",
        ),
        (
            {"requested_date": MONDAY.isoformat(), "duration_minutes": 10},
            "duration_minutes",
        ),
        (
            {"requested_date": MONDAY.isoformat(), "duration_minutes": 241},
            "duration_minutes",
        ),
        (
            {"requested_date": MONDAY.isoformat(), "duration_minutes": "30"},
            "duration_minutes",
        ),
        (
            {"requested_date": MONDAY.isoformat(), "duration_minutes": True},
            "duration_minutes",
        ),
        (
            {"requested_date": MONDAY.isoformat(), "duration_minutes": 30.5},
            "duration_minutes",
        ),
        ({"requested_date": MONDAY.isoformat(), "calendar_id": "other"}, "calendar_id"),
    ],
)
def test_invalid_requests_are_rejected_by_field_and_never_reach_google(
    api, body, field
):
    response = ask(api, body)

    assert response.status_code == 422
    assert (
        response.json()["success"] is False
        and response.json()["error"] == "validation_error"
    )
    assert field in {item["field"] for item in response.json()["errors"]}
    assert api.state["asked"] == []


def test_a_date_too_far_ahead_is_a_validation_error(api):
    response = ask(api, requested_date=(date.today() + timedelta(days=500)).isoformat())

    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "requested_date"


def test_invalid_json_gets_the_same_plain_error_shape(api):
    response = api.post(
        URL, content="not json", headers={**HEADERS, "content-type": "application/json"}
    )

    assert response.status_code == 422 and response.json()["success"] is False


def test_validation_errors_never_repeat_what_was_sent(api):
    response = ask(api, requested_date="secret-text-here")

    assert "secret-text-here" not in response.text


# ---- the endpoint: authentication ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [{}, {"X-Agent-API-Key": ""}, {"X-Agent-API-Key": "wrong-key-0123456789abcdef"}],
)
def test_a_missing_or_wrong_agent_key_is_refused_before_anything_else(api, headers):
    response = ask(api, headers=headers)

    assert response.status_code == 401 and response.json()["error"] == "unauthorized"
    assert api.state["asked"] == []


def test_the_key_is_checked_before_the_body(api):
    assert ask(api, body={"nonsense": True}, headers={}).status_code == 401


def test_without_a_server_key_every_request_is_refused(api, monkeypatch):
    monkeypatch.setattr(settings, "agent_api_key", None)

    assert ask(api).status_code == 503


def test_the_existing_agent_key_check_is_reused():
    source = (
        Path(main.__file__).parent / "app" / "routers" / "calendar_availability.py"
    ).read_text(encoding="utf-8")

    assert "from app.security import require_agent_api_key" in source


# ---- the endpoint: failures ----------------------------------------------------------------------------------------


def test_an_unauthorized_calendar_is_a_503_not_an_empty_calendar(api):
    api.state["error"] = CalendarNotAuthorizedError(
        "expired. Run: uv run something --force"
    )

    response = ask(api)

    assert response.status_code == 503
    assert response.json()["error"] == "calendar_not_authorized"
    assert "slots" not in response.json()
    assert "uv run" not in response.text  # operator instructions are logged, not sent


def test_a_google_failure_is_a_503_not_a_free_calendar(api):
    api.state["error"] = CalendarApiError("Google Calendar is having problems.", 503)

    response = ask(api)

    assert response.status_code == 503
    assert response.json()["error"] == "calendar_unavailable"
    assert "slots" not in response.json()


def test_missing_working_days_report_that_availability_is_not_set_up(api, monkeypatch):
    monkeypatch.setattr(settings, "business_working_days", None)

    response = ask(api)

    assert (
        response.status_code == 503
        and response.json()["error"] == "calendar_not_configured"
    )
    assert api.state["asked"] == []


def test_an_unexpected_error_is_a_generic_500(api):
    api.state["error"] = RuntimeError("SECRET internal detail")

    response = ask(api)

    assert response.status_code == 500 and response.json()["error"] == "internal_error"
    assert "SECRET" not in response.text


def test_the_error_shape_matches_the_rest_of_the_api(api):
    api.state["error"] = CalendarApiError("x")

    body = ask(api).json()

    assert set(body) == {"success", "error", "message"} and body["success"] is False


# ---- scope --------------------------------------------------------------------------------------------------------


def test_the_new_code_only_reads_the_calendar():
    for path in ("app/availability.py", "app/routers/calendar_availability.py"):
        source = (Path(main.__file__).parent / path).read_text(encoding="utf-8")

        for forbidden in (
            "/events",
            "conferenceData",
            ".insert(",
            "create_event",
            "requests.put",
        ):
            assert forbidden not in source, (path, forbidden)


def test_the_availability_endpoint_is_a_single_post():
    paths = main.app.openapi()["paths"]

    assert set(paths["/api/calendar/availability"]) == {"post"}
    assert "/api/calendar/availability" in paths


def test_the_endpoint_description_is_valid_json_schema():
    json.dumps(main.app.openapi())  # building the schema must not fail
