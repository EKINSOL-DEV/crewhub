"""CL-610.9 batch 3 (server setting): POST /api/projects/{slug}/start/report through the REAL door (`real_door`: nothing overridden). Open to the OWNER
only, as the owner's terminal login (`crewhub lead new` reports with it) or as the owner's web session WITH an Origin (`require_owner_or_login`);
docs/route-access.txt: guard `require_owner_or_login`, `terminal-login`, write-boundary `person-only`, mounted in every setting.

No secret appears in an asserted expression: every request goes into a variable first and an assert reads only the response.
Denied cases run first (they change nothing), the success case last."""

# ruff: noqa: E731  (a one-line `send` per route reads better than a def each)

import os

from door_checks import credential_classes, denied, error_code
from owner_id import OWNER_ID


def _world(door):  # type: ignore[no-untyped-def]
    """The owner, a project that starts from a repo (made by the product's own `POST /api/projects` with `startFrom`, which records the start, its repo
    row and the `project.start.set` audit row) and every other class."""
    owner = door.session(OWNER_ID, "admin")
    refused = credential_classes(
        door, owner, terminal_login=False
    )  # first: the project's lead is one of them
    body = {
        "slug": "demo-start",
        "key": "DMS",
        "name": "Demo start",
        "leadId": "boss",
        "rootFolder": os.environ["CHL_AGENT_HOME"] + "/demo",
        "startFrom": {"repo": "acme/demo"},
    }
    made = owner.post("/api/projects", json=body, headers={"origin": door.origin})
    assert made.status_code == 201, made.text[:200]
    return owner, refused


def test_a_start_report_is_refused_to_everyone_but_the_owner(real_door) -> None:  # type: ignore[no-untyped-def]
    """No credential: 401 `unauthenticated`. Every key class (an agent key, the lead's admin-scope key too), a member and another admin: 403
    `owner_only` (the dependency's own refusal; a host key is stopped by the guard first, `host_not_allowed`). The owner's web session WITHOUT an
    Origin: 403 `origin_required` (a write that stands for a click)."""
    door, origin = real_door, {"origin": real_door.origin}
    owner, refused = _world(door)
    report = lambda c, h=origin: c.post(
        "/api/projects/demo-start/start/report", json={"word": "not_empty"}, headers=h
    )
    denied(report, {"anonymous": door.anonymous()}, 401, "unauthenticated")
    denied(report, refused, 403, {"host key": "host_not_allowed"}, default="owner_only")
    no_origin = report(owner, {})
    assert no_origin.status_code == 403
    assert error_code(no_origin) == "origin_required"


def test_the_owner_reports_a_start_with_a_session_or_a_terminal_login(real_door) -> None:  # type: ignore[no-untyped-def]
    """The class the route IS open to: the owner's web session with an Origin (200, the report is stored) and the owner's terminal login (200, no
    Origin needed). A second report is allowed until the clone is `cloned`."""
    door, origin = real_door, {"origin": real_door.origin}
    owner, _ = _world(door)
    terminal = door.login(owner)
    send = lambda c, h=origin: c.post(
        "/api/projects/demo-start/start/report", json={"word": "not_empty"}, headers=h
    )
    by_login = send(terminal, {})  # a terminal login sends no Origin
    assert by_login.status_code == 200
    assert by_login.json()["start"]["word"] == "not_empty"
    by_session = send(owner)
    assert by_session.status_code == 200
    assert by_session.json()["start"]["state"] == "stopped"
