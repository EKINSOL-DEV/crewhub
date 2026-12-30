"""CL-965: only old events of a type that may go are removed, in small steps. In memory."""

import re
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.contracts.events import EVENT_TYPES
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import event_cleanup, tickets
from crewhub_loops.domain.event_cleanup import MAY_GO, EventCleanup, step
from crewhub_loops.timeutil import iso_after

HINT = "lane-watch.updated"
ROOT = Path(__file__).resolve().parents[3]
# Where the name of a type that may go stands today: its contract, who may see it when it is sent, the one that sends it, and the rule
# itself. None of them reads an old one. ANOTHER file that names it can lean on it: then it may not go any more, or this list says why.
KNOWN = {"contracts/events.py", "domain/event_visibility.py", "domain/hook_events.py", "domain/lanes.py", "domain/event_cleanup.py"}  # fmt: skip


def put(db: Database, days: float, type: str = HINT, **more: Any) -> int:
    row = {"ts": iso_after(-days * 86_400), "type": type, "actor_id": "leader", "payload": "{}", **more}  # fmt: skip
    with db.write() as conn:
        names, marks = ", ".join(row), ", ".join("?" * len(row))
        done = conn.execute(f"INSERT INTO events ({names}) VALUES ({marks})", tuple(row.values()))
        return int(done.lastrowid or 0)


def there(db: Database) -> list[int]:
    return [int(r["seq"]) for r in db.query("SELECT seq FROM events ORDER BY seq")]


def test_only_an_old_hint_that_nothing_points_at_goes(project_db: Database) -> None:
    db = project_db
    project = db.query_one("SELECT id FROM projects")["id"]  # type: ignore[index]
    ticket = tickets.create_ticket(db, None, actor_id="ada", project="alpha", title="t")["id"]
    before = there(db)
    stay = [put(db, 400, t) for t in sorted(EVENT_TYPES) if t not in MAY_GO]
    old = [put(db, 8), put(db, 400)]
    told = put(db, 400)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO deliveries (id, event_seq, recipient_id, ticket_id, reason, state, created_at, updated_at)"
            " VALUES ('dl_1', ?, 'leader', ?, 'mention', 'obsolete', 'x', 'x')",
            (told, ticket),
        )
    stay += [told, put(db, 400, project_id=project), put(db, 6), put(db, 400)]  # last: the newest
    assert step(db, HINT) == len(old)
    assert there(db) == before + stay
    assert put(db, 0) > max(stay)  # a number is never used again


def test_small_steps_and_then_an_hour_of_rest(
    project_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(event_cleanup, "STEP", 2)
    now = [0.0]
    seen = there(project_db)
    old = [put(project_db, 9) for _ in range(5)]
    last = put(project_db, 0)
    cleanup = EventCleanup(project_db, lambda: now[0])
    left = []
    for _ in range(4):
        cleanup.tick()
        left.append(len(there(project_db)) - len(seen) - 1)
    assert left == [3, 1, 0, 0]
    with project_db.write() as conn:
        conn.execute("UPDATE events SET ts = ? WHERE seq = ?", (iso_after(-9 * 86_400), last))
    put(project_db, 0)
    cleanup.tick()
    assert last in there(project_db)
    now[0] += event_cleanup.IDLE_S
    cleanup.tick()
    assert last not in there(project_db) and not set(old) & set(there(project_db))


def test_nothing_else_leans_on_a_type_that_may_go() -> None:
    """The rule: every other type stays for ever. See `KNOWN` above for what to do when this fails."""
    assert set(MAY_GO) == {HINT} and set(MAY_GO) <= set(EVENT_TYPES)
    source = ROOT / "services/api/src/crewhub_loops"
    files = [*source.rglob("*.py"), *source.rglob("*.sql"), *(ROOT / "plugins").rglob("*.py"), *(ROOT / "clients").rglob("*.py")]  # fmt: skip
    web = [p for p in (ROOT / "apps/web/src").rglob("*.ts*") if ".generated." not in p.name]
    named = re.compile("|".join(re.escape(name) for name in MAY_GO))
    found = {p for p in (*files, *web) if named.search(p.read_text("utf-8"))}
    assert {
        str(p.relative_to(source)) if p.is_relative_to(source) else str(p) for p in found
    } == KNOWN
