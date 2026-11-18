"""The few LiveKit room-API calls the backend needs to end a human call safely, independent of the AI agent:
remove a participant (and revoke their token), and close a room.

LiveKit Cloud revokes a token when its holder is removed with `revoke_token_ts`: a token whose `nbf` is
earlier than that Unix time (in SECONDS) is refused when it tries to rejoin, for 10 minutes. A removal of
someone who is not in the room still revokes their token (LiveKit answers "not found", treated as success
here), which also stops a token that was issued but not used yet.

The admin token is the standard LiveKit access token (HS256 JWT), valid for one minute and scoped to the
one room. The key and secret are only read from settings and never logged.
"""

import base64
import hashlib
import hmac
import json
import logging
import time
from email.utils import parsedate_to_datetime

import requests

from app.config import settings

logger = logging.getLogger("taskforce-ai-backend")

TIMEOUT_SECONDS = 4
TOKEN_SECONDS = 60
ROOM_SERVICE = "/twirp/livekit.RoomService/"


class LiveKitAdminError(Exception):
    """A LiveKit call failed. The message holds no credentials and no response text."""


def configured() -> bool:
    secret = settings.livekit_api_secret
    return bool(
        (settings.livekit_url or "").strip()
        and (settings.livekit_api_key or "").strip()
        and secret
        and secret.get_secret_value().strip()
    )


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def admin_token(grant: dict, now: float | None = None) -> str:
    """A short-lived HS256 LiveKit access token holding exactly the given video grant."""

    assert settings.livekit_api_secret is not None and settings.livekit_api_key is not None
    issued = int(now if now is not None else time.time())
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64(
        json.dumps(
            {
                "iss": settings.livekit_api_key,
                "sub": "taskforce-backend",
                "nbf": issued - 5,
                "exp": issued + TOKEN_SECONDS,
                "video": grant,
            },
            separators=(",", ":"),
        ).encode()
    )
    signature = hmac.new(
        settings.livekit_api_secret.get_secret_value().encode(), f"{header}.{payload}".encode(), hashlib.sha256
    ).digest()
    return f"{header}.{payload}.{_b64(signature)}"


def _host() -> str:
    url = (settings.livekit_url or "").strip().rstrip("/")
    return url.replace("wss://", "https://", 1).replace("ws://", "http://", 1)


def _post(method: str, grant: dict, body: dict) -> requests.Response:
    if not configured():
        raise LiveKitAdminError("LiveKit is not configured for the backend.")
    try:
        return requests.post(
            f"{_host()}{ROOM_SERVICE}{method}",
            json=body,
            headers={"Authorization": f"Bearer {admin_token(grant)}", "Content-Type": "application/json"},
            timeout=TIMEOUT_SECONDS,
        )
    except requests.RequestException:
        raise LiveKitAdminError(f"{method}: LiveKit could not be reached.") from None


def _is_not_found(response: requests.Response) -> bool:
    """LiveKit's own "that room or participant does not exist" (a Twirp not_found). A 404 from anything
    else (a wrong address, a proxy) is NOT treated as done."""

    try:
        return response.status_code == 404 and response.json().get("code") == "not_found"
    except (ValueError, AttributeError):
        return False


def _server_time(response: requests.Response) -> int | None:
    """LiveKit's clock from its HTTP Date header, to correct for a skewed local clock."""

    try:
        return int(parsedate_to_datetime(response.headers["Date"]).timestamp())
    except (KeyError, TypeError, ValueError):
        return None


def remove_participant(room: str, identity: str) -> None:
    """Disconnect `identity` from `room` and refuse any token of theirs issued before now (Unix SECONDS).

    LiveKit requires `revoke_token_ts` to be within 60 seconds of ITS current time, so it is always computed
    here, when the call is made, and never taken from when something happened earlier (a delayed retry would
    be refused). It is one second ahead so a token refreshed in this very second is covered. If LiveKit
    rejects the value (a local clock more than a minute off), it is retried once using LiveKit's own time
    from the Date header; any other failure is an error, never counted as revoked. Safe to repeat."""

    grant = {"roomAdmin": True, "room": room}

    def attempt(cutoff: int) -> requests.Response:
        return _post("RemoveParticipant", grant, {"room": room, "identity": identity, "revokeTokenTs": cutoff})

    response = attempt(int(time.time()) + 1)
    if response.status_code == 400 and (server := _server_time(response)) is not None:
        response = attempt(server + 1)
    if response.status_code == 200 or _is_not_found(response):
        return
    raise LiveKitAdminError(f"RemoveParticipant: LiveKit refused the request (HTTP {response.status_code}).")


def delete_room(room: str) -> None:
    """Close the room for everyone still in it (they are disconnected). Safe to repeat."""

    response = _post("DeleteRoom", {"roomCreate": True}, {"room": room})
    if response.status_code == 200 or _is_not_found(response):
        return
    raise LiveKitAdminError(f"DeleteRoom: LiveKit refused the request (HTTP {response.status_code}).")
