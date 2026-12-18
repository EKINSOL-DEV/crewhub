"""CL-850 (part A): the parity test. Every catalogue row against the guard that decides it today.

The catalogue (`auth/permission_catalogue.py`) says, per action and caller kind, Y (allowed), - (refused),
C (a state or a standing decides) or O (the author only). This test sends the REAL request of each action
through the real app, in memory, as each caller kind, and fails on any difference:

* Y: the guard does not refuse the caller; -: it refuses (401 or 403);
* C or O: refused in the unfavourable state the probe builds and not refused in the favourable one.

It never reads a letter as truth: a row that differs is a bug of the catalogue (fixed there, in data only; the
guards are not changed here) or a guard to report. A row the test could not probe is in `NOT_YET_PROBED`, which
the test asserts, so a new row never joins it silently, and enforcement never starts while it is not empty.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from conftest import record_in_memory_for_module_app
from crewhub_loops.auth import permission_catalogue as cat
from crewhub_loops.auth import permission_check
from permission_parity_world import (
    ADMIN2,
    OUTSIDER,
    PROJECT,
    WHO,
    Probe,
    World,
    make_client,
    refused,
)

# The people kinds and the agent kinds a probe sends as. A builder, a reader and a service credential are
# refused by the central dependencies before any route code: one test sends all of them to every road.
PROBED = ("member", "admin", "agent", "designated_lead", "operator", "router")


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    with record_in_memory_for_module_app():  # no write-boundary database on disk (test rule 2)
        for client in make_client(tmp_path_factory.mktemp("parity")):
            yield World(client)


def soon() -> str:
    from datetime import UTC, datetime, timedelta

    return (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


COUNTER = itertools.count(1)
PROBES: dict[str, Probe] = {}
# A row whose letter is Y or - but whose probe also builds an UNFAVOURABLE state: the guard must give the same
# answer in both states, or the letter hides a condition (a doubtful row of the step 2 reviews).
BOTH_STATES: set[str] = {"ticket.reorder", "comment.delete", "ticket.link"}
# Probes whose unfavourable state is built by the probe itself: the runner does not swap the lead for an outsider.
NO_SWAP: set[str] = {"ticket.link"}


def probe(action_id: str) -> Any:
    def register(fn: Probe) -> Probe:
        PROBES[action_id] = fn
        return fn

    return register


# -- tickets --------------------------------------------------------------------------------------
@probe("ticket.create")
def _create(w: World, who: Any, good: bool) -> Any:
    return w.send(who, "POST", "/api/tickets", json={"project": PROJECT, "title": "P"})


@probe("ticket.create_done")
def _create_done(w: World, who: Any, good: bool) -> Any:
    return w.send(
        who, "POST", "/api/tickets", json={"project": PROJECT, "title": "P", "status": "done"}
    )


@probe("ticket.move_plan")
def _move_plan(w: World, who: Any, good: bool) -> Any:
    return w.move(w.ticket(), "planned", who)


@probe("ticket.move_work")
def _move_work(w: World, who: Any, good: bool) -> Any:
    return w.move(w.planned(), "in_progress", who)


@probe("ticket.close")
def _close(w: World, who: Any, good: bool) -> Any:
    return w.move(w.in_progress(), "done", who)


@probe("ticket.set_fields")
def _set_fields(w: World, who: Any, good: bool) -> Any:
    return w.patch(w.ticket(), who, priority="high")


def give(w: World, key: str, who: Any) -> None:
    """Make `who` the assignee (the favourable state of every "the assignee" condition)."""
    assert w.patch(key, WHO["admin"], assigneeId=who.id).status_code == 200


@probe("ticket.reorder")
def _reorder(w: World, who: Any, good: bool) -> Any:
    key = w.planned() if good else w.done()  # a reorder inside Done is a person's
    return w.move(key, "planned" if good else "done", who)


@probe("ticket.reject")
def _reject(w: World, who: Any, good: bool) -> Any:
    return w.move(w.in_progress(), "done", who, resolution="rejected", reason="no")


@probe("ticket.reopen")
def _reopen(w: World, who: Any, good: bool) -> Any:
    key = w.done()
    if not good:  # a rejection is never an agent's to take back
        key = w.in_progress()
        assert w.move(key, "done", resolution="rejected", reason="no").status_code == 200
    return w.move(key, "planned", who)


@probe("ticket.archive")
def _archive(w: World, who: Any, good: bool) -> Any:
    key = w.done()
    return w.send(who, "POST", f"/api/tickets/{key}/archive", json={"version": w.version(key)})


@probe("ticket.unarchive")
def _unarchive(w: World, who: Any, good: bool) -> Any:
    key = w.done()
    arch = w.admin("POST", f"/api/tickets/{key}/archive", json={"version": w.version(key)})
    assert arch.status_code == 200, arch.text
    w.changed(key)
    return w.send(who, "POST", f"/api/tickets/{key}/unarchive", json={"version": w.version(key)})


@probe("ticket.mark_ready")
def _mark_ready(w: World, who: Any, good: bool) -> Any:
    key = w.in_progress()
    return w.send(
        who,
        "POST",
        f"/api/tickets/{key}/ready-for-deploy",
        json={"version": w.version(key), "ready": True},
    )


@probe("ticket.edit_text")
def _edit_text(w: World, who: Any, good: bool) -> Any:
    key = w.ticket()
    if good and who.kind == "agent":
        give(w, key, who)
    return w.patch(key, who, title="Edited")


@probe("ticket.assign")
def _assign(w: World, who: Any, good: bool) -> Any:
    return w.patch(w.ticket(), who, assigneeId=WHO["agent"].id)


@probe("ticket.set_wait")
def _set_wait(w: World, who: Any, good: bool) -> Any:
    key = w.ticket()
    if good and who.kind == "agent":
        give(w, key, who)
    return w.patch(key, who, waitingOnId="member-a")


@probe("ticket.park")
def _park(w: World, who: Any, good: bool) -> Any:
    key = w.planned()
    if not good and who.kind == "agent":
        give(w, key, who)  # an agent never parks its own ticket
    return w.send(
        who,
        "PUT",
        f"/api/tickets/{key}/park",
        json={"version": w.version(key), "until": soon(), "reason": "later"},
    )


@probe("ticket.unpark")
def _unpark(w: World, who: Any, good: bool) -> Any:
    key = w.planned()
    parked = w.admin(
        "PUT",
        f"/api/tickets/{key}/park",
        json={"version": w.version(key), "until": soon(), "reason": "later"},
    )
    assert parked.status_code == 200, parked.text
    w.changed(key)
    return w.send(who, "DELETE", f"/api/tickets/{key}/park?version={w.version(key)}")


@probe("ticket.quick_ask")
def _quick_ask(w: World, who: Any, good: bool) -> Any:
    return w.send(who, "POST", "/api/quick-ask", json={"target": PROJECT, "text": "q"})


@probe("ticket.override_rules")
def _override_rules(w: World, who: Any, good: bool) -> Any:
    key = w.ticket()
    return w.send(who, "PUT", f"/api/tickets/{key}/rules", json={"overrides": {}, "revision": 0})


@probe("ticket.create_override_rules")
def _create_override(w: World, who: Any, good: bool) -> Any:
    return w.send(
        who,
        "POST",
        "/api/tickets",
        json={"project": PROJECT, "title": "P", "ruleOverrides": {}},
    )


# -- comments and cards ---------------------------------------------------------------------------
def comment_by(w: World, author: Any, key: str) -> str:
    made = w.send(author, "POST", f"/api/tickets/{key}/comments", json={"bodyMarkdown": "hello"})
    assert made.status_code == 201, made.text
    return str(made.json()["comment"]["id"])


@probe("comment.create")
def _comment(w: World, who: Any, good: bool) -> Any:
    return w.send(
        who, "POST", f"/api/tickets/{w.ticket()}/comments", json={"bodyMarkdown": "hello"}
    )


@probe("comment.edit_own")
def _comment_edit(w: World, who: Any, good: bool) -> Any:
    key = w.ticket()
    author = who if good else WHO["admin"]
    if who.kind == "agent" and good:
        give(w, key, who)
    cid = comment_by(w, author, key)
    return w.send(who, "PATCH", f"/api/comments/{cid}", json={"bodyMarkdown": "edited"})


@probe("comment.delete")
def _comment_delete(w: World, who: Any, good: bool) -> Any:
    key = w.ticket()
    author = who if good else (WHO["admin"] if who is not WHO["admin"] else WHO["member"])
    cid = comment_by(w, author, key)
    return w.send(who, "DELETE", f"/api/comments/{cid}")


@probe("ticket.progress")
def _progress(w: World, who: Any, good: bool) -> Any:
    key = w.ticket()
    return w.send(who, "POST", f"/api/tickets/{key}/progress", json={"text": "working"})


@probe("ticket.link")
def _link(w: World, who: Any, good: bool) -> Any:
    key = w.ticket()
    other = w.ticket()
    if not good:  # a blocker on a ticket of another project
        made = w.admin("POST", "/api/tickets", json={"project": "acme-reach", "title": "X"})
        assert made.status_code == 201, made.text
        other = str(made.json()["ticket"]["key"])
    return w.send(who, "POST", f"/api/tickets/{key}/blockers", json={"by": other})


@probe("ticket.withdraw_wait")
def _withdraw(w: World, who: Any, good: bool) -> Any:
    key = w.ticket()
    if who.kind == "agent" and good:
        give(w, key, who)  # the assignee withdraws
    asked = "member-a" if good else "member-b"  # a person withdraws a wait addressed to them
    assert w.patch(key, WHO["admin"], waitingOnId=asked).status_code == 200
    return w.send(who, "POST", f"/api/tickets/{key}/withdraw")


# -- settings and project administration (people and the owner) -----------------------------------
@probe("project.links")
def _project_links(w: World, who: Any, good: bool) -> Any:
    return w.send(
        who,
        "POST",
        f"/api/projects/{PROJECT}/links",
        json={"label": "Docs", "url": "https://example.test/docs"},
    )


@probe("settings.instance_brand")
def _brand(w: World, who: Any, good: bool) -> Any:
    return w.send(
        who, "PUT", "/api/instance/brand", json={"subtitle": "Acme", "markColour": "#112233"}
    )


@probe("settings.users")
def _users(w: World, who: Any, good: bool) -> Any:
    return w.send(
        who,
        "POST",
        "/api/users",
        json={"id": f"u-{next(COUNTER)}", "displayName": "U", "role": "member"},
    )


@probe("settings.users_admin")
def _users_admin(w: World, who: Any, good: bool) -> Any:
    return w.send(
        who,
        "POST",
        "/api/users",
        json={"id": f"a-{next(COUNTER)}", "displayName": "A", "role": "admin"},
    )


@probe("ticket.subtask")
def _subtask(w: World, who: Any, good: bool) -> Any:
    parent = w.ticket()
    if good and who.kind == "agent":
        give(w, parent, who)
    return w.send(
        who, "POST", "/api/tickets", json={"project": PROJECT, "title": "S", "parent": parent}
    )


@probe("project.reports")
def _report(w: World, who: Any, good: bool) -> Any:
    return w.send(
        who, "POST", f"/api/projects/{PROJECT}/reports", json={"title": "R", "summary": "s"}
    )


@probe("project.features")
def _features(w: World, who: Any, good: bool) -> Any:
    got = w.admin("GET", f"/api/projects/{PROJECT}/features").json()["features"]
    revision = next((f["revision"] for f in got if f["key"] == "deploy"), 0)
    return w.send(
        who,
        "PUT",
        f"/api/projects/{PROJECT}/features",
        json={"key": "deploy", "value": True, "revision": revision},
    )


@probe("settings.templates")
def _templates(w: World, who: Any, good: bool) -> Any:
    return w.send(who, "POST", "/api/ticket-templates/starters")


@probe("settings.assistant")
def _assistant(w: World, who: Any, good: bool) -> Any:
    return w.send(who, "PUT", "/api/assistant", json={})


@probe("settings.global_feature")
def _global_feature(w: World, who: Any, good: bool) -> Any:
    got = w.admin("GET", "/api/features/global/agent_write_boundary").json()["feature"]
    return w.send(
        who,
        "PUT",
        "/api/features/global/agent_write_boundary",
        json={"value": "log", "revision": got["revision"]},
    )


# -- the rows: one test per (row, caller kind), each well under 50 ms -------------------------------
def expected(action_id: str, kind: str, good: bool) -> bool:
    """True: allowed, False: refused, from the catalogue's letter and the state."""
    d = permission_check.decide(action_id, (kind,))
    if d.outcome == "conditional":
        return good  # the favourable state allows, the unfavourable refuses
    return d.outcome == "allow"


def states(action_id: str, kind: str) -> tuple[bool, ...]:
    both = cat.ceiling(action_id, kind) in "CO" or action_id in BOTH_STATES
    return (True, False) if both else (True,)


ROW_CELLS = sorted((a, k) for a in PROBES for k in PROBED)


@pytest.mark.parametrize(("action_id", "kind"), ROW_CELLS, ids=[f"{a}-{k}" for a, k in ROW_CELLS])
def test_a_row_against_its_guard(world: World, action_id: str, kind: str) -> None:
    """One catalogue cell through the real route: the guard refuses (401 or 403) exactly where the letter says,
    in the favourable and (where the letter or the probe says so) the unfavourable state."""
    wrong = []
    for good in states(action_id, kind):
        who = WHO[kind]
        if not good and action_id not in NO_SWAP:
            who = {"designated_lead": OUTSIDER, "admin": ADMIN2}.get(kind, who)
        response = PROBES[action_id](world, who, good)
        if not refused(response) and response.status_code >= 300:
            # neither a refusal nor a success: the request proves nothing about the guard
            wrong.append((good, "INCONCLUSIVE", response.status_code, response.text[:160]))
        elif (not refused(response)) != expected(action_id, kind, good):
            wrong.append((good, cat.ceiling(action_id, kind), response.status_code))
    assert not wrong, f"{action_id} {kind}: {wrong}"


# -- the three boundary modes: the agent-open rows (the step 2 reviews' doubtful rows) --------------
AGENT_Y_FAMILY = (
    "ticket.create",
    "ticket.move_plan",
    "ticket.move_work",
    "ticket.set_fields",
    "ticket.assign",
    "ticket.unpark",
    "comment.create",
    "project.reports",
)
MODES = ("off", "log", "on")
# `off` and `log` refuse nothing; `on` asks for STANDING in the project: a member, its designated lead or an
# operator pass; any other agent (a router too) is refused with the 404 of a missing target. The catalogue's letters
# describe `off` and `log`; this is the `on` mode (auth/write_boundary.py `judge`).
STANDING_KINDS = ("agent", "designated_lead", "operator")
MODE_CELLS = [
    (a, k)
    for a in AGENT_Y_FAMILY
    for k in ("agent", "router", "designated_lead", "operator")
    if not (
        a == "ticket.unpark" and k == "router"
    )  # a router never unparks (a role), in every mode
]


def set_mode(w: World, mode: str) -> None:
    if not w.mode_revision:
        got = w.admin("GET", "/api/features/global/agent_write_boundary").json()["feature"]
        w.mode_revision = int(got["revision"])
    done = w.admin(
        "PUT",
        "/api/features/global/agent_write_boundary",
        json={"value": mode, "revision": w.mode_revision},
    )
    assert done.status_code == 200, done.text
    w.mode_revision = int(done.json()["feature"]["revision"])


MODE_CASES = [(a, k, m) for a, k in MODE_CELLS for m in MODES]


@pytest.mark.parametrize(
    ("action_id", "kind", "mode"), MODE_CASES, ids=[f"{a}-{k}-{m}" for a, k, m in MODE_CASES]
)
def test_an_agent_open_row_under_a_boundary_mode(
    world: World, action_id: str, kind: str, mode: str
) -> None:
    try:
        set_mode(world, mode)
        response = PROBES[action_id](world, WHO[kind], True)
    finally:
        set_mode(world, "log")
    assert response.status_code < 300 or response.status_code in (403, 404), (
        action_id,
        kind,
        mode,
        "INCONCLUSIVE",
        response.status_code,
    )
    want = mode != "on" or kind in STANDING_KINDS
    assert (response.status_code < 300) == want, (action_id, kind, mode, response.status_code)


# -- the credentials no route lets in: builder, service and the admin key ---------------------------
# `reader` is judged inside `current_principal` (the authentication layer: an exact table of routes), which this
# test replaces by a principal; its cells are in the not-yet-probed list, and the real-door tests of the suite
# (`door_checks`) cover it.
CENTRAL = ("builder", "service", "admin_key")


def first_road(action_id: str) -> tuple[str, str] | None:
    for (method, template), acts in cat.ROADS.items():
        if action_id in acts:
            return method, template
    return None


CENTRAL_CELLS = sorted(
    (a.id, k)
    for a in cat.actions(status="existing")
    if first_road(a.id) is not None
    for k in CENTRAL
    if cat.ceiling(a.id, k)
    == "-"  # an admin key's conditional rows (a delegation) are not built here
)


@pytest.mark.parametrize(
    ("action_id", "kind"), CENTRAL_CELLS, ids=[f"{a}-{k}" for a, k in CENTRAL_CELLS]
)
def test_a_credential_that_only_reads_or_serves_is_refused(
    world: World, action_id: str, kind: str
) -> None:
    import re

    method, template = first_road(action_id) or ("", "")
    response = world.send(WHO[kind], method, re.sub(r"\{[^}]+\}", "x", template), json={})
    assert refused(response), (action_id, kind, method, template, response.status_code)


# -- what is NOT probed: asserted, so a new row or kind never joins it silently ---------------------
ALL_KINDS = cat.kinds()
UNPROBED_FILE = Path(__file__).with_name("permission_parity_unprobed.txt")


def unprobed_cells() -> list[str]:
    done = set(ROW_CELLS) | set(CENTRAL_CELLS)
    return sorted(
        f"{a.id} {kind}" for a in cat.ACTIONS for kind in ALL_KINDS if (a.id, kind) not in done
    )


def test_the_unprobed_cells_are_exactly_the_listed_ones() -> None:
    """Every (action, caller kind) cell is probed or listed in `permission_parity_unprobed.txt`, at the boundary
    mode `log` (the agent-open rows are probed in all three modes above). A new row, a new kind or a lost probe
    changes the list and fails here until the file says so."""
    listed = set(UNPROBED_FILE.read_text().split("\n")) - {""} if UNPROBED_FILE.exists() else set()
    now = set(unprobed_cells())
    new, gone = sorted(now - listed), sorted(listed - now)
    assert not new and not gone, (
        f"{len(new)} unprobed cells are not listed (first: {new[:3]}); {len(gone)} listed cells are "
        f"probed now (first: {gone[:3]}). Rewrite tests/permission_parity_unprobed.txt from unprobed_cells()."
    )


def test_nothing_enforces_while_a_cell_is_unprobed() -> None:
    assert not (permission_check.ENFORCING and unprobed_cells())
