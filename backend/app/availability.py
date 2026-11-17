"""Which demonstration times are free.

Looks at your Google Calendar (busy times only, through app/google_calendar.py) and
offers the first few free slots inside business hours. It only READS availability:
nothing is booked, held or reserved, and no calendar event is created.

All the business rules come from settings (see app/config.py and the README):
working hours, working days, slot length and interval, the parts of the day and how many
slots to offer. The working days are deliberately not assumed: until they are set, the
calculation refuses to run instead of guessing.
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import Settings, settings
from app.google_calendar import BusyPeriod, get_busy_periods

logger = logging.getLogger("taskforce-ai-backend")

PERIODS = ("morning", "afternoon", "evening")
MIN_DURATION_MINUTES = 15
MAX_DURATION_MINUTES = 240
MAX_DAYS_AHEAD = 365

WEEKDAYS = {
    "mon": 0, "monday": 0, "tue": 1, "tuesday": 1, "wed": 2, "wednesday": 2,
    "thu": 3, "thursday": 3, "fri": 4, "friday": 4, "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}  # fmt: skip

BusyProvider = Callable[[datetime, datetime], Sequence[BusyPeriod]]


class AvailabilityConfigError(Exception):
    """The availability settings are missing or wrong. The message says which."""


class AvailabilityRequestError(ValueError):
    """The request itself is not acceptable (for example a date too far ahead)."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


@dataclass(frozen=True)
class AvailabilityConfig:
    timezone: ZoneInfo
    opens: time
    closes: time
    working_days: frozenset[int]
    slot_interval: timedelta
    default_duration_minutes: int
    max_slots: int
    periods: dict[str, tuple[time, time]]
    calendar_id: str

    @classmethod
    def from_settings(cls, source: Settings | None = None) -> "AvailabilityConfig":
        source = source or settings

        try:
            timezone = ZoneInfo(source.google_calendar_timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise AvailabilityConfigError(
                f"GOOGLE_CALENDAR_TIMEZONE {source.google_calendar_timezone!r} is not a timezone"
            ) from None

        opens = _parse_time("BUSINESS_HOURS_START", source.business_hours_start)
        closes = _parse_time("BUSINESS_HOURS_END", source.business_hours_end)
        if opens >= closes:
            raise AvailabilityConfigError(
                "BUSINESS_HOURS_START must be before BUSINESS_HOURS_END"
            )

        if (
            source.slot_interval_minutes < 5
            or source.demo_duration_minutes < MIN_DURATION_MINUTES
        ):
            raise AvailabilityConfigError(
                "SLOT_INTERVAL_MINUTES must be at least 5 and DEMO_DURATION_MINUTES at least 15"
            )
        if source.max_availability_slots < 1:
            raise AvailabilityConfigError("MAX_AVAILABILITY_SLOTS must be at least 1")

        periods = {
            "morning": _parse_period("PERIOD_MORNING", source.period_morning),
            "afternoon": _parse_period("PERIOD_AFTERNOON", source.period_afternoon),
            "evening": _parse_period("PERIOD_EVENING", source.period_evening),
        }

        return cls(
            timezone=timezone,
            opens=opens,
            closes=closes,
            working_days=_parse_working_days(source.business_working_days),
            slot_interval=timedelta(minutes=source.slot_interval_minutes),
            default_duration_minutes=source.demo_duration_minutes,
            max_slots=source.max_availability_slots,
            periods=periods,
            calendar_id=source.google_calendar_id,
        )


def _parse_time(name: str, value: str) -> time:
    try:
        return time.fromisoformat(value.strip())
    except ValueError:
        raise AvailabilityConfigError(
            f"{name} must look like 09:30, not {value!r}"
        ) from None


def _parse_period(name: str, value: str) -> tuple[time, time]:
    start, separator, end = value.partition("-")
    if not separator:
        raise AvailabilityConfigError(
            f"{name} must look like 09:30-12:00, not {value!r}"
        )

    first, last = _parse_time(name, start), _parse_time(name, end)
    if first >= last:
        raise AvailabilityConfigError(f"{name} must start before it ends")

    return first, last


def _parse_working_days(value: str | None) -> frozenset[int]:
    if value is None or not value.strip():
        raise AvailabilityConfigError(
            "BUSINESS_WORKING_DAYS is not set. List the days demonstrations can be held, "
            "for example Mon,Tue,Wed,Thu,Fri"
        )

    days = set()
    for name in value.replace(";", ",").replace(" ", ",").split(","):
        if not name:
            continue
        if name.lower() not in WEEKDAYS:
            raise AvailabilityConfigError(
                f"BUSINESS_WORKING_DAYS has an unknown day {name!r}; use Mon,Tue,Wed,Thu,Fri,Sat,Sun"
            )
        days.add(WEEKDAYS[name.lower()])

    return frozenset(days)


@dataclass(frozen=True)
class Slot:
    start: datetime
    end: datetime


@dataclass(frozen=True)
class Availability:
    requested_date: date
    timezone: str
    duration_minutes: int
    preferred_period: str | None
    slots: list[Slot]
    # Why there are no slots: past_date, not_working_day or no_availability.
    reason: str | None


def find_slots(
    day: date,
    busy: Sequence[BusyPeriod],
    config: AvailabilityConfig,
    duration_minutes: int,
    preferred_period: str | None,
    now: datetime,
) -> list[Slot]:
    """The first free slots on one working day, earliest first.

    A slot must start after `now`, lie completely inside business hours and (if a part
    of the day was asked for) inside that part, and must not overlap any busy period.
    A slot that starts exactly when a busy period ends is fine.
    """

    zone = config.timezone
    opens = datetime.combine(day, config.opens, tzinfo=zone)
    closes = datetime.combine(day, config.closes, tzinfo=zone)
    window_start, window_end = opens, closes

    if preferred_period is not None:
        period_start, period_end = config.periods[preferred_period]
        window_start = max(opens, datetime.combine(day, period_start, tzinfo=zone))
        window_end = min(closes, datetime.combine(day, period_end, tzinfo=zone))

    duration = timedelta(minutes=duration_minutes)
    slots: list[Slot] = []
    start = opens  # The grid of start times begins when the business opens.

    while start + duration <= closes and len(slots) < config.max_slots:
        end = start + duration
        fits = start >= window_start and end <= window_end
        in_future = start > now
        free = not any(start < b.end and b.start < end for b in busy)

        if fits and in_future and free:
            slots.append(Slot(start=start, end=end))

        start += config.slot_interval

    return slots


def get_availability(
    requested_date: date,
    preferred_period: str | None = None,
    duration_minutes: int | None = None,
    *,
    now: datetime | None = None,
    config: AvailabilityConfig | None = None,
    busy_provider: BusyProvider | None = None,
) -> Availability:
    """Free demonstration slots on a date.

    Raises AvailabilityConfigError (settings), AvailabilityRequestError (bad request) or a
    CalendarError (Google could not be read). A Google failure is NEVER turned into an
    empty list: an empty list means the calendar was read and there is nothing free.
    """

    config = config or AvailabilityConfig.from_settings()
    duration = duration_minutes or config.default_duration_minutes

    if preferred_period is not None and preferred_period not in PERIODS:
        raise AvailabilityRequestError(
            "preferred_period", f"Use one of: {', '.join(PERIODS)}."
        )
    if not MIN_DURATION_MINUTES <= duration <= MAX_DURATION_MINUTES:
        raise AvailabilityRequestError(
            "duration_minutes",
            f"Use a length between {MIN_DURATION_MINUTES} and {MAX_DURATION_MINUTES} minutes.",
        )

    now = now or datetime.now(config.timezone)
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    now = now.astimezone(config.timezone)
    today = now.date()

    if requested_date > today + timedelta(days=MAX_DAYS_AHEAD):
        raise AvailabilityRequestError(
            "requested_date", f"Choose a date within the next {MAX_DAYS_AHEAD} days."
        )

    def result(slots: list[Slot], reason: str | None) -> Availability:
        return Availability(
            requested_date=requested_date,
            timezone=str(config.timezone),
            duration_minutes=duration,
            preferred_period=preferred_period,
            slots=slots,
            reason=reason,
        )

    if requested_date < today:
        return result([], "past_date")

    if requested_date.weekday() not in config.working_days:
        return result([], "not_working_day")

    opens = datetime.combine(requested_date, config.opens, tzinfo=config.timezone)
    closes = datetime.combine(requested_date, config.closes, tzinfo=config.timezone)

    provider = busy_provider or (
        lambda start, end: get_busy_periods(start, end, calendar_id=config.calendar_id)
    )
    busy = provider(
        opens, closes
    )  # May raise a CalendarError: deliberately not caught.

    slots = find_slots(requested_date, busy, config, duration, preferred_period, now)

    return result(slots, None if slots else "no_availability")


def check_slot(
    start: datetime,
    duration_minutes: int | None = None,
    *,
    now: datetime | None = None,
    config: AvailabilityConfig | None = None,
    busy_provider: BusyProvider | None = None,
) -> tuple[bool, str | None]:
    """Is exactly this slot still offered by get_availability()?

    Uses the same rules and the same calendar read, so booking can never accept a
    time that availability would not have offered. Returns (True, None), or
    (False, reason) where reason is past_date, not_working_day or slot_unavailable
    (busy, outside business hours, not on the slot grid, or already started).
    """

    config = config or AvailabilityConfig.from_settings()
    if start.tzinfo is None:
        raise ValueError("start must be timezone-aware")

    local = start.astimezone(config.timezone)
    result = get_availability(
        local.date(),
        None,
        duration_minutes,
        now=now,
        config=replace(config, max_slots=1000),
        busy_provider=busy_provider,
    )

    if any(slot.start == local for slot in result.slots):
        return True, None

    if result.reason in ("past_date", "not_working_day"):
        return False, result.reason

    return False, "slot_unavailable"
