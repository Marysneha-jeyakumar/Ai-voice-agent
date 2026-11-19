"""Ending a team member's LiveKit access from the backend, with the outstanding work kept in the database.

LiveKit itself is mocked: these tests prove WHAT the backend asks LiveKit to do, when, and what it remembers,
not that LiveKit Cloud accepted it. Real revocation is checked by hand against the real project."""

import base64
import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import pytest
from app import livekit_admin, transfer_cleanup, transfers
from app.config import settings
from app.db.models import EmployeePresence, HumanTransferRequest
from pydantic import SecretStr
from sqlalchemy import select, update
from test_transfers import HEADERS, accept, accepted, ask, connected, employee, finish, join, new_call, online, post

SECRET = "test-livekit-secret-not-real-0123456789abcdef"


@pytest.fixture(autouse=True)
def support_is_open(monkeypatch):
    """Human support hours depend on the developer's .env; these tests are about other behaviour."""
    monkeypatch.setattr(transfers, "support_open", lambda now: True)


def configure(monkeypatch):
    monkeypatch.setattr(settings, "livekit_url", "wss://example-project.livekit.cloud")
    monkeypatch.setattr(settings, "livekit_api_key", "APIkeyForTests")
    monkeypatch.setattr(settings, "livekit_api_secret", SecretStr(SECRET))
    transfer_cleanup.reset_state()


@pytest.fixture
def lk(monkeypatch, sqlite_factory):
    """LiveKit configured, with the two room calls recorded instead of sent."""

    configure(monkeypatch)

    class Recorder:
        def __init__(self):
            self.removed: list[tuple[str, str]] = []
            self.deleted: list[str] = []
            self.fail: dict[str, int] = {"remove": 0, "delete": 0}
            self.seen_state: list[tuple[str, str | None]] = []

    rec = Recorder()

    def remove(room, identity):
        with sqlite_factory() as session:  # what the database said at the moment of the LiveKit call
            row = session.scalars(select(HumanTransferRequest)).first()
            rec.seen_state.append((row.cleanup_status, row.cleanup_remaining))
        if rec.fail["remove"]:
            rec.fail["remove"] -= 1
            raise livekit_admin.LiveKitAdminError("RemoveParticipant: LiveKit could not be reached.")
        rec.removed.append((room, identity))

    def delete(room):
        if rec.fail["delete"]:
            rec.fail["delete"] -= 1
            raise livekit_admin.LiveKitAdminError("DeleteRoom: LiveKit refused the request (HTTP 500).")
        rec.deleted.append(room)

    monkeypatch.setattr(livekit_admin, "remove_participant", remove)
    monkeypatch.setattr(livekit_admin, "delete_room", delete)
    return rec


def room_of(client, call):
    return client.get(f"/api/calls/{call}", headers=HEADERS).json()["call"]["session_id"]


def row(sqlite_factory, index=0):
    with sqlite_factory() as session:
        return list(session.scalars(select(HumanTransferRequest).order_by(HumanTransferRequest.requested_at)))[index]


def patch_rows(sqlite_factory, **values):
    with sqlite_factory() as session:
        session.execute(update(HumanTransferRequest).values(**values))
        session.commit()


def run(sqlite_factory):
    with sqlite_factory() as session:
        return transfer_cleanup.reconcile(session, force=True)


def cancelled_transfer(client):
    emp, call, transfer = accepted(client)
    post(client, f"/api/transfers/{transfer}/cancel", {"call_id": call})
    return emp, call, transfer


def human_call_finished(client):
    emp, call, transfer = accepted(client)
    join(client, transfer, emp)
    connected(client, transfer, emp)
    finish(client, transfer, emp)
    return emp, call, transfer


# ---- the admin token and requests (the standard-library signing is verified here) -------------------------------------------


def decode(token):
    head, payload, signature = token.split(".")
    pad = lambda part: base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))  # noqa: E731
    expected = hmac.new(SECRET.encode(), f"{head}.{payload}".encode(), hashlib.sha256).digest()
    return json.loads(pad(head)), json.loads(pad(payload)), hmac.compare_digest(expected, pad(signature))


def test_the_admin_token_is_a_valid_short_lived_room_scoped_hs256_token(monkeypatch):
    configure(monkeypatch)
    now = 1_800_000_000

    header, claims, signature_ok = decode(livekit_admin.admin_token({"roomAdmin": True, "room": "call-abc"}, now))

    assert header == {"alg": "HS256", "typ": "JWT"} and signature_ok
    assert claims["iss"] == "APIkeyForTests" and claims["video"] == {"roomAdmin": True, "room": "call-abc"}
    assert claims["exp"] - now == 60 and claims["nbf"] <= now and SECRET not in json.dumps(claims)


def test_a_token_signed_with_another_secret_does_not_verify(monkeypatch):
    configure(monkeypatch)
    monkeypatch.setattr(settings, "livekit_api_secret", SecretStr("a-different-secret-entirely-0123456789"))

    assert decode(livekit_admin.admin_token({"roomCreate": True}, 1_800_000_000))[2] is False


class FakeResponse:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


def post_to(monkeypatch, *responses):
    """Replace the HTTP call; return the list of (url, body, headers) it received."""

    configure(monkeypatch)
    sent, queue = [], list(responses)

    def fake(url, json, headers, timeout):
        sent.append((url, json, headers))
        return queue.pop(0) if len(queue) > 1 else queue[0]

    monkeypatch.setattr("app.livekit_admin.requests.post", fake)
    return sent


def test_the_revocation_cutoff_is_computed_when_the_call_is_made_in_unix_seconds(monkeypatch):
    sent = post_to(monkeypatch, FakeResponse(200))
    before = int(time.time())

    livekit_admin.remove_participant("call-abc", "employee-t1")

    url, body, headers = sent[0]
    assert url == "https://example-project.livekit.cloud/twirp/livekit.RoomService/RemoveParticipant"
    assert (body["room"], body["identity"]) == ("call-abc", "employee-t1")
    cutoff = body["revokeTokenTs"]
    assert isinstance(cutoff, int) and before + 1 <= cutoff <= int(time.time()) + 2  # seconds, within 60 s of now
    assert decode(headers["Authorization"].removeprefix("Bearer "))[1]["video"] == {"roomAdmin": True, "room": "call-abc"}


def test_a_skewed_local_clock_is_corrected_once_from_livekits_own_time(monkeypatch):
    server_now = int(time.time()) + 600  # our clock is ten minutes behind LiveKit
    date = format_datetime(datetime.fromtimestamp(server_now, UTC), usegmt=True)
    sent = post_to(monkeypatch, FakeResponse(400, {"code": "invalid_argument"}, {"Date": date}), FakeResponse(200))

    livekit_admin.remove_participant("call-abc", "employee-t1")

    assert len(sent) == 2 and sent[1][1]["revokeTokenTs"] == server_now + 1  # retried with LiveKit's time


def test_a_second_rejection_or_one_without_a_server_time_is_an_error_never_a_success(monkeypatch):
    post_to(monkeypatch, FakeResponse(400, {"code": "invalid_argument"}, {"Date": format_datetime(datetime.now(UTC), usegmt=True)}))
    with pytest.raises(livekit_admin.LiveKitAdminError):
        livekit_admin.remove_participant("call-abc", "employee-t1")

    sent = post_to(monkeypatch, FakeResponse(400, {"code": "invalid_argument"}))
    with pytest.raises(livekit_admin.LiveKitAdminError):
        livekit_admin.remove_participant("call-abc", "employee-t1")
    assert len(sent) == 1  # nothing to correct with: no blind retry


def test_only_livekits_own_not_found_counts_as_done(monkeypatch):
    post_to(monkeypatch, FakeResponse(404, {"code": "not_found", "msg": "participant does not exist"}))
    livekit_admin.remove_participant("call-gone", "employee-x")
    livekit_admin.delete_room("call-gone")

    for bad in (FakeResponse(404), FakeResponse(404, {"code": "bad_route"}), FakeResponse(403, {"code": "permission_denied"}), FakeResponse(500), FakeResponse(429)):
        post_to(monkeypatch, bad)
        with pytest.raises(livekit_admin.LiveKitAdminError):  # a wrong address, a proxy, a refusal: NOT revoked
            livekit_admin.remove_participant("call-x", "employee-x")
        with pytest.raises(livekit_admin.LiveKitAdminError):
            livekit_admin.delete_room("call-x")


def test_delete_room_uses_the_room_create_grant(monkeypatch):
    sent = post_to(monkeypatch, FakeResponse(200))

    livekit_admin.delete_room("call-abc")

    assert sent[0][0].endswith("/DeleteRoom") and sent[0][1] == {"room": "call-abc"}
    assert decode(sent[0][2]["Authorization"].removeprefix("Bearer "))[1]["video"] == {"roomCreate": True}


def test_failures_hold_no_credentials_or_response_text(monkeypatch):
    post_to(monkeypatch, FakeResponse(500, {"msg": "secret provider text"}))

    with pytest.raises(livekit_admin.LiveKitAdminError) as error:
        livekit_admin.delete_room("call-x")

    assert "500" in str(error.value)
    for forbidden in (SECRET, "APIkeyForTests", "secret provider text"):
        assert forbidden not in str(error.value)


def test_without_credentials_nothing_is_sent(monkeypatch):
    called = []
    monkeypatch.setattr("app.livekit_admin.requests.post", lambda *a, **k: called.append(1))

    assert livekit_admin.configured() is False
    with pytest.raises(livekit_admin.LiveKitAdminError):
        livekit_admin.remove_participant("r", "i")
    assert called == []


# ---- what is persisted, and when -----------------------------------------------------------------------------------------


def test_a_closed_transfer_is_persisted_as_pending_before_livekit_is_called_then_completed(client, sqlite_factory, lk):
    emp, call, transfer = cancelled_transfer(client)

    assert lk.seen_state == [("pending", "employee")]  # the database already said what was outstanding
    saved = row(sqlite_factory)
    assert (saved.cleanup_status, saved.cleanup_remaining, saved.cleanup_error) == ("completed", None, None)
    assert saved.cleanup_attempts == 1 and saved.cleanup_last_attempt_at is not None
    assert lk.removed == [(room_of(client, call), f"employee-{transfer}")] and lk.deleted == []  # the AI conversation's room stays


def test_the_employee_identity_belongs_to_the_transfer_not_the_person(client, lk):
    emp, call, transfer = cancelled_transfer(client)

    assert lk.removed[0][1] == f"employee-{transfer}" and emp not in lk.removed[0][1]


def test_a_failed_cleanup_stays_pending_with_a_sanitized_reason_and_a_back_off(client, sqlite_factory, lk):
    lk.fail["remove"] = 1
    cancelled_transfer(client)

    saved = row(sqlite_factory)
    assert (saved.cleanup_status, saved.cleanup_remaining, saved.cleanup_attempts) == ("pending", "employee", 1)
    assert saved.cleanup_error == "employee: RemoveParticipant: LiveKit could not be reached."
    for forbidden in (SECRET, "APIkeyForTests", "Bearer"):
        assert forbidden not in saved.cleanup_error
    assert saved.cleanup_next_attempt_at is not None and run(sqlite_factory) == 0  # not retried before its time


def test_a_backend_restart_loses_nothing_the_database_still_says_what_is_outstanding(client, sqlite_factory, lk):
    lk.fail["remove"] = 1
    emp, call, transfer = cancelled_transfer(client)
    transfer_cleanup.reset_state()  # a new process: no memory at all
    patch_rows(sqlite_factory, cleanup_next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))

    assert run(sqlite_factory) == 1

    assert row(sqlite_factory).cleanup_status == "completed" and len(lk.removed) == 1


def test_a_transfer_closed_but_never_marked_is_found_by_its_closed_state(client, sqlite_factory, monkeypatch):
    emp, call, transfer = cancelled_transfer(client)  # closed while cleanup was off: nothing marked
    assert row(sqlite_factory).cleanup_status == "none"
    removed = []
    configure(monkeypatch)
    monkeypatch.setattr(livekit_admin, "remove_participant", lambda room, identity: removed.append(identity))

    run(sqlite_factory)

    assert removed == [f"employee-{transfer}"] and row(sqlite_factory).cleanup_status == "completed"


def test_cleanup_is_still_retried_when_the_transfer_ended_long_ago(client, sqlite_factory, lk):
    lk.fail["remove"] = 1
    cancelled_transfer(client)
    patch_rows(sqlite_factory, ended_at=datetime.now(UTC) - timedelta(days=3), cleanup_next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))

    assert run(sqlite_factory) == 1  # no 12-minute cut-off any more

    assert row(sqlite_factory).cleanup_status == "completed"


def test_a_delayed_retry_still_sends_a_current_valid_revocation_time(client, sqlite_factory, monkeypatch):
    emp, call, transfer = cancelled_transfer(client)
    sent = post_to(monkeypatch, FakeResponse(200))
    patch_rows(sqlite_factory, ended_at=datetime.now(UTC) - timedelta(hours=2))  # the transfer ended two hours ago

    run(sqlite_factory)

    cutoff = sent[0][1]["revokeTokenTs"]
    assert abs(cutoff - int(time.time())) <= 2  # within LiveKit's 60-second window, not two hours old
    assert sent[0][1]["identity"] == f"employee-{transfer}"


def test_partial_success_keeps_only_the_unfinished_operations_and_never_repeats_the_finished_ones(client, sqlite_factory, lk):
    lk.fail["delete"] = 1
    emp, call, transfer = human_call_finished(client)

    first = row(sqlite_factory)
    assert (first.cleanup_status, first.cleanup_remaining) == ("pending", "room")  # only the room is still outstanding
    assert len(lk.removed) == 2 and lk.deleted == []  # the employee and the customer's token were done; the room failed

    patch_rows(sqlite_factory, cleanup_next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
    removed_before = list(lk.removed)
    run(sqlite_factory)

    assert row(sqlite_factory).cleanup_status == "completed"
    assert lk.deleted == [room_of(client, call)]
    assert lk.removed == removed_before  # the finished operations were not repeated


def test_a_finished_human_call_closes_the_room_and_revokes_both_tokens(client, sqlite_factory, lk):
    emp, call, transfer = human_call_finished(client)
    room = room_of(client, call)

    assert lk.deleted == [room]
    assert [r[1] for r in lk.removed] == [f"employee-{transfer}", "web-" + room.removeprefix("call-")]
    assert row(sqlite_factory).cleanup_status == "completed"


def test_completed_cleanup_is_not_run_again(client, sqlite_factory, lk):
    cancelled_transfer(client)
    done = (len(lk.removed), len(lk.deleted), row(sqlite_factory).cleanup_attempts)

    assert run(sqlite_factory) == 0 and run(sqlite_factory) == 0

    assert (len(lk.removed), len(lk.deleted), row(sqlite_factory).cleanup_attempts) == done


def test_back_off_grows_and_is_capped_and_attempts_are_bounded(client, sqlite_factory, lk):
    assert [transfer_cleanup.backoff(n).total_seconds() for n in (1, 2, 3, 6, 7, 50)] == [15, 30, 60, 480, 900, 900]
    lk.fail["remove"] = 99
    cancelled_transfer(client)
    patch_rows(sqlite_factory, cleanup_attempts=transfer_cleanup.MAX_ATTEMPTS, cleanup_next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
    before = len(lk.removed)

    run(sqlite_factory)

    assert row(sqlite_factory).cleanup_status == "abandoned" and len(lk.removed) == before  # given up, loudly (logged)


def test_a_claimed_attempt_holds_a_lease_so_a_second_pass_does_not_repeat_it(client, sqlite_factory, monkeypatch):
    emp, call, transfer = cancelled_transfer(client)
    with sqlite_factory() as session:
        transfer_cleanup._mark_pending(session)
        first = transfer_cleanup._claim(session, datetime.now(UTC))
    with sqlite_factory() as session:
        second = transfer_cleanup._claim(session, datetime.now(UTC))

    assert len(first) == 1 and second == []  # still inside the lease
    assert row(sqlite_factory).cleanup_attempts == 1


# ---- newer assignments, the room, and what must not change ---------------------------------------------------------------


def test_a_delayed_cleanup_of_an_old_transfer_cannot_touch_the_same_employees_newer_assignment(client, sqlite_factory, lk):
    lk.fail["remove"] = 1
    emp, call, first = cancelled_transfer(client)  # its cleanup failed and is waiting
    online(client, emp)
    second = ask(client, call).json()["transfer"]["transfer_id"]  # a genuinely new attempt, same call, same person
    assert accept(client, second, emp).status_code == 200
    join(client, second, emp)
    patch_rows(sqlite_factory, cleanup_next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))

    run(sqlite_factory)  # the delayed cleanup of the FIRST transfer

    identities = [r[1] for r in lk.removed]
    assert identities == [f"employee-{first}"] and f"employee-{second}" not in identities  # a different participant
    assert lk.deleted == [] and join(client, second, emp).status_code == 200  # the new assignment still works


def test_the_room_is_never_closed_for_a_transfer_that_did_not_reach_a_handoff(client, lk):
    cancelled_transfer(client)
    emp2, call2, transfer2 = accepted(client, "emp-two")
    finish(client, transfer2, emp2)

    assert lk.deleted == []


def test_a_request_nobody_took_has_no_cleanup_state(client, sqlite_factory, lk):
    online(client, employee(client))
    ask(client, new_call(client))

    assert run(sqlite_factory) == 0 and row(sqlite_factory).cleanup_status == "none"


def test_a_lost_employee_after_handoff_ends_the_interaction_and_the_room(client, sqlite_factory, lk):
    emp, call, transfer = accepted(client)
    room = room_of(client, call)
    join(client, transfer, emp)
    connected(client, transfer, emp)
    with sqlite_factory() as session:
        session.execute(update(EmployeePresence).values(last_seen_at=datetime.now(UTC) - timedelta(seconds=90)))
        session.commit()

    client.get(f"/api/transfers/{transfer}", params={"call_id": call}, headers=HEADERS)

    assert lk.deleted == [room] and f"employee-{transfer}" in [r[1] for r in lk.removed]


def test_existing_call_finalization_is_unchanged_by_cleanup(client, sqlite_factory, lk):
    emp, call, transfer = accepted(client)
    before = client.get(f"/api/calls/{call}", headers=HEADERS).json()["call"]
    join(client, transfer, emp)
    connected(client, transfer, emp)
    client.patch(f"/api/calls/{call}", json={"outcome": "follow_up_required", "summary_status": "skipped"}, headers=HEADERS)

    finish(client, transfer, emp, "customer_left")

    done = client.get(f"/api/calls/{call}", headers=HEADERS).json()["call"]
    assert (done["status"], done["end_reason"], done["outcome"]) == ("disconnected", "participant_disconnected", "follow_up_required")
    for field in ("id", "call_reference", "started_at", "customer_id", "lead_id", "appointment_id"):
        assert done[field] == before[field], field


def test_a_cleanup_failure_never_breaks_the_transfer_api(client, lk):
    lk.fail["remove"] = 99
    emp, call, transfer = accepted(client)

    response = post(client, f"/api/transfers/{transfer}/cancel", {"call_id": call})

    assert response.status_code == 200 and response.json()["result"] == "cancelled"


def test_without_backend_credentials_everything_still_works_and_nothing_is_recorded(client, sqlite_factory):
    emp, call, transfer = accepted(client)
    join(client, transfer, emp)
    connected(client, transfer, emp)

    assert finish(client, transfer, emp).json()["result"] == "completed"
    assert row(sqlite_factory).cleanup_status == "none"  # picked up once credentials exist
    with sqlite_factory() as session:
        assert transfer_cleanup.reconcile(session, force=True) == 0
