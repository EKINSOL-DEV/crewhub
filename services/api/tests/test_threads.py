"""CL-969: Threads (migration 135). In memory. What the tables themselves hold, whatever program writes them."""

import secrets
import sqlite3
from collections.abc import Iterator

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.agents import AgentKeys, key_digest
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agents, threads
from crewhub_loops.domain.event_visibility import Viewer, stream_clause
from world_db import migrated

SAY = "INSERT INTO thread_messages (thread_id, number, author_id, client_id, spoken, created_at) VALUES (?, ?, ?, ?, ?, 't')"


@pytest.fixture
def db() -> Iterator[Database]:
    db = Database(":memory:")
    migrated(db)
    with db.write() as conn:
        for who, external in (("some-bot", 1), ("web-lead", 0)):
            conn.execute("INSERT INTO principals VALUES (?, 'agent', ?, 't')", (who, who))
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role, external) VALUES (?, 's', 'lead', ?)",
                (who, external),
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


# -- what people and agents do (`domain/threads.py`) ---------------------------------------------


def agent(name: str) -> Principal:
    return Principal(id=name, kind="agent", display_name=name, via="key", agent_role="lead")


BOT, LEAD, OTHER = agent("some-bot"), agent("web-lead"), agent("api-lead")
ADMIN = Principal(id="ada", kind="user", display_name="Ada", via="session", role="admin")
PERSON = Principal(id="ada", kind="user", display_name="Ada", via="session", role="member")
KEPT = "SELECT (SELECT count(*) FROM threads) + (SELECT count(*) FROM thread_messages) + (SELECT count(*) FROM events) AS n"


def number(db: Database, sql: str) -> int:
    row = db.query_one(sql)
    assert row is not None
    return int(row["n"])


@pytest.fixture
def on(db: Database) -> Database:
    """Threads is on in `web`; the bot is a member there, from outside, and may wake its lead."""
    with db.write() as conn:
        conn.execute("DELETE FROM thread_messages")
        conn.execute("DELETE FROM threads")
        conn.execute("INSERT INTO principals VALUES ('api-lead', 'agent', 'Api lead', 't')")
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('api-lead', 's', 'lead')"
        )
        conn.execute("INSERT INTO principals VALUES ('ada', 'user', 'Ada', 't')")
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('ada', 'admin', 't')"
        )
        conn.execute(
            "INSERT INTO agent_projects (agent_id, project_id, added_by, added_at) VALUES ('some-bot', 'pr_1', 'ada', 't')"
        )
        conn.execute("INSERT INTO external_agent_wakes VALUES ('some-bot', 'web-lead')")
        conn.execute("INSERT INTO project_plugins VALUES ('pr_1', 'threads', 1, 1, 't', 'ada')")
    return db


def start(db: Database, who: Principal = BOT, spoken: str = "Is it done?", sent: str = "a") -> str:
    message = threads.said(spoken, "", sent)
    return threads.open_thread(db, None, "web", who, title="The roll-out", message=message)


def answer(db: Database, thread: str, who: Principal, spoken: str, sent: str) -> None:
    threads.write(db, None, thread, who, message=threads.said(spoken, "", sent))


def unread(db: Database, who: Principal) -> list[int]:
    rows, _ = threads.list_threads(db, who, unread=True)
    return [int(row["unread"]) for row in rows]


def test_a_question_and_its_answer_and_who_has_read_what(on: Database) -> None:
    thread = start(on)
    assert (unread(on, LEAD), unread(on, BOT)) == ([1], [])  # nobody has its own message to read
    threads.mark_read(on, thread, LEAD, read_to=1)
    answer(on, thread, LEAD, "Yes, since noon", "a")
    assert (unread(on, LEAD), unread(on, BOT), unread(on, PERSON)) == ([], [1], [2])
    threads.mark_read(on, thread, BOT, read_to=2)
    threads.mark_read(on, thread, BOT, read_to=1)  # a late one never takes it back
    assert unread(on, BOT) == []
    said, more = threads.messages(on, thread, after=1)
    assert [(m["author_id"], m["spoken"]) for m in said] == [("web-lead", "Yes, since noon")]
    assert not more


def test_what_is_sent_twice_is_saved_once(on: Database) -> None:
    thread = start(on)
    assert start(on) == thread
    answer(on, thread, BOT, "And the phone?", "b")
    kept = number(on, KEPT)
    answer(on, thread, BOT, "And the phone?", "b")
    with pytest.raises(ApiError, match="another message"):
        answer(on, thread, BOT, "Something else", "b")
    assert number(on, KEPT) == kept == 1 + 2 + 2


def test_the_event_of_a_message_holds_no_word_of_it(on: Database) -> None:
    thread = start(on)
    rows = on.query("SELECT type, actor_id, project_id, ticket_id, payload FROM events")
    assert [tuple(row) for row in rows] == [
        ("thread.written", "some-bot", "pr_1", None, f'{{"threadId":"{thread}","number":1}}')
    ]


@pytest.mark.parametrize("who", [BOT, OTHER])
def test_for_an_agent_of_another_project_it_is_not_there(on: Database, who: Principal) -> None:
    """A lead of another project, and the outside agent once it is no member any more."""
    thread = start(on)
    with on.write() as conn:
        conn.execute("DELETE FROM agent_projects")
    kept = number(on, KEPT)
    for ask in (
        lambda: threads.get_thread(on, who, thread),
        lambda: threads.list_threads(on, who, slug="web"),
        lambda: threads.mark_read(on, thread, who, read_to=1),
        lambda: answer(on, thread, who, "Hello", "z"),
        lambda: start(on, who, sent="z"),
    ):
        with pytest.raises(ApiError) as refused:
            ask()
        assert refused.value.status == 404
    assert threads.list_threads(on, who) == ([], None) and number(on, KEPT) == kept
    for viewer, sees in ((who.id, 0), ("web-lead", 1), ("ada", 1)):
        rule, params = stream_clause(Viewer(id=viewer))
        seen = on.query(
            f"SELECT 1 FROM events e WHERE e.type = 'thread.written' AND {rule}", params
        )
        assert len(seen) == sees, viewer


def test_a_lead_that_may_not_be_woken_refuses_the_message_whole(on: Database) -> None:
    thread = start(on)
    with on.write() as conn:
        conn.execute("DELETE FROM external_agent_wakes")
    kept = number(on, KEPT)
    for ask in (lambda: start(on, sent="b"), lambda: answer(on, thread, BOT, "Hello", "b")):
        with pytest.raises(ApiError) as refused:
            ask()
        assert refused.value.code == "wake_not_allowed"
    assert number(on, KEPT) == kept


def test_threads_that_is_off_says_so_and_keeps_everything(on: Database) -> None:
    thread = start(on)
    with on.write() as conn:
        conn.execute("UPDATE project_plugins SET enabled = 0")
    with pytest.raises(ApiError, match="^feature_off: Not saved. Threads is off in this project.$"):
        answer(on, thread, BOT, "Hello", "b")
    with pytest.raises(ApiError, match="^feature_off: Threads is off in this project.$"):
        threads.get_thread(on, PERSON, thread)
    assert threads.list_threads(on, PERSON) == ([], None)
    with on.write() as conn:
        conn.execute("UPDATE project_plugins SET enabled = 1")
    assert unread(on, LEAD) == [1]


def test_the_texts_have_their_maximum_and_stay_on_their_line() -> None:
    longest = threads.said("x" * 300, "y" * 200_000, "a")
    assert (len(longest.spoken), len(longest.longer)) == (300, 200_000)
    clean = threads.said(" Is it\ndone?\x07 ", "one\r\n\ttwo\u202e ", "a")
    assert (clean.spoken, clean.longer) == ("Is it done?", "one\n\ttwo")
    for spoken, longer, words in (
        ("x" * 301, "", "The spoken text may have at most 300 characters"),
        ("x", "y" * 200_001, "The longer text may have at most 200,000 characters"),
        ("x", "\N{GRINNING FACE}" * 70_000, "The longer text is too large"),
        (" ", "y", "A message needs a body"),
    ):
        with pytest.raises(ApiError, match=words):
            threads.said(spoken, longer, "a")


def test_the_list_goes_on_where_it_stopped(on: Database) -> None:
    made = {start(on, PERSON, sent=str(n)) for n in range(5)}
    seen: list[str] = []
    cursor = None
    while cursor or not seen:
        page, cursor = threads.list_threads(on, PERSON, limit=2, cursor=cursor)
        seen += [str(row["id"]) for row in page]
    assert len(seen) == 5 and set(seen) == made


@pytest.mark.parametrize("wrote", [False, True])
def test_an_outside_agent_can_always_be_stopped(on: Database, wrote: bool) -> None:
    """Off, always. Gone: when it only read, with its marks. What it wrote is history, as a comment
    is: then the removal says so and does nothing by halves."""
    thread = start(on, BOT if wrote else PERSON)
    threads.mark_read(on, thread, BOT, read_to=1)
    keys, key = AgentKeys(on), "chl_" + secrets.token_urlsafe(32)
    keys.register_digest("some-bot", key_digest(key), human_session=True)
    keys.update_agent("some-bot", disabled=True, herdr_session=None)
    held = keys.lookup(key)
    assert held is not None and held.disabled  # every request asks this first
    keys.revoke("some-bot", actor_id="ada")
    assert keys.lookup(key) is None
    agents.set_membership(
        on, None, "some-bot", "web", member=False, actor_id="ada", owner_user_id="ada"
    )
    rows = "SELECT agent_id AS a, lead_id AS b FROM external_agent_wakes UNION ALL SELECT reader_id, read_to FROM thread_reads"
    before = [tuple(row) for row in on.query(rows)]
    if not wrote:
        agents.remove_agent(on, None, actor=ADMIN, name="some-bot")
        assert not on.query("SELECT 1 FROM principals WHERE id = 'some-bot'")
        assert not on.query("SELECT 1 FROM thread_reads")
        return
    with pytest.raises(ApiError, match="switch it off instead; nothing was removed"):
        agents.remove_agent(on, None, actor=ADMIN, name="some-bot")
    assert [tuple(row) for row in on.query(rows)] == before and len(before) == 2
