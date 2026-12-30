"""CL-949: the name of an agent in a line of a history is the one of then, or the fixed name."""

from contextlib import closing

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.domain.history_names import NamesThen, NameThen
from owner_id import OWNER_ID
from test_request_words import _world

AGENT = asked.ASK.id  # read in: no record of when it was made
BEFORE, THE_MOMENT, AFTER = (f"2026-01-0{day}T00:00:00.000Z" for day in (1, 2, 3))
MADE = ("agents.create", '{"changed": ["displayName", "herdrSession"]}')
RENAMED = ("agents.patch", '{"changed": ["disabled", "display_name"]}')
OTHER_EDIT = ("agents.patch", '{"changed": ["disabled"]}')


@pytest.mark.parametrize(
    ("record", "from_then_on"),
    [(MADE, "Shown"), (RENAMED, "Shown"), (OTHER_EDIT, AGENT), (None, AGENT)],
)
def test_the_shown_name_stands_there_only_when_the_audit_proves_it(
    record: tuple[str, str] | None, from_then_on: str
) -> None:
    with closing(_world()) as db:
        with db.write() as conn:
            conn.execute("UPDATE principals SET display_name = 'Shown' WHERE id = ?", (AGENT,))
            if record is not None:
                conn.execute(
                    "INSERT INTO audit_entries (ts, actor_id, action, target_id, evidence)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (THE_MOMENT, OWNER_ID, record[0], AGENT, record[1]),
                )
        names = NamesThen(db, {AGENT, OWNER_ID, "nobody-here"})
        assert [names.at(AGENT, ts) for ts in (BEFORE, THE_MOMENT, AFTER)] == [
            NameThen(AGENT, None),
            NameThen(AGENT, None),
            NameThen(from_then_on, None),
        ]
        assert names.at(OWNER_ID, AFTER) is None and names.at("nobody-here", AFTER) is None
        assert NamesThen(db, set()).at(AGENT, AFTER) is None


@pytest.mark.parametrize("off", [False, True])
def test_an_agent_with_another_fixed_name_keeps_the_old_one_and_says_the_one_of_today(
    off: bool,
) -> None:
    """Twice another name; the last one stays named when that agent is switched off."""
    with closing(_world()) as db:
        with db.write() as conn:
            for name in ("between", "today"):
                conn.execute(
                    "INSERT INTO principals (id, kind, display_name, created_at)"
                    " VALUES (?, 'agent', ?, ?)",
                    (name, name, AFTER),
                )
                conn.execute(
                    "INSERT INTO agents (principal_id, herdr_session, role, disabled)"
                    " VALUES (?, 'x', 'lead', ?)",
                    (name, off),
                )
            for old, new in ((AGENT, "between"), ("between", "today")):
                conn.execute(
                    "UPDATE agents SET disabled = 1, successor_id = ? WHERE principal_id = ?",
                    (new, old),
                )
        names = NamesThen(db, {AGENT, "today"})
        assert names.at(AGENT, BEFORE) == NameThen(AGENT, "today")
        assert names.at("today", AFTER) == NameThen("today", None)
