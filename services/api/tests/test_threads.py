"""CL-969: Threads (migration 135). In memory. What the tables themselves hold, whatever program writes them."""

import sqlite3
from collections.abc import Iterator

import pytest

from crewhub_loops.db.connection import Database
from world_db import migrated

SAY = "INSERT INTO thread_messages (thread_id, number, author_id, client_id, spoken, created_at) VALUES (?, ?, ?, ?, ?, 't')"


@pytest.fixture
def db() -> Iterator[Database]:
    db = Database(":memory:")
    migrated(db)
    with db.write() as conn:
        for who in ("some-bot", "web-lead"):
            conn.execute("INSERT INTO principals VALUES (?, 'agent', ?, 't')", (who, who))
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 's', 'lead')",
                (who,),
            )
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_1', 'web', 'WEB', 'Web', 'web-lead', 't', 't')"
        )
        conn.execute(
            "INSERT INTO threads (id, project_id, title, author_id, created_at, last_message_at) VALUES ('th_1', 'pr_1', 'The roll-out', 'some-bot', 't', 't')"
        )
        conn.execute(SAY, ("th_1", 1, "some-bot", "a", "Is it done?"))
    yield db
    db.close()


@pytest.mark.parametrize(
    "row",
    [
        ("th_1", 2, "some-bot", "a", "Is it done?"),  # sent again after a lost connection
        ("th_1", 1, "web-lead", "b", "Yes"),  # two answers at the same moment
        ("th_2", 1, "web-lead", "b", "Yes"),  # a thread that is not there
        ("th_1", 2, "web-lead", "b", "x" * 301),  # too long to be read aloud
        ("th_1", 2, "web-lead", "b", ""),
    ],
)
def test_a_message_stands_once_in_a_thread_that_is_there(
    db: Database, row: tuple[object, ...]
) -> None:
    with pytest.raises(sqlite3.IntegrityError), db.write() as conn:
        conn.execute(SAY, row)
    with db.write() as conn:
        conn.execute(SAY, ("th_1", 2, "web-lead", "a", "Yes"))  # the "a" of another sender


def test_an_erased_text_is_gone_and_says_who_and_when(db: Database) -> None:
    for sql in (
        "UPDATE thread_messages SET spoken = ''",  # empty, and nobody erased it
        "UPDATE thread_messages SET erased_at = 't', erased_by = 'web-lead'",  # the text still there
        "UPDATE thread_messages SET spoken = '', erased_at = 't'",  # by nobody
        "UPDATE threads SET title = ''",
        "UPDATE threads SET title_erased_at = 't', title_erased_by = 'web-lead'",
    ):
        with pytest.raises(sqlite3.IntegrityError), db.write() as conn:
            conn.execute(sql)
    with db.write() as conn:
        conn.execute(
            "UPDATE thread_messages SET spoken = '', longer = '', erased_at = 't', erased_by = 'web-lead'"
        )
        conn.execute(
            "UPDATE threads SET title = '', title_erased_at = 't', title_erased_by = 'web-lead'"
        )


def test_nobody_has_read_further_than_what_is_there(db: Database) -> None:
    read = "INSERT INTO thread_reads VALUES ('th_1', 'web-lead', ?, 't')"
    with pytest.raises(sqlite3.IntegrityError), db.write() as conn:
        conn.execute(read, (2,))
    with db.write() as conn:
        conn.execute(read, (1,))
