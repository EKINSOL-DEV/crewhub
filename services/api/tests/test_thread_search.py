"""CL-969: finding a thread by its title or a message (`domain/thread_search.py`). In memory."""

import time
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import thread_search, threads
from test_threads import ADMIN, BOT, GUEST, LEAD, OTHER, db, on  # noqa: F401 - fixtures


def begin(db: Database, title: str, spoken: str, longer: str = "") -> str:  # noqa: F811
    message = threads.said(spoken, longer, f"c{abs(hash((title, spoken)))}")
    return threads.open_thread(db, None, "web", LEAD, title=title, message=message)


def titles(db: Database, words: str, who: Principal = ADMIN) -> list[str]:  # noqa: F811
    return [str(row["title"]) for row in thread_search.search(db, who, words).rows]


def test_a_title_comes_before_a_text_and_an_open_thread_before_a_closed_one(
    on: Database,  # noqa: F811
) -> None:
    begin(on, "Printer", "It asks about the paper price")
    closed = begin(on, "Paper price in spring", "Nothing")
    begin(on, "The Paper-Price", "Nothing")
    begin(on, "Something else", "The paper is here, no cost")
    with on.write() as conn:
        for i, row in enumerate(conn.execute("SELECT id FROM threads ORDER BY rowid").fetchall()):
            conn.execute("UPDATE threads SET last_message_at = ? WHERE id = ?", (f"{i}", row[0]))
        conn.execute(
            "UPDATE threads SET closed_at = 't', closed_by = 'ada', last_message_at = '9' WHERE id = ?",
            (closed,),
        )
    assert titles(on, "paper price") == ["The Paper-Price", "Paper price in spring", "Printer"]


@pytest.mark.parametrize("words", ["cl 969", "CL-969", "cl969", "CAFE", "café", "the  Cafe\u0301"])
def test_capitals_accents_dashes_and_spaces_do_not_count(on: Database, words: str) -> None:  # noqa: F811
    begin(on, "Menu", "Fine", "The offer of the Café\nstands in CL-969")
    assert titles(on, words) == ["Menu"]


def test_all_words_stand_in_one_message_and_the_newest_one_is_named(on: Database) -> None:  # noqa: F811
    thread = begin(on, "Menu", "The green one")
    for i, text in enumerate(("a green cover", "a red cover", "the green cover", "thanks")):
        threads.write(on, None, thread, LEAD, message=threads.said(text, "", f"m{i}"))
    assert thread_search.search(on, ADMIN, "green cover").messages == {thread: 4}
    assert titles(on, "green thanks") == []
    assert titles(on, "coverthe") == []


def test_nobody_finds_what_they_may_not_read(on: Database) -> None:  # noqa: F811
    begin(on, "Paper", "The price of paper")
    assert titles(on, "paper", BOT) == ["Paper"]
    with on.write() as conn:
        conn.execute("INSERT INTO restriction_events VALUES (1, 'guest', 'set', 'op', 'ada', 't')")
    for who in (OTHER, GUEST):
        found = thread_search.search(on, who, "paper")
        assert found == thread_search.search(on, who, "nothing like it")
        with pytest.raises(ApiError, match="Project not found"):
            thread_search.search(on, who, "paper", slug="web")
    with on.write() as conn:
        conn.execute("UPDATE project_plugins SET enabled = 0")
    assert titles(on, "paper") == []


def test_a_search_is_bounded_and_says_so(on: Database, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    for i in range(3):
        begin(on, f"Thread {i}", "x" * 100 + f" paper {i}")
    two = thread_search.search(on, ADMIN, "paper", limit=2)
    assert (len(two.rows), two.more, two.complete) == (2, True, True)
    monkeypatch.setattr(thread_search, "READ_MAX", 150)
    stopped = thread_search.search(on, ADMIN, "nowhere")
    assert (stopped.rows, stopped.more, stopped.complete) == ([], False, False)
    monkeypatch.setattr(thread_search, "READ_MAX", 10**9)
    monkeypatch.setattr(thread_search, "WORK_MAX", 0)
    assert not thread_search.search(on, ADMIN, "nowhere").complete
    assert titles(on, "thread 1") == ["Thread 1"]  # a title is found all the same
    for wrong in ("", " - ", "x" * 101):
        with pytest.raises(ApiError, match="Search for 1 to 100 characters"):
            thread_search.search(on, ADMIN, wrong)


def test_it_never_says_that_it_saw_everything_when_something_was_left_out(
    on: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The time runs out at every moment there is, one after the other. The other way round may happen: all was read, and it says that it was not sure."""
    for i in range(3):
        thread = begin(on, f"Thread {i}", "x" if i else "the paper")
        answered = threads.said("the paper" if i == 1 else "y", "", f"again-{i}")
        threads.write(on, None, thread, LEAD, message=answered)
    everything = len(thread_search.search(on, ADMIN, "paper").rows)
    assert everything == 2
    seen = []
    monkeypatch.setattr(thread_search, "REST", 0)
    for moment in range(60):
        ticks = iter(range(10**6))
        monkeypatch.setattr(thread_search, "WORK_MAX", moment)
        monkeypatch.setattr(time, "thread_time", lambda ticks=ticks: next(ticks))
        found = thread_search.search(on, ADMIN, "paper")
        assert len(found.rows) == everything or not found.complete, moment
        seen.append((len(found.rows), found.complete))
    assert (0, False) in seen and (1, False) in seen and seen[-1] == (2, True)


def test_one_read_takes_little_and_the_others_go_first_in_between(
    on: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    long = begin(on, "Long", "y", "né " * 13_000)
    short = begin(on, "Short", "y")
    for i in range(50):
        threads.write(on, None, short, LEAD, message=threads.said("né", "", f"s{i}"))
        if i % 10 == 0:
            much = threads.said("y", "né " * 13_000, f"l{i}")
            threads.write(on, None, long, LEAD, message=much)
    reads: list[tuple[int, int]] = []
    rests: list[float] = []
    real = on.query

    def query(sql: str, params: Any = ()) -> list[Any]:
        rows = real(sql, params)
        if "spoken, longer" in sql:
            reads.append((len(rows), sum(len(row["longer"]) for row in rows)))
        return rows

    monkeypatch.setattr(on, "query", query)
    monkeypatch.setattr(time, "sleep", rests.append)
    monkeypatch.setattr(thread_search, "TURN", 0)
    assert thread_search.search(on, ADMIN, "nowhere").complete
    assert max(rows for rows, _ in reads) == thread_search.AT_ONCE == 20
    assert max(text for _, text in reads) < thread_search.STEP
    assert len(rests) > 6 * 39_000 / thread_search.PIECE  # also inside one long text


@pytest.mark.parametrize("size", [1, 2, 3])
def test_a_text_in_pieces_compares_like_a_whole_one(
    monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    monkeypatch.setattr(thread_search, "PIECE", size)
    text = "Cafe\u0301 CL-969 \u0f73 \u05d0\u0591\u05b0 \ufb2c end"
    assert thread_search._Work().fold(text) == thread_search.fold(text)


@pytest.mark.parametrize("slug", ["web", None])
def test_who_is_taken_out_during_a_search_gets_nothing_of_it(
    on: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    slug: str | None,
) -> None:
    begin(on, "Menu", "The paper")
    real = thread_search._look

    def look(*what: Any) -> Any:
        found = real(*what)
        with on.write() as conn:
            conn.execute("DELETE FROM agent_projects WHERE agent_id = 'some-bot'")
        return found

    monkeypatch.setattr(thread_search, "_look", look)
    if slug is None:
        found = thread_search.search(on, BOT, "paper")
        assert (found.rows, found.more) == ([], False)
    else:
        with pytest.raises(ApiError, match="Project not found"):
            thread_search.search(on, BOT, "paper", slug=slug)


def test_one_search_each_and_two_on_the_server(on: Database) -> None:  # noqa: F811
    room = thread_search.room_of(on)

    def refused(who: Principal) -> str:
        with pytest.raises(ApiError) as no:
            thread_search.search(on, who, "paper")
        assert (no.value.status, no.value.headers) == (429, {"Retry-After": "1"})
        return no.value.message

    with room.one(ADMIN.id, outside=False):
        assert refused(ADMIN) == (
            "Not searched. Your last search is still running. Try again in a moment."
        )
        assert titles(on, "paper", LEAD) == []  # somebody else can
        with room.one(LEAD.id, outside=False):
            assert refused(BOT) == "Not searched. Others are searching now. Try again in a moment."
    with pytest.raises(ApiError, match="Search for"):  # a search that failed keeps no place
        thread_search.search(on, ADMIN, "")
    assert titles(on, "paper") == []


def test_an_outside_agent_searches_ten_times_a_minute(
    on: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 1000.0
    monkeypatch.setattr(time, "monotonic", lambda: now)
    for _ in range(thread_search.PER_MINUTE + 1):
        titles(on, "paper", LEAD)
    for _ in range(thread_search.PER_MINUTE):
        titles(on, "paper", BOT)
    now += 20
    with pytest.raises(ApiError) as no:
        titles(on, "paper", BOT)
    assert no.value.headers == {"Retry-After": "41"}
    assert no.value.message == (
        "Not searched. You may search 10 times a minute. Try again in 41 seconds."
    )
    now += 41
    assert titles(on, "paper", BOT) == []
