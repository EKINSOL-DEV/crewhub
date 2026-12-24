"""CL-610.9 family (d): the seven write routes a HOST key opens, through the REAL door (`real_door`: nothing overridden, so AuthGuard and the route's own
`require_host` run). Who each route is open to: docs/route-access.txt (`host`): the machine's own key, for its OWN host id only.

    PUT  /api/hosts/{id}/report                           the machine's report
    POST /api/hosts/{id}/tasks/{task}/answer              how a plugin's task went
    POST /api/hosts/{id}/pane-work                        the pane channel's poll
    POST /api/hosts/{id}/pane-work/{work}/answer          the screen of a read
    POST /api/hosts/{id}/pane-work/{lease}/check          the lease check before a send
    POST /api/hosts/{id}/lead-starts/{request}/answer     how a lead start went
    POST /api/hosts/{id}/lead-starts/{request}/first-key  the digest of a wizard lead's first key

For each route: no credential is 401; every other class (a person of any role, the owner, every agent key, another machine's host key, a terminal login) is refused
with its real code; the machine's own key reaches the route's own answer. (`DELETE .../keys/{fingerprint}/revoke` is a person's route: test_real_door_keys.py.)

No secret may appear in an asserted expression: every request goes into a variable first and an assert reads only the response.
Denied cases run first (they change nothing), the success case last."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import hashlib
import secrets
from datetime import UTC, datetime
from typing import Any

import pytest

from crewhub_loops.ids import ID_LEN
from door_checks import credential_classes, denied, error_code
from full_schema import full_schema  # noqa: F401  (a fixture)
from owner_id import OWNER_ID

pytestmark = pytest.mark.usefixtures("full_schema")  # a 400 answer asks for the schema

TASK = (
    "ht_" + "0" * ID_LEN
)  # the shapes the guard's route table names (api/security.py): a path of any other shape is refused before routing
WORK = "pw_" + "0" * 16
LEASE = "pl_" + "A" * 22

PANE_BODY = {
    "word": "bad_values",
    "binding": {
        "lease": LEASE,
        "agent": "nobody",
        "host": "hs_x",
        "session": "s",
        "pane": "w1:p1",
        "revision": 1,
    },
}


def _report(seq: int = 1) -> dict[str, Any]:
    return {
        "v": 2,
        "seq": seq,
        "observedAt": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "doctorVersion": "crewhub-cli",
        "host": {"label": "lab", "os": "darwin", "arch": "arm64"},
        "herdr": {"installed": False},
        "docker": {"installed": False},
        "tailscale": {"installed": False},
        "tools": [],
        "folders": [],
    }


def _refused(door, *sends) -> None:  # type: ignore[no-untyped-def]
    """For each of the `sends` (one route each; the classes are made once, as a class made twice would enrol its host key twice): no credential is 401; EVERY other class is refused: the owner and the people who are not, every agent key, another machine's host key (a key opens
    its own host id only: the guard's `host_not_allowed`), a terminal login (`pairing_not_allowed`, refused by the guard before routing)."""
    owner = door.session(OWNER_ID, "admin")
    everyone = {"owner": owner, **credential_classes(door, owner)}
    for name in ("owner", "member", "another admin"):
        # a person's session is a browser: it sends the web app's Origin, so the host route's OWN refusal is what is judged (CL-642 step 2: without
        # one, the global rule answers `origin_required` first); the keys and the terminal login send none, as their programs do
        everyone[name].headers["origin"] = door.origin
    for send in sends:
        denied(send, {"anonymous": door.anonymous()}, 401, "unauthenticated")
        denied(send, everyone, 403, {}, "host_not_allowed")


def test_a_host_reports_for_itself_only(real_door) -> None:  # type: ignore[no-untyped-def]
    door, own = real_door, real_door.host_key("lab")
    path = f"/api/hosts/{own.host_id}/report"
    _refused(door, lambda c: c.put(path, json=_report()))
    other = door.host_key("other-lab")
    foreign = other.put(path, json=_report())  # the key of ANOTHER machine, for this machine's id
    assert foreign.status_code == 403
    assert error_code(foreign) == "host_not_allowed"
    bad = own.put(path, json={**_report(), "v": 3})  # a report of a version nobody speaks
    assert bad.status_code == 400
    assert error_code(bad) == "validation_error"
    done = own.put(path, json=_report())
    assert done.status_code == 204


def test_a_host_answers_a_task_of_its_own_only(real_door) -> None:  # type: ignore[no-untyped-def]
    door, own = real_door, real_door.host_key("lab")
    path = f"/api/hosts/{own.host_id}/tasks/{TASK}/answer"
    body = {"word": "ok", "version": 1, "result": {}}
    _refused(door, lambda c: c.post(path, json=body))
    wrong = own.post(path, json={"word": "not-a-word", "version": 1})  # a word nobody may send
    assert wrong.status_code == 422, wrong.text
    assert error_code(wrong) == "validation_error"
    unknown = own.post(path, json=body)  # no plugin asked this machine anything
    assert unknown.status_code == 404
    assert error_code(unknown) == "not_found"


def test_the_pane_channel_poll_is_the_hosts_own(real_door) -> None:  # type: ignore[no-untyped-def]
    door, own = real_door, real_door.host_key("lab")
    path = f"/api/hosts/{own.host_id}/pane-work"
    _refused(door, lambda c: c.post(path, json={"boot": "abcdefgh12"}))
    bad = own.post(path, json={"boot": "no"})  # a token of the wrong shape
    assert bad.status_code == 400
    assert error_code(bad) == "validation_error"
    polled = own.post(path, json={"boot": "abcdefgh12"})
    assert polled.status_code == 200
    assert polled.json() == {
        "leases": 0,
        "items": [],
    }  # nothing is open on a machine nobody opened a terminal on
    assert polled.headers["cache-control"] == "private, no-store"


def test_the_pane_channel_answer_and_check_are_the_hosts_own(real_door) -> None:  # type: ignore[no-untyped-def]
    door, own = real_door, real_door.host_key("lab")
    answer = f"/api/hosts/{own.host_id}/pane-work/{WORK}/answer"
    check = f"/api/hosts/{own.host_id}/pane-work/{LEASE}/check"
    _refused(
        door, lambda c: c.post(answer, json=PANE_BODY), lambda c: c.post(check, json={"work": WORK})
    )
    shapeless = own.post(
        answer, json={"word": "ok"}
    )  # no binding: refused before it reaches the domain
    assert shapeless.status_code == 422
    assert error_code(shapeless) == "validation_error"
    nothing = own.post(answer, json=PANE_BODY)  # no such read for this machine
    assert nothing.status_code == 404
    assert error_code(nothing) == "not_found"
    ended = own.post(check, json={"work": WORK})
    assert ended.status_code == 200
    assert ended.json() == {"word": "ended"}  # a lease that is not open is ended, never ok
    bare = own.post(check)  # the body is optional
    assert bare.status_code == 200
    assert bare.json() == {"word": "ended"}


def test_a_host_answers_and_registers_for_a_lead_start_of_its_own(real_door) -> None:  # type: ignore[no-untyped-def]
    door, own = real_door, real_door.host_key("lab")
    owner = door.session(OWNER_ID, "admin")
    door.make_agent("alpha", "lead")
    asked = owner.post("/api/agents/alpha/start-request", headers={"origin": door.origin})
    assert asked.status_code == 202
    request = asked.json()["request"]["id"]
    answer = f"/api/hosts/{own.host_id}/lead-starts/{request}/answer"
    first_key = f"/api/hosts/{own.host_id}/lead-starts/{request}/first-key"
    digest = hashlib.sha256(secrets.token_bytes(16)).hexdigest()  # made here
    _refused(
        door,
        lambda c: c.post(answer, json={"answer": "ok"}),
        lambda c: c.post(first_key, json={"digest": digest}),
    )
    unclaimed = own.post(
        answer, json={"answer": "ok"}
    )  # this machine has not read (claimed) the request yet
    assert unclaimed.status_code == 404
    assert error_code(unclaimed) == "not_found"
    claimed = own.get(f"/api/hosts/{own.host_id}/lead-starts")
    assert claimed.status_code == 200
    assert [r["id"] for r in claimed.json()["requests"]] == [request]
    wrong = own.post(answer, json={"answer": "whatever"})
    assert wrong.status_code == 400
    assert error_code(wrong) == "validation_error"
    done = own.post(answer, json={"answer": "ok"})
    assert done.status_code == 204
    again = own.post(answer, json={"answer": "ok"})  # the same word again is a retry
    assert again.status_code == 204
    other = own.post(answer, json={"answer": "no_herdr"})  # another word for an answered request
    assert other.status_code == 409
    assert error_code(other) == "conflict"
    bad = own.post(first_key, json={"digest": "nothex"})
    assert bad.status_code == 400
    assert error_code(bad) == "validation_error"
