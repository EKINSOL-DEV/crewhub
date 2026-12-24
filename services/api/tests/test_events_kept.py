"""CL-853: who could work in a project at an earlier moment is read from the events (`stood_then`,
`ties`, `boundary_list`), so no event is ever removed or changed, and they are found by their type."""

import os
import re
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.domain import boundary_list, stood_then, ties

ROOT = Path(__file__).resolve().parents[3]
PLACES = {"services/api/src": 500, "scripts": 30, "plugins": 10}
# Between two words: white space, also over the end of a piece of text ("DELETE " "FROM events").
_ = r"(?:\s|[\"']\s*\n\s*f?[\"'])+"
TOUCHES = re.compile(
    rf"(?:DELETE{_}FROM|UPDATE(?:{_}OR{_}\w+)?|REPLACE{_}INTO|DROP{_}TABLE(?:{_}IF{_}EXISTS)?"
    rf"|ALTER{_}TABLE){_}(?:main\.)?[\"'`\[]?$".encode(),
    re.I,
)
# CL-965: this ONE statement, in this one file. What it may take is held by test_event_cleanup.py.
OLD_HINTS = b'f"DELETE FROM events WHERE seq IN ({_OLDEST})"'
WHY = (
    "An event is removed or changed here. The project roles read in the events who was the lead of"
    " a project and who asked an agent something. Without an old event an agent that was taken out"
    " can get back what it had, and somebody who may not let it in can seem to be one who may."
    " Keep the events, or first change `stood_then`, `ties` and `boundary_list`."
)


def _read(file: str) -> bytes:
    text = Path(file).read_bytes()
    if file.endswith("services/api/src/crewhub_loops/domain/event_cleanup.py"):
        text = text.replace(OLD_HINTS, b"", 1)
    return text


def _touched(text: bytes) -> bool:
    """What stands right before each `events`: that is far quicker than to look for the verbs."""
    return any(
        TOUCHES.search(text[max(0, name.start() - 80) : name.start()])
        for name in re.finditer(rb"(?:events|EVENTS)\b", text)
    )


@pytest.mark.parametrize(("place", "least"), PLACES.items())
def test_no_event_is_ever_removed_or_changed(place: str, least: int) -> None:
    files = [
        os.path.join(folder, name)
        for folder, _dirs, names in os.walk(ROOT / place)
        if "node_modules" not in folder
        for name in names
        if name.endswith((".py", ".sql", ".sh"))
    ]
    assert len(files) >= least  # it really looked
    found = [os.path.relpath(f, ROOT) for f in files if _touched(_read(f))]
    assert not found, f"{WHY} Found in: {', '.join(found)}"


@pytest.mark.parametrize(
    ("text", "touched"),
    [
        ('"DELETE FROM events WHERE ts < ?"', True),
        ('"DELETE "\n    "FROM events"', True),
        ("delete from main.events;", True),
        ("UPDATE events SET actor_id = ?", True),
        ("INSERT OR REPLACE INTO events (seq) VALUES (1)", True),
        ("ALTER TABLE events RENAME TO old", True),
        ("DROP TABLE IF EXISTS events", True),
        ("INSERT INTO events (ts) VALUES (?)", False),
        ("DELETE FROM restriction_events", False),
        ("DELETE FROM events_seen", False),
        ("SELECT ts FROM events", False),
    ],
)
def test_the_guard_sees_the_ways_to_do_it(text: str, touched: bool) -> None:
    assert _touched(text.encode()) is touched


def test_the_events_are_found_by_their_type_and_not_by_walking_through_a_project(
    project_db: Any,
) -> None:
    plans = []

    class Reader:
        def _seen(self, sql: str, args: Any) -> None:
            if "FROM events" in sql:
                rows = project_db.query(f"EXPLAIN QUERY PLAN {sql}", args)
                plans.append(" ".join(r["detail"] for r in rows))

        def query(self, sql: str, args: Any = ()) -> Any:
            self._seen(sql, args)
            return project_db.query(sql, args)

        def query_one(self, sql: str, args: Any = ()) -> Any:
            self._seen(sql, args)
            return project_db.query_one(sql, args)

    reader: Any = Reader()
    stood_then.removed_since(reader, "leader", "pr_1", "2026")
    stood_then._lead(reader, "leader", "pr_1", "9999")
    boundary_list._led(reader, type("Now", (), {"projects": {"pr_1": None}}))  # type: ignore[arg-type]
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO milestones (id, project_id, number, title, owner_id, created_by,"
            " created_at, updated_at) VALUES ('ms_1','pr_1',1,'M','leader','ada','t','t')"
        )
    ties._milestone_from(reader, "leader", "ms_1")
    assert len(plans) == 4
    for plan in plans:
        assert "idx_events_type_seq" in plan, plan


def test_the_changes_of_an_account_are_found_by_their_kind(project_db: Any) -> None:
    """Never by reading every line that the audit has about the account."""
    plans = []

    def seen(sql: str, args: Any = ()) -> Any:
        if "FROM audit_entries WHERE target_id" in " ".join(sql.split()):
            rows = project_db.query(f"EXPLAIN QUERY PLAN {sql}", args)
            plans.append(" ".join(r["detail"] for r in rows))
        return project_db.query_one(sql, args)

    reader: Any = type("Reader", (), {"query_one": staticmethod(seen), "query": project_db.query})
    stood_then.removed_since(reader, "leader", "pr_1", "2026")
    stood_then._member(reader, "leader", "pr_1", "2026")
    stood_then._operator(reader, "leader", "2026")
    stood_then._person(reader, "ada", "pr_1", "2026")
    assert len(plans) == 4
    for plan in plans:
        assert "idx_audit_entries_target_action (target_id=? AND action=? AND ts>?)" in plan, plan
