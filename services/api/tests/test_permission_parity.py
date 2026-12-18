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

from collections.abc import Iterator
from typing import Any

import pytest
from conftest import record_in_memory_for_module_app
from permission_parity_world import (
    OUTSIDER,
    PROJECT,
    WHO,
    Probe,
    World,
    as_,
    make_client,
    refused,
)

from crewhub_loops.auth import permission_catalogue as cat
from crewhub_loops.auth import permission_check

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


PROBES: dict[str, Probe] = {}
# A row whose letter is Y or - but whose probe also builds an UNFAVOURABLE state: the guard must give the same
# answer in both states, or the letter hides a condition (a doubtful row of the step 2 reviews).
BOTH_STATES: set[str] = {"ticket.reorder"}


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
    return w.send(who, "DELETE", f"/api/tickets/{key}/park?version={w.version(key)}")


@probe("ticket.quick_ask")
def _quick_ask(w: World, who: Any, good: bool) -> Any:
    return w.send(who, "POST", "/api/quick-ask", json={"project": PROJECT, "text": "q"})


@probe("ticket.override_rules")
def _override_rules(w: World, who: Any, good: bool) -> Any:
    key = w.ticket()
    return w.send(who, "PUT", f"/api/tickets/{key}/rules", json={"version": w.version(key)})


@probe("ticket.create_override_rules")
def _create_override(w: World, who: Any, good: bool) -> Any:
    return w.send(
        who,
        "POST",
        "/api/tickets",
        json={"project": PROJECT, "title": "P", "ruleOverrides": {}},
    )


def kinds_of(action_id: str) -> tuple[str, ...]:
    return PROBED


def expected(action_id: str, kind: str, good: bool) -> bool | None:
    """True: allowed, False: refused, None: not decided by letters alone for this state."""
    d = permission_check.decide(action_id, (kind,))
    if d.outcome == "allow":
        return True
    if d.outcome == "deny":
        return False
    return good  # conditional: the favourable state allows, the unfavourable refuses


def differences(world: World, prefix: str) -> list[tuple[Any, ...]]:
    wrong: list[tuple[Any, ...]] = []
    for action_id in [a for a in PROBES if a.startswith(prefix)]:
        for kind in kinds_of(action_id):
            for good in (True, False) if cat.ceiling(action_id, kind) in "CO" or action_id in BOTH_STATES else (True,):
                try:
                    who = OUTSIDER if kind == "designated_lead" and not good else WHO[kind]
                    response = PROBES[action_id](world, who, good)
                except AssertionError as broken:
                    wrong.append((action_id, kind, good, "PROBE BROKEN", str(broken)[:200]))
                    continue
                got = not refused(response)
                if got != expected(action_id, kind, good):
                    wrong.append(
                        (action_id, kind, good, cat.ceiling(action_id, kind), response.status_code)
                    )
    return wrong


def test_the_ticket_rows(world: World) -> None:
    wrong = differences(world, "ticket.")
    assert not wrong, "\n".join(map(str, wrong))
