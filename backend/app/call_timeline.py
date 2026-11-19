"""Durations of a call that involved a team member, derived from the call and transfer timestamps already
stored (nothing is stored twice). Pure functions, easy to test.

Definitions (all in whole seconds, None when it cannot be calculated reliably, never negative):
  total_seconds             the call record's own duration (start to end, or connection to end). None while the
                            call is in progress.
  time_to_human_seconds     call start to the moment the team member was verified connected.
  transfer_wait_seconds     transfer requested to team member connected. The assistant stays responsive during
                            this wait, so it OVERLAPS the assistant's conversation and must not be added to it.
  employee_connection_seconds  team member accepted to connected.
  human_conversation_seconds   connected to the transfer's end.

The exact moment the assistant left is NOT recorded (it follows the connection by its handoff announcement),
so no "AI conversation duration" is claimed: the timeline uses non-overlapping segments that add up to the
span from call start to the end of the human conversation.
"""

from datetime import UTC, datetime


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def seconds_between(start: datetime | None, end: datetime | None) -> int | None:
    a, b = _utc(start), _utc(end)
    if a is None or b is None or b < a:
        return None  # a missing or impossible pair is "unknown", never a negative or invented number
    return int((b - a).total_seconds())


def human_connection(transfers: list) -> object | None:
    """The transfer that really connected a team member (the latest one, if there were several)."""

    connected = [t for t in transfers if t.connected_at is not None]
    return max(connected, key=lambda t: _utc(t.connected_at)) if connected else None


def durations(call, transfers: list) -> dict:
    """Total call duration and, when a team member connected, the human-related intervals."""

    result = {
        "total_seconds": call.duration_seconds,
        "time_to_human_seconds": None,
        "transfer_wait_seconds": None,
        "employee_connection_seconds": None,
        "human_conversation_seconds": None,
        "timeline": [],
    }
    connected = human_connection(transfers)
    if connected is None:
        return result  # AI only, or no transfer ever connected: no human time is invented

    result["time_to_human_seconds"] = seconds_between(call.started_at, connected.connected_at)
    result["transfer_wait_seconds"] = seconds_between(connected.requested_at, connected.connected_at)
    result["employee_connection_seconds"] = seconds_between(connected.accepted_at, connected.connected_at)
    result["human_conversation_seconds"] = seconds_between(connected.connected_at, connected.ended_at)

    # Non-overlapping segments, so they add up to the span they cover (call start to end of the human call).
    segments = [
        ("Assistant alone", call.started_at, connected.requested_at),
        ("Waiting for a team member (assistant still responding)", connected.requested_at, connected.connected_at),
        ("Team member conversation", connected.connected_at, connected.ended_at),
    ]
    for label, start, end in segments:
        seconds = seconds_between(start, end)
        if seconds is not None:
            result["timeline"].append({"label": label, "seconds": seconds})
    return result
