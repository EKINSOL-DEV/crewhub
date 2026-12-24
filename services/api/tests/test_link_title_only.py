"""CL-853: crewhub fetches the title of a link by itself, and that write asks no role
(`role_asks.SILENT`). So it can do nothing else: only the title and the state of the link that it
was fetched for."""

from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.links import service

LINKS = "SELECT * FROM links ORDER BY id"


@pytest.fixture
def links(project_db: Any) -> Any:
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO tickets (id, project_id, number, key, title, kind, status, priority,"
            " position, body_json, body_text, created_by, created_at, updated_at, status_changed_at)"
            " VALUES ('tk_1','pr_1',1,'AL-1','T','task','backlog','normal',1,'{}','','ada','t','t','t')"
        )
        for one in ("ln_1", "ln_2"):
            conn.execute(
                "INSERT INTO links (id, ticket_id, type, ref, url, title, status, added_by,"
                " created_at) VALUES (?, 'tk_1', 'web', ?, ?, 'Old', 'open', 'ada', 't')",
                (one, one, f"https://example.org/{one}"),
            )
    return project_db


def store(db: Any, **fetched: Any) -> None:
    link = SimpleNamespace(**{"id": "ln_1", "type": "web", "ref": "ln_1", **fetched})
    me = SimpleNamespace(state=SimpleNamespace(db=db, bus=None))
    service.LinksService._store(me, link, "New", "closed", None)  # type: ignore[arg-type]


def whole(db: Any) -> dict[str, list[tuple[Any, ...]]]:
    names = [r["name"] for r in db.query("SELECT name FROM sqlite_schema WHERE type = 'table'")]
    return {n: [tuple(r) for r in db.query(f'SELECT * FROM "{n}"')] for n in names}  # noqa: S608


def test_the_fetched_title_changes_the_title_of_that_link_and_nothing_else(links: Any) -> None:
    before, rows = whole(links), [dict(r) for r in links.query(LINKS)]
    store(links)
    after = whole(links)
    changed = {n for n in after if after[n] != before[n]}
    assert changed == {"links", "events", "sqlite_sequence"}
    first, second = (dict(r) for r in links.query(LINKS))
    assert second == rows[1]
    assert {k for k in first if first[k] != rows[0][k]} == {"title", "status", "fetched_at"}
    [event] = links.query("SELECT type, actor_id FROM events")
    assert tuple(event) == ("link.updated", "system")


@pytest.mark.parametrize("since", ["gone", "another address", "another kind"])
def test_nothing_is_written_when_the_link_is_no_longer_that_link(links: Any, since: str) -> None:
    fetched = {
        "gone": {"id": "ln_9"},
        "another address": {"ref": "the old address"},
        "another kind": {"type": "github"},
    }[since]
    before = whole(links)
    store(links, **fetched)
    assert whole(links) == before
