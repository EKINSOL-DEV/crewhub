"""Switched off without its history line and then on again: nothing is open that is shut with the line. Roles and boundary on."""

import re
import sqlite3
from collections.abc import Callable
from typing import Any

import pytest

from crewhub_loops.domain import stood_then, ties
from crewhub_loops.timeutil import now_iso
from test_real_door_roles_roads import ok
from test_real_door_roles_roads import on as on
from test_real_door_roles_roads import owner as owner
from test_real_door_taken import ANN, bot, broken
from test_still import switch

MATE = "web-mate"
HERE = "crewhub-loops"
ACTIONS = ("comment.create", "ticket.edit", "ticket.transition", "attachment.create")
MADE_UP = re.compile(r"\d{4}-\d\d-\d\dT[\d:.]+Z|\b[a-z]{1,4}_[0-9A-Za-z]{8,}")


def tickets(ann: Any, owner: Any) -> dict[str, tuple[str, str]]:
    """What somebody asked the agent before the switch: by the person that is switched, and by another. It is no member, so only this lets it in."""
    made = {}
    for who, client in (("ann", ann), ("owner", owner)):
        for how in ("assigned", "named", "waited"):
            t = ok(
                client.post("/api/tickets", json={"project": HERE, "title": "T"}),
                201,
            )["ticket"]
            url = f"/api/tickets/{t['key']}"
            if how == "named":
                ok(
                    client.post(
                        url + "/comments", json={"bodyMarkdown": f"What do you say, @{MATE}?"}
                    ),
                    201,
                )
            else:
                field = "assigneeId" if how == "assigned" else "waitingOnId"
                ok(client.patch(url, json={"version": t["version"], field: MATE}))
            made[f"{how} by {who}"] = (t["id"], t["key"])
    return made


def what_is_open(door: Any, mate: Any, made: dict[str, tuple[str, str]], times: list[str]) -> Any:
    """Everything an old request still opens, by the same questions as a write, and by the write itself."""
    found: dict[str, Any] = {}
    with door.db.reading() as reader:
        for name, (ident, _) in made.items():
            for action in ACTIONS:
                found[f"{name}, {action}"] = ties.held(reader, MATE, action, ("ticket", ident))
        project = str(reader.query_one("SELECT id FROM projects WHERE slug = ?", (HERE,))["id"])
        for n, at in enumerate(times):
            for who in ("web-ann", MATE):
                found[f"{who} at {n}"] = stood_then.standing(reader, who, project, at)
                found[f"{who} removed since {n}"] = stood_then.removed_since(
                    reader, who, project, at
                )
    for name, (_, key) in made.items():
        answer = mate.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": "hi"})
        found[f"{name}, writes"] = answer.status_code
    return found


def tables(db: Any) -> dict[str, list[str]]:
    """Every table but the history, the events, and what a session notes; without times and made-up ids. So the open requests and approvals too."""
    names = [r["name"] for r in db.query("SELECT name FROM sqlite_master WHERE type = 'table'")]
    left_out = {"sessions", "audit_entries", "events"}
    return {
        n: sorted(
            MADE_UP.sub("~", str([(k, r[k]) for k in r.keys() if not k.startswith("last_")]))  # noqa: SIM118
            for r in db.query(f"SELECT * FROM {n}")  # noqa: S608
        )
        for n in names
        if n not in left_out and not n.startswith("sqlite_")
    }


def lines(db: Any) -> list[str]:
    return sorted(
        f"{r['action']} {r['target_id']} {r['outcome']}"
        for r in db.query("SELECT * FROM audit_entries")
    )


SHUT = (
    None,
    403,
    404,
    "outsider",
    "left",
)  # an account that lost admin and got it back opens less without the line, never more

type Act = Callable[[], Any]


def agent(door: Any, owner: Any) -> tuple[Act, Act]:
    return lambda: switch(door, owner, MATE, True), lambda: switch(door, owner, MATE, False)


def account(door: Any, owner: Any) -> tuple[Act, Act]:
    return (
        lambda: owner.patch(ANN, json={"disabled": True}),
        lambda: owner.patch(ANN, json={"disabled": False}),
    )


def no_admin(door: Any, owner: Any) -> tuple[Act, Act]:
    return (
        lambda: owner.patch(ANN, json={"role": "member"}),
        lambda: owner.patch(ANN, json={"role": "admin"}),
    )


def restricted(door: Any, owner: Any) -> tuple[Act, Act]:
    ok(owner.patch(ANN, json={"role": "member"}))
    giving = {"roles": [{"project": HERE, "role": "contributor"}]}

    def send(road: str, body: dict[str, Any]) -> Any:
        seen = ok(owner.post(f"{ANN}/{road}/preview", json=body))
        return owner.post(f"{ANN}/{road}", json={**body, "hash": seen["hash"]})

    return lambda: send("restriction", {}), lambda: send("conversion", giving)


def limits(door: Any, owner: Any) -> tuple[Act, Act]:
    bot(door)
    now = "SELECT revision r FROM agents WHERE principal_id = 'web-bot'"

    def put(per_hour: int, wakes: list[str]) -> Any:
        body = {"perHour": per_hour, "wakes": wakes, "revision": door.db.query_one(now)["r"]}
        return owner.put("/api/agents/web-bot/external-limits", json=body)

    return lambda: put(5, []), lambda: put(10, ["loop-lead"])


@pytest.mark.parametrize("brake", [agent, account, no_admin, restricted, limits])
def test_off_without_its_line_and_on_again_opens_nothing_more(
    on: Any, owner: Any, brake: Any
) -> None:
    mate, ann = on.key(MATE), on.session("web-ann")
    ann.headers["origin"] = on.origin
    made = tickets(ann, owner)
    off, back = brake(on, owner)
    copy = sqlite3.connect(":memory:", check_same_thread=False)
    with on.db.exclusive("a test keeps the start of both") as conn:
        conn.backup(copy)

    def through(*, line: bool) -> tuple[Any, ...]:
        with on.db.exclusive("both begin the same") as conn:
            copy.backup(conn)
        times = [now_iso()]
        clean = tables(on.db)
        before = what_is_open(on, mate, made, times)
        looked = {n for n, rows in tables(on.db).items() if rows != clean[n]}
        if line:
            assert off().is_success
        else:
            with broken(on, "audit_entries"):
                answer = off()
            assert answer.headers["x-crewhub-not-in-history"] == "1"
        times.append(now_iso())
        rows_off = tables(on.db)
        while_off = what_is_open(on, mate, made, times)
        ok(back())
        rows = {n: r for n, r in tables(on.db).items() if n not in looked}  # not what looking wrote
        times.append(now_iso())
        after = what_is_open(on, mate, made, times)
        return before, while_off, after, (rows_off, rows), lines(on.db)

    whole, without = through(line=True), through(line=False)
    assert (
        whole[0]["assigned by ann, comment.create"] and whole[0]["assigned by owner, writes"] == 201
    )
    for with_line, no_line in zip(whole[:3], without[:3], strict=True):
        more = {k: v for k, v in no_line.items() if v not in (with_line[k], *SHUT)}
        assert not more
    assert without[3] == whole[3]
    missing = list(whole[4])
    for one in without[4]:
        missing.remove(one)
    assert len(missing) == 1  # only the line itself
