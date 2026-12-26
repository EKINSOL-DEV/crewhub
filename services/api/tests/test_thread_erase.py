"""CL-969: an admin erases a message or a title in Threads for good (`domain/thread_erase.py`). A made-up word stands wherever a text could stay behind;
afterwards every column of every table is searched. In memory."""

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    comment_erase,
    erase_traces,
    thread_erase,
    thread_search,
    threads,
)
from test_threads import ADMIN, BOT, LEAD, PERSON, answer, db, on  # noqa: F401 - fixtures

WITH_A_KEY = Principal(id="ada", kind="user", display_name="Ada", via="key", role="admin")
ODD = {"title": "medlarwort", "spoken": "quincewort", "longer": "sorbwort"}


def holds(db: Database, word: str) -> set[str]:  # noqa: F811
    """Every table with this word in any column, the ones a search keeps too."""
    found = set()
    for row in db.query("SELECT name FROM sqlite_schema WHERE type = 'table'"):
        name = str(row["name"])
        for line in db.query(f'SELECT * FROM "{name}"'):
            if any(word in (v.decode("utf-8", "ignore") if isinstance(v, bytes) else str(v)).lower() for v in tuple(line)):  # fmt: skip
                found.add(name)
    return found


def odd(db: Database) -> str:  # noqa: F811
    """A thread of the outside agent, of which the lead was told."""
    first = threads.said(f"The {ODD['spoken']} came", f"With {ODD['longer']}", "a")
    title = f"About {ODD['title']}"
    return threads.open_thread(db, None, "web", BOT, title=title, message=first)


def finds(db: Database, word: str) -> int:  # noqa: F811
    return len(thread_search.search(db, ADMIN, word).rows)


def test_no_word_stays_behind_and_a_search_finds_nothing(on: Database) -> None:  # noqa: F811
    thread = odd(on)
    answer(on, thread, LEAD, "Thank you", "b")
    assert [finds(on, word) for word in ODD.values()] == [1, 1, 1]
    assert holds(on, ODD["title"]) == {"threads"}
    assert holds(on, ODD["spoken"]) == holds(on, ODD["longer"]) == {"thread_messages"}
    thread_erase.erase_message(on, None, thread, 1, ADMIN)
    thread_erase.erase_title(on, None, thread, ADMIN)
    assert [finds(on, word) for word in ODD.values()] == [0, 0, 0]
    assert [holds(on, word) for word in ODD.values()] == [set(), set(), set()]
    [first, second], _ = threads.messages(on, thread, after=0)
    assert (first["author_id"], first["erased_by"], second["spoken"]) == (
        BOT.id,
        "ada",
        "Thank you",
    )
    assert finds(on, "thank you") == 1
    said = on.query("SELECT type, payload FROM events WHERE type = 'thread.changed'")
    assert [tuple(row) for row in said] == [("thread.changed", f'{{"threadId":"{thread}"}}')] * 2


def test_what_is_sent_again_after_it_was_erased_does_not_come_back(on: Database) -> None:  # noqa: F811
    thread = odd(on)
    thread_erase.erase_message(on, None, thread, 1, ADMIN)
    thread_erase.erase_title(on, None, thread, ADMIN)
    assert odd(on) == thread  # the bot never heard that it was saved, and sends it again
    assert [holds(on, word) for word in ODD.values()] == [set(), set(), set()]


def test_only_an_admin_on_the_page_erases_and_only_once(on: Database) -> None:  # noqa: F811
    thread = odd(on)
    for who in (PERSON, WITH_A_KEY, BOT, LEAD):
        for ask in (
            lambda who=who: thread_erase.erase_message(on, None, thread, 1, who),
            lambda who=who: thread_erase.erase_title(on, None, thread, who),
        ):
            with pytest.raises(ApiError) as no:
                ask()
            assert (no.value.status, no.value.message) == (403, comment_erase.NOT_ALLOWED)
    assert holds(on, ODD["spoken"]) and holds(on, ODD["title"])
    for nothing in (2, -1, 10**30):  # the last one is longer than a number in the database
        with pytest.raises(ApiError, match="Message not found"):
            thread_erase.erase_message(on, None, thread, nothing, ADMIN)
    thread_erase.erase_message(on, None, thread, 1, ADMIN)
    thread_erase.erase_title(on, None, thread, ADMIN)
    for again in (
        lambda: thread_erase.erase_message(on, None, thread, 1, ADMIN),
        lambda: thread_erase.erase_title(on, None, thread, ADMIN),
    ):
        with pytest.raises(ApiError) as no:
            again()
        assert (no.value.status, no.value.message) == (
            409,
            "Nothing was erased: this text was erased already. Look at it again first.",
        )


@pytest.mark.parametrize(
    "how", ["UPDATE project_plugins SET enabled = 0", "UPDATE projects SET archived_at = 't'"]
)
def test_threads_that_is_off_or_in_the_archive_keeps_its_texts(on: Database, how: str) -> None:  # noqa: F811
    thread = odd(on)
    with on.write() as conn:
        conn.execute(how)
    for ask in (
        lambda: thread_erase.erase_message(on, None, thread, 1, ADMIN),
        lambda: thread_erase.erase_title(on, None, thread, ADMIN),
    ):
        with pytest.raises(ApiError):
            ask()
    assert holds(on, ODD["spoken"]) and holds(on, ODD["title"])


def test_the_log_file_of_the_database_is_emptied_also_after_a_restart(
    on: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str | None] = []
    monkeypatch.setattr(erase_traces.Traces, "later", lambda self, since=None: asked.append(since))
    thread = odd(on)
    comment_erase.after_a_start(on)
    assert asked == []  # nobody ever erased anything
    thread_erase.erase_message(on, None, thread, 1, ADMIN)
    comment_erase.after_a_start(on)
    [row], _ = threads.messages(on, thread)
    assert asked == [None, row["erased_at"]]
