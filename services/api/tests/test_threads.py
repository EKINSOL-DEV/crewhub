"""CL-969: Threads (migration 135). In memory. What the tables themselves hold, whatever program writes them."""

import secrets
import sqlite3
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.agents import AgentKeys, key_digest
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.write_boundary import judge
from crewhub_loops.contracts.events import EVENT_TYPES
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    agents,
    comments,
    deliveries,
    dm,
    role_asks,
    thread_notices,
    threads,
    tickets,
)
from crewhub_loops.domain.event_visibility import Viewer, stream_clause
from world_db import migrated

SAY = "INSERT INTO thread_messages (thread_id, number, author_id, client_id, spoken, created_at) VALUES (?, ?, ?, ?, ?, 't')"


@pytest.fixture
def db() -> Iterator[Database]:
    db = Database(":memory:")
    migrated(db)
    with db.write() as conn:
        for who, external in (("some-bot", 1), ("web-lead", 0)):
            conn.execute("INSERT INTO principals VALUES (?, 'agent', ?, '2020')", (who, who))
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
# signed in before the restriction: what the login said then does not count
GUEST = Principal(id="guest", kind="user", display_name="Guest", via="session", role="member")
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
        for person in ("ada", "guest"):
            conn.execute("INSERT INTO principals VALUES (?, 'user', ?, '2020')", (person, person))
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('ada', 'admin', 't'), ('guest', 'member', 't')"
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


def heard(db: Database, viewer: Viewer) -> int:
    """How many events of threads this reader of the events gets."""
    rule, params = stream_clause(viewer)
    return len(
        db.query(f"SELECT 1 FROM events e WHERE e.type = 'thread.written' AND {rule}", params)
    )


def unread(db: Database, who: Principal) -> list[int]:
    rows, _ = threads.list_threads(db, who, unread=True)
    return [int(row["unread"]) for row in rows]


def test_a_question_and_its_answer_and_who_has_read_what(on: Database) -> None:
    thread = start(on)
    assert (unread(on, LEAD), unread(on, BOT)) == ([1], [])  # nobody has its own message to read
    threads.mark_read(on, thread, LEAD, read_from=1, read_to=1)
    answer(on, thread, LEAD, "Yes, since noon", "a")
    assert (unread(on, LEAD), unread(on, BOT), unread(on, PERSON)) == ([], [1], [2])
    threads.mark_read(on, thread, BOT, read_from=1, read_to=2)
    threads.mark_read(on, thread, BOT, read_from=1, read_to=1)  # a late one never takes it back
    assert unread(on, BOT) == []
    said, more = threads.messages(on, thread, after=1)
    assert [(m["author_id"], m["spoken"]) for m in said] == [("web-lead", "Yes, since noon")]
    assert not more


def test_nobody_has_read_what_was_skipped(on: Database) -> None:
    """Own messages do not count: only what somebody else wrote can be missed."""
    thread = start(on)
    for who, client_id in ((LEAD, "b"), (LEAD, "c"), (BOT, "d"), (LEAD, "e")):
        answer(on, thread, who, "Yes", client_id)
    with pytest.raises(ApiError, match="Not marked as read. There are unread messages before 3"):
        threads.mark_read(on, thread, BOT, read_from=3, read_to=5)
    assert unread(on, BOT) == [3]
    threads.mark_read(on, thread, BOT, read_from=2, read_to=3)
    threads.mark_read(on, thread, BOT, read_from=5, read_to=5)  # number 4 is its own
    assert unread(on, BOT) == []


def test_what_is_sent_twice_is_saved_once(on: Database) -> None:
    thread = start(on)
    assert start(on) == thread
    answer(on, thread, BOT, "And the phone?", "b")
    kept = number(on, KEPT)
    answer(on, thread, BOT, "And the phone?", "b")
    with pytest.raises(ApiError, match="another message"):
        answer(on, thread, BOT, "Something else", "b")
    assert number(on, KEPT) == kept == 1 + 2 + 2 + 2  # with the line to the lead and its delivery


def test_an_id_that_was_used_in_another_project_gives_nothing_of_it_away(on: Database) -> None:
    """The outside agent opened a thread in `api`, and is no member there any more."""
    with on.write() as conn:
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_2', 'api', 'API', 'Api', 'web-lead', 't', 't')"
        )
        conn.execute("INSERT INTO project_plugins VALUES ('pr_2', 'threads', 1, 1, 't', 'ada')")
        conn.execute("INSERT INTO agent_projects VALUES ('some-bot', 'pr_2', 'ada', 't')")
    message = threads.said("Is it done?", "", "a")
    there = threads.open_thread(on, None, "api", BOT, title="A secret name", message=message)
    here = start(on, sent="b")
    with on.write() as conn:
        conn.execute("DELETE FROM agent_projects WHERE project_id = 'pr_2'")
    kept = number(on, KEPT)
    for ask in (lambda: start(on), lambda: answer(on, here, BOT, "Is it done?", "a")):
        with pytest.raises(ApiError) as refused:
            ask()
        assert str(refused.value) == "conflict: clientId already identifies another message"
        assert not refused.value.detail
    said: list[tuple[object, ...]] = []
    for ask in (
        lambda: threads.get_thread(on, BOT, there),
        lambda: threads.get_thread(on, BOT, "th_000000000000"),
        lambda: threads.open_thread(on, None, "api", BOT, title="x", message=message),
        lambda: threads.open_thread(on, None, "none", BOT, title="x", message=message),
    ):
        with pytest.raises(ApiError) as refused:
            ask()
        said.append((refused.value.status, str(refused.value), refused.value.detail))
    assert said[0] == said[1] and said[2] == said[3]
    assert number(on, KEPT) == kept


def test_the_event_of_a_message_holds_no_word_of_it(on: Database) -> None:
    thread = start(on)
    rows = on.query("SELECT type, actor_id, project_id, ticket_id, payload FROM events")
    assert tuple(rows[0]) == (
        "thread.written", "some-bot", "pr_1", None, f'{{"threadId":"{thread}","number":1}}',
    )  # fmt: skip
    line = "A message waits in Threads of web. Read it with: crewhub thread list --project web --unread"
    assert [str(row["body_text"]) for row in on.query("SELECT body_text FROM dm_messages")] == [
        line
    ]


@pytest.mark.parametrize("who", [BOT, OTHER, GUEST])
def test_who_is_not_of_the_project_never_hears_that_a_thread_is_there(
    on: Database, who: Principal
) -> None:
    """A lead of another project, a person who is restricted to Intake, and an outside agent that
    was asked on one ticket by its name: there it may comment, and nothing more."""
    thread = start(on)
    with on.write() as conn:
        conn.execute("DELETE FROM agent_projects")
        conn.execute("INSERT INTO restriction_events VALUES (1, 'guest', 'set', 'op', 'ada', 't')")
    if who is BOT:
        made = tickets.create_ticket(on, None, actor_id="ada", project="web", title="A ticket")
        ref, asked = str(made["key"]), "Can you look, @some-bot?"
        comments.create_comment(
            on, None, ref, actor_id="ada", body=tickets.plain_doc(asked), body_text=asked
        )
        ticket = tickets.get_ticket(on, ref)
        assert judge(on, BOT, "pr_1", ticket, comment_only=True).leg == "mention"
    kept = number(on, KEPT)
    for ask in (
        lambda: threads.get_thread(on, who, thread),
        lambda: threads.list_threads(on, who, slug="web"),
        lambda: threads.mark_read(on, thread, who, read_from=1, read_to=1),
        lambda: answer(on, thread, who, "Hello", "z"),
        lambda: start(on, who, sent="z"),
    ):
        with pytest.raises(ApiError) as refused:
            ask()
        assert refused.value.status == 404
    assert threads.list_threads(on, who) == ([], None) and number(on, KEPT) == kept
    for viewer, sees in ((who.id, 0), ("web-lead", 1), ("ada", 1)):
        assert heard(on, Viewer(id=viewer)) == sees, viewer


def roles_on(on: Database) -> None:
    with on.write() as conn:
        conn.execute("INSERT INTO project_access_seed VALUES (1, 'seed1', 'ada', 't')")
        conn.execute(
            "INSERT INTO project_access_revisions (project_id, revision, operation_id, plan_kind, saved_by, saved_at) VALUES ('pr_1', 1, 'seed1', 'seed', 'ada', 't')"
        )
        conn.execute(
            "INSERT INTO global_features (key, value, updated_at, updated_by) VALUES ('roles_enforced', 'true', 't', 'ada')"
        )


def shut(db: Database, thread: str, who: Principal = PERSON, seen: int | None = 1) -> None:
    threads.close(db, None, thread, who, seen=seen)


def test_nobody_writes_in_a_closed_thread_until_it_is_opened_again(on: Database) -> None:
    thread = start(on)
    answer(on, thread, BOT, "Tell me when", "b")
    shut(on, thread, seen=2)
    kept = number(on, KEPT)
    for who in (BOT, LEAD, PERSON):
        with pytest.raises(ApiError) as no:
            answer(on, thread, who, "One thing more", "z")
        assert (no.value.status, no.value.message) == (
            409,
            "Not saved. This thread is closed. A person or the lead of this project can open it"
            " again.",
        )
    assert start(on) == thread  # sent again after a lost connection: it was saved before
    answer(on, thread, BOT, "Tell me when", "b")
    assert number(on, KEPT) == kept
    assert unread(on, LEAD) == [2]  # it can still be read
    row = threads.shown(on, BOT, thread)
    assert row["closed_by"] == "ada" and row["closed_at"]
    shut(on, thread, LEAD, None)
    answer(on, thread, BOT, "One thing more", "z")
    assert threads.shown(on, BOT, thread)["closed_by"] is None


def test_only_a_person_or_the_lead_closes_a_thread(on: Database) -> None:
    thread = start(on)
    with on.write() as conn:
        conn.execute("INSERT INTO agent_projects VALUES ('api-lead', 'pr_1', 'ada', 't')")
    for who in (BOT, OTHER):
        for seen in (1, None):
            with pytest.raises(ApiError) as no:
                shut(on, thread, who, seen)
            assert (no.value.status, no.value.message) == (
                403,
                "Only a person or the lead of this project can close a thread or open it again.",
            )
    shut(on, thread, LEAD)
    with pytest.raises(sqlite3.IntegrityError), on.write() as conn:  # so an outside agent never
        conn.execute("UPDATE projects SET lead_id = 'some-bot'")


def test_in_the_archive_a_closed_thread_does_not_say_that_it_can_be_opened(on: Database) -> None:
    thread = start(on)
    shut(on, thread)
    with on.write() as conn:
        conn.execute("UPDATE projects SET archived_at = 't'")
    with pytest.raises(ApiError, match="This project is archived"):
        answer(on, thread, PERSON, "Hello", "b")


def test_the_open_and_the_closed_threads_are_asked_apart(on: Database) -> None:
    one, two = start(on), start(on, sent="b")
    shut(on, one, PERSON)

    def ids(closed: bool | None) -> set[str]:
        rows, _ = threads.list_threads(on, PERSON, slug="web", closed=closed)
        return {row["id"] for row in rows}

    assert (ids(True), ids(False), ids(None)) == ({one}, {two}, {one, two})


def test_the_button_to_close_and_the_server_say_the_same(on: Database) -> None:
    """Every reader, with the roles off and on, and in the archive: who sees the button can close, and who does not is refused."""
    thread = start(on)

    def closes(who: Principal) -> bool:
        try:
            shut(on, thread, who)
            shut(on, thread, who, None)
        except ApiError:
            return False
        return True

    def who_can() -> set[str]:
        shown = {}
        for who in (ADMIN, GUEST, LEAD, BOT):
            shown[who.id] = threads.can_close(on, who, "pr_1")
            assert shown[who.id] == closes(who), who.id
        return {name for name, yes in shown.items() if yes}

    assert who_can() == {"ada", "guest", "web-lead"}
    roles_on(on)
    assert "guest" not in who_can()  # reads, and has no role here
    with on.write() as conn:
        conn.execute(
            "INSERT INTO project_roles VALUES ('pr_1', 'guest', 'contributor', 'admin', 1, NULL)"
        )
    assert {"ada", "guest"} <= who_can()
    with on.write() as conn:
        conn.execute("UPDATE projects SET archived_at = 't'")
    assert who_can() == set()


def test_a_thread_is_not_closed_over_a_message_that_was_not_seen(on: Database) -> None:
    thread = start(on)
    answer(on, thread, LEAD, "Yes", "b")
    with pytest.raises(ApiError) as no:
        shut(on, thread, seen=1)
    assert (no.value.status, no.value.message) == (
        409,
        "Not closed. Somebody wrote in this thread in between. Read it first.",
    )
    shut(on, thread, seen=2)
    said = "SELECT count(*) AS n FROM events WHERE type = 'thread.changed'"
    first = threads.shown(on, PERSON, thread)["closed_at"]
    shut(on, thread, LEAD, seen=2)  # closed already: who was first stays, and no event
    row = threads.shown(on, PERSON, thread)
    assert (row["closed_by"], row["closed_at"], number(on, said)) == ("ada", first, 1)
    shut(on, thread, seen=None)
    shut(on, thread, seen=None)
    assert number(on, said) == 2
    lines = "SELECT count(*) AS n FROM deliveries"
    told = number(on, lines)
    shut(on, thread, seen=2)
    assert number(on, lines) == told  # nobody is woken


def test_every_kind_of_event_of_threads_has_the_same_readers(on: Database) -> None:
    """One rule for all of them, a kind that comes later too: who hears of one hears of each."""
    kinds = sorted(kind for kind in EVENT_TYPES if kind.startswith("thread."))
    assert {"thread.changed", "thread.written"} <= set(kinds)
    with on.write() as conn:
        conn.execute("INSERT INTO restriction_events VALUES (1, 'guest', 'set', 'op', 'ada', 't')")
        conn.executemany(
            "INSERT INTO events (type, actor_id, project_id, payload, ts) VALUES (?, 'ada', 'pr_1', '{}', 't')",
            [(kind,) for kind in kinds],
        )

    readers = ("viewer", "reader", "is_builder_reader")
    with on.write() as conn:
        for flag in readers:  # a member of the project, with a key that only reads
            name = f"{flag.replace('_', '-')}-bot"
            conn.execute("INSERT INTO principals VALUES (?, 'agent', ?, 't')", (name, name))
            conn.execute(
                f"INSERT INTO agents (principal_id, herdr_session, role, external, {flag}) VALUES (?, '', ?, ?, 1)",
                (name, *(("probe", 0) if flag == "is_builder_reader" else ("lead", 1))),
            )
            conn.execute("INSERT INTO agent_projects VALUES (?, 'pr_1', 'ada', 't')", (name,))
    everybody = (
        "ada",
        "guest",
        "web-lead",
        "some-bot",
        "api-lead",
        *(f"{f.replace('_', '-')}-bot" for f in readers),
    )

    def hear() -> dict[str, list[str]]:
        """Per reader the kinds of events of Threads it gets."""
        found = {}
        for who in everybody:
            rule, params = stream_clause(Viewer(id=who))
            sql = f"SELECT type FROM events e WHERE type LIKE 'thread.%' AND {rule} ORDER BY type"
            found[who] = [str(row["type"]) for row in on.query(sql, params)]
        return found

    who_reads = ("ada", "web-lead", "some-bot")
    assert hear() == {who: kinds if who in who_reads else [] for who in everybody}
    with on.write() as conn:
        conn.execute("UPDATE project_plugins SET enabled = 0")
    assert hear() == {who: [] for who in everybody}


@pytest.mark.parametrize("flag", ["viewer", "reader", "is_builder_reader"])
def test_a_key_that_only_reads_hears_of_no_thread_as_a_member_either(
    on: Database, flag: str
) -> None:
    start(on)
    role, external = ("probe", 0) if flag == "is_builder_reader" else ("lead", 1)
    with on.write() as conn:
        conn.execute("UPDATE agents SET is_builder_reader = 0")
        conn.execute("INSERT INTO principals VALUES ('only-reads', 'agent', 'x', 't')")
        conn.execute(
            f"INSERT INTO agents (principal_id, herdr_session, role, external, {flag}) VALUES ('only-reads', '', ?, ?, 1)",
            (role, external),
        )
        conn.execute("INSERT INTO agent_projects VALUES ('only-reads', 'pr_1', 'ada', 't')")
    assert (heard(on, Viewer(id="only-reads")), heard(on, Viewer(id="some-bot"))) == (0, 1)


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
    everybody = [Viewer(id=name) for name in ("some-bot", "web-lead", "ada")]
    everybody.append(Viewer(id="api-lead", operator=True))
    assert [heard(on, viewer) for viewer in everybody] == [0] * 4  # also what is from before
    with on.write() as conn:
        conn.execute("UPDATE project_plugins SET enabled = 1")
    assert unread(on, LEAD) == [1]
    assert [heard(on, viewer) for viewer in everybody] == [1] * 4


def test_in_an_archived_project_a_thread_can_be_read_and_not_written_in(on: Database) -> None:
    thread = start(on)
    with on.write() as conn:
        conn.execute("UPDATE projects SET archived_at = 't'")
    kept = number(on, KEPT)
    for ask in (lambda: start(on, sent="b"), lambda: answer(on, thread, LEAD, "Yes", "b")):
        with pytest.raises(ApiError) as refused:
            ask()
        assert refused.value.code == "project_archived"
    assert number(on, KEPT) == kept
    assert threads.get_thread(on, PERSON, thread)["title"] == "The roll-out"


@pytest.mark.parametrize("field", ["title", "spoken", "longer"])
def test_a_text_that_looks_like_a_key_is_not_saved(on: Database, field: str) -> None:
    texts = {"title": "A name", "spoken": "Is it done?", "longer": ""}
    texts[field] = f"It is chl_{secrets.token_urlsafe(32)}"  # made here
    kept = number(on, KEPT)
    with pytest.raises(ApiError, match=f"The {field} looks like a key"):
        threads.open_thread(
            on,
            None,
            "web",
            BOT,
            title=texts["title"],
            message=threads.said(texts["spoken"], texts["longer"], "a"),
        )
    assert number(on, KEPT) == kept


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
    threads.mark_read(on, thread, BOT, read_from=1, read_to=1)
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


def test_a_person_is_asked_for_the_role_as_with_a_comment_an_admin_too(
    on: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = str(tickets.create_ticket(on, None, actor_id="ada", project="web", title="A")["key"])
    thread = start(on, PERSON)

    def comment(who: str) -> None:
        body = tickets.plain_doc("Hello")
        comments.create_comment(on, None, ref, actor_id=who, body=body, body_text="Hello")

    def roads(who: Principal) -> tuple[Callable[[], object], ...]:
        return (
            lambda: comment(who.id),
            lambda: start(on, who, sent="b"),
            lambda: answer(on, thread, who, "Hello", "c"),
        )

    roles_on(on)
    for road in roads(GUEST):  # a person without a role here
        with pytest.raises(ApiError, match="do not allow this: write comments"):
            road()
    with on.write() as conn:
        conn.execute(
            "INSERT INTO project_roles VALUES ('pr_1', 'guest', 'contributor', 'admin', 1, NULL)"
        )
    asked: list[tuple[str, str, str]] = []
    real = role_asks.ask

    def ask(tx: Any, *what: str, **more: Any) -> None:
        asked.append(what)  # type: ignore[arg-type]
        real(tx, *what, **more)

    monkeypatch.setattr(role_asks, "ask", ask)
    for who in (GUEST, ADMIN):  # an admin needs no role, and is asked all the same
        asked.clear()
        for road in roads(who):
            road()
        assert asked == [(who.id, "comment.create", "pr_1")] * 3


# -- the line to the lead (`domain/thread_notices.py`) -------------------------------------------


def lines(db: Database) -> list[tuple[str, str, str | None]]:
    rows = db.query("SELECT recipient_id, state, last_error FROM deliveries ORDER BY rowid")
    return [tuple(row) for row in rows]


def test_the_lead_is_told_once_until_it_heard_and_an_answer_tells_nobody(on: Database) -> None:
    thread = start(on)
    answer(on, thread, PERSON, "And the phone?", "b")
    assert lines(on) == [("web-lead", "pending", None)]
    assert thread_notices.last_told(on, "pr_1", "web-lead") is None
    claimed = deliveries.claim(on, None, public_url="http://x", actor_id="system")
    assert claimed is not None
    sent = str(claimed["delivery"]["id"]), str(claimed["attempt_id"])
    deliveries.started(on, None, *sent)
    assert thread_notices.last_told(on, "pr_1", "web-lead") is None  # not known yet to arrive
    deliveries.forwarded(on, None, *sent, "system")
    assert (thread_notices.last_told(on, "pr_1", "web-lead") or "") > "2"
    answer(on, thread, LEAD, "Yes", "c")
    assert len(lines(on)) == 1
    answer(on, thread, BOT, "Thank you", "d")
    assert len(lines(on)) == 2


def test_a_message_that_comes_while_the_line_is_typed_gets_its_own_line(on: Database) -> None:
    """The lead had read everything when it came: that line cannot tell of it."""
    thread = start(on)
    claimed = deliveries.claim(on, None, public_url="http://x", actor_id="system")
    assert claimed is not None
    answer(on, thread, BOT, "And the phone?", "b")
    assert lines(on) == [("web-lead", "claimed", None)]  # not typed yet: it tells of both
    sent = str(claimed["delivery"]["id"]), str(claimed["attempt_id"])
    deliveries.started(on, None, *sent)
    threads.mark_read(on, thread, LEAD, read_from=1, read_to=2)
    answer(on, thread, BOT, "And the door?", "c")
    answer(on, thread, BOT, "And the light?", "d")
    deliveries.forwarded(on, None, *sent, "system")
    assert lines(on) == [("web-lead", "forwarded", None), ("web-lead", "pending", None)]
    assert deliveries.claim(on, None, public_url="http://x", actor_id="system") is not None


OFF = "UPDATE project_plugins SET enabled = 0"


@pytest.mark.parametrize(
    ("change", "typed"),
    [
        (OFF, False),
        ("DELETE FROM external_agent_wakes", False),
        ("DELETE FROM agent_projects", False),
        ("UPDATE agents SET disabled = 1 WHERE principal_id = 'some-bot'", False),
        ("UPDATE projects SET lead_id = 'api-lead'", False),
        ("INSERT INTO thread_reads SELECT id, 'web-lead', 1, 't' FROM threads", False),
        ("", False),
        (OFF, True),
        ("", True),
    ],
)
def test_a_line_that_waits_goes_out_only_while_something_waits(
    on: Database, change: str, typed: bool
) -> None:
    """Asked at the claim, and once more right before it is typed."""
    start(on)

    def claim() -> dict[str, Any] | None:
        return deliveries.claim(on, None, public_url="http://x", actor_id="system")

    claimed = claim() if typed else None
    with on.write() as conn:
        conn.execute(change)
    if claimed is None:
        assert (claim() is None) == bool(change)
    else:
        sent = str(claimed["delivery"]["id"]), str(claimed["attempt_id"])
        if change:
            with pytest.raises(ApiError, match="Nothing waits in Threads for this lead any more"):
                deliveries.started(on, None, *sent)
        else:
            deliveries.started(on, None, *sent)
    ended = ("obsolete", "threads_over") if change else ("claimed", None)
    assert lines(on) == [("web-lead", *ended)]


def test_a_message_is_saved_also_when_the_lead_cannot_be_told(
    on: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(dm, "notice")
    start(on)
    assert (unread(on, LEAD), lines(on)) == ([1], [])
