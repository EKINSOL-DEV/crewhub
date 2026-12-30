"""CL-314: whom an external bot may wake and how much it writes in an hour (migration 134). In memory, by the functions the routes call: a refused
write leaves nothing behind and says why; the owner gives, every admin may take away; and the database holds the same two rules by itself."""

import sqlite3

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    agent_admin,
    agents,
    board,
    comments,
    deliveries,
    external_limits,
    grill,
    relations,
    tickets,
)
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import iso_after, now_iso
from owner_id import OWNER_ID
from world_db import migrated

OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
ADMIN = Principal(id="other-admin", kind="user", display_name="Other", via="session", role="admin")
WRITTEN = "SELECT (SELECT count(*) FROM comments) + (SELECT count(*) FROM tickets) + (SELECT count(*) FROM events) AS n"


@pytest.fixture
def db() -> Database:
    """A bot, two leads and a project of `web-lead` with one ticket that nobody holds."""
    db = Database(":memory:")
    migrated(db)
    now = now_iso()
    with db.write() as conn:
        for person in (OWNER_ID, "other-admin"):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'user', ?, ?)",
                (person, person, now),
            )
            conn.execute(
                "INSERT INTO users (principal_id, role, updated_at) VALUES (?, 'admin', ?)",
                (person, now),
            )
        for agent, name, external in (
            ("web-lead", "Web lead", 0),
            ("api-lead", "Api lead", 0),
            ("some-bot", "Some bot", 1),
        ):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
                (agent, name, now),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role, external) VALUES (?, 's', 'lead', ?)",
                (agent, external),
            )
        conn.execute(
            "INSERT INTO projects (id, slug, key, name, lead_id, created_at, updated_at) VALUES ('pr_1', 'web', 'WEB', 'Web', 'web-lead', ?, ?)",
            (now, now),
        )
    ticket(db, OWNER_ID)
    with db.write() as conn:
        conn.execute("DELETE FROM deliveries")
    return db


def ticket(db: Database, who: str, **more: object) -> sqlite3.Row:
    return tickets.create_ticket(db, None, actor_id=who, project="web", title="A ticket", **more)  # type: ignore[arg-type]


def say(db: Database, who: str, text: str) -> sqlite3.Row:
    return comments.create_comment(
        db, None, "WEB-1", actor_id=who, body=tickets.plain_doc(text), body_text=text
    )


def allow(db: Database, *wakes: str, per_hour: int = 20, who: Principal = OWNER) -> None:
    row = db.query_one("SELECT revision FROM agents WHERE principal_id = 'some-bot'")
    assert row is not None
    agent_admin.set_external_limits(
        db,
        None,
        who,
        OWNER_ID,
        name="some-bot",
        per_hour=per_hour,
        wakes=list(wakes),
        revision=row["revision"],
    )


def number(db: Database, sql: str) -> int:
    row = db.query_one(sql)
    assert row is not None
    return int(row[0])


def woken(db: Database) -> list[str]:
    return [
        str(r["recipient_id"])
        for r in db.query(
            "SELECT recipient_id FROM deliveries WHERE state = 'pending' ORDER BY rowid"
        )
    ]


def test_a_bot_wakes_only_who_is_on_its_list_and_a_refused_write_leaves_nothing(
    db: Database,
) -> None:
    before = number(db, WRITTEN)
    for write in (
        lambda: say(db, "some-bot", "@api-lead look at this"),
        lambda: ticket(db, "some-bot"),  # it goes to the lead of the project
        lambda: ticket(db, "some-bot", assignee_id="api-lead"),
        lambda: tickets.update_ticket(
            db, None, "WEB-1", actor_id="some-bot", version=1, changes={"assignee_id": "api-lead"}
        ),
    ):
        with pytest.raises(ApiError) as refused:
            write()
        assert refused.value.code == "wake_not_allowed"
    assert (
        refused.value.message
        == "Not saved. You may not wake Api lead. The owner chooses whom you may wake."
    )
    assert number(db, WRITTEN) == before
    say(db, "some-bot", "for whoever reads this ticket")  # it wakes nobody, so it is saved
    allow(db, "web-lead")
    ticket(db, "some-bot")
    say(db, "web-lead", "@api-lead one of our own agents has no list")
    assert woken(db) == ["web-lead", "api-lead"]


def test_the_hour_is_full_at_the_number_and_says_when_to_try_again(db: Database) -> None:
    allow(db, "web-lead", per_hour=2)
    say(db, "some-bot", "one")
    ticket(db, "some-bot")
    with pytest.raises(ApiError) as refused:
        say(db, "some-bot", "three")
    assert (refused.value.code, refused.value.status) == ("outside_limit", 429)
    assert (
        refused.value.message
        == "Not saved. You may write 2 comments, tickets and thread messages an hour. Try again in 60 minutes."
    )
    for _ in range(4):
        say(db, "web-lead", "one of our own agents has no maximum")
    with db.write() as conn:  # the oldest of the two leaves the hour
        conn.execute(
            "UPDATE events SET ts = ? WHERE seq = (SELECT min(seq) FROM events WHERE actor_id = 'some-bot')",
            (iso_after(-3601),),
        )
    say(db, "some-bot", "three")


def written(db: Database, who: str) -> None:
    """The event that every message in a thread makes, the first one too."""
    with write_tx(db, None) as tx:
        tx.emit("thread.written", actor_id=who, project_id="pr_1")


@pytest.mark.parametrize("last", ["a message", "a comment", "a ticket"])
def test_a_message_in_a_thread_takes_from_the_same_hour(db: Database, last: str) -> None:
    allow(db, "web-lead", per_hour=3)
    say(db, "some-bot", "one")
    written(db, "some-bot")
    ticket(db, "some-bot")
    before = number(db, WRITTEN)
    with pytest.raises(ApiError) as refused:
        if last == "a message":
            written(db, "some-bot")
        else:
            say(db, "some-bot", "four") if last == "a comment" else ticket(db, "some-bot")
    assert (refused.value.code, refused.value.status) == ("outside_limit", 429)
    assert (
        refused.value.message
        == "Not saved. You may write 3 comments, tickets and thread messages an hour. Try again in 60 minutes."
    )
    assert number(db, WRITTEN) == before
    for _ in range(4):
        written(db, "web-lead")  # one of our own agents has no maximum
    with db.write() as conn:  # the message is the oldest: when it leaves the hour there is room
        conn.execute(
            "UPDATE events SET ts = ? WHERE type = 'thread.written' AND actor_id = 'some-bot'",
            (iso_after(-3600 + 90),),
        )
    with pytest.raises(ApiError) as refused:
        written(db, "some-bot")
    assert "Try again in 2 minutes." in refused.value.message
    with db.write() as conn:
        conn.execute(
            "UPDATE events SET ts = ? WHERE type = 'thread.written' AND actor_id = 'some-bot'",
            (iso_after(-3601),),
        )
    written(db, "some-bot")


def test_what_makes_another_ticket_free_goes_on_and_wakes_nobody_off_the_list(db: Database) -> None:
    held = str(ticket(db, OWNER_ID, assignee_id="api-lead")["key"])
    for listed, hears in (([], []), (["api-lead"], ["api-lead"])):
        allow(db, *listed)
        relations.add_block(db, None, held, blocker_ref="WEB-1", actor_id=OWNER_ID)
        with db.write() as conn:
            conn.execute("DELETE FROM deliveries")
        relations.remove_block(db, None, held, blocker_ref="WEB-1", actor_id="some-bot")
        assert woken(db) == hears


def member(db: Database, agent: str, on: bool = True) -> None:
    agents.set_membership(
        db,
        None,
        agent,
        "web",
        member=on,
        authorization=OWNER,
        actor_id=OWNER_ID,
        owner_user_id=OWNER_ID,
    )


def hold(db: Database, key: str, who: str | None) -> None:
    version = tickets.get_ticket(db, key)["version"]
    tickets.update_ticket(
        db, None, key, actor_id=OWNER_ID, version=version, changes={"assignee_id": who}
    )


@pytest.mark.parametrize("asked_first", ["web-lead", "some-bot", "api-lead"])
def test_a_round_taken_back_wakes_nobody_off_the_list_in_a_persons_name(
    db: Database, asked_first: str
) -> None:
    """The saved answer of a person goes out when the last open round is withdrawn: to the other asker, to the lead of a ticket that
    nobody holds, or (by crewhub itself) to the lead because the asker was taken out of the project."""
    for agent in ("some-bot", "api-lead"):
        member(db, agent)
    key = str(ticket(db, OWNER_ID, assignee_id=asked_first)["key"])
    grill.post_questions(db, None, key, actor_id=asked_first, questions=["first?"])
    hold(db, key, "some-bot")
    grill.post_questions(db, None, key, actor_id="some-bot", questions=["second?"])
    grill.answer(db, None, key, 1, actor_id=OWNER_ID, text="my answer")
    if asked_first == "some-bot":
        hold(db, key, None)
    if asked_first == "api-lead":
        member(db, "api-lead", False)
    before = number(db, WRITTEN)
    with pytest.raises(ApiError) as refused:
        grill.withdraw_round(db, None, key, 2, actor_id="some-bot")
    assert refused.value.code == "wake_not_allowed" and number(db, WRITTEN) == before
    state = grill.read(db, key)
    assert (state["unsent"], state["answered"], state["total"]) == (
        1,
        1,
        2,
    )  # the answer is kept, the round is still open
    allow(db, "web-lead", "api-lead")
    grill.withdraw_round(db, None, key, 2, actor_id="some-bot")
    assert "web-lead" in woken(db) and grill.read(db, key)["unsent"] == 0


def test_a_bot_that_takes_back_a_round_hears_the_answers_to_its_own(db: Database) -> None:
    member(db, "some-bot")
    key = str(ticket(db, OWNER_ID, assignee_id="some-bot")["key"])
    for question in ("first?", "second?"):
        grill.post_questions(db, None, key, actor_id="some-bot", questions=[question])
    grill.answer(db, None, key, 1, actor_id=OWNER_ID, text="my answer")
    with db.write() as conn:
        conn.execute("DELETE FROM deliveries")
    grill.withdraw_round(db, None, key, 2, actor_id="some-bot")
    assert woken(db) == ["some-bot"]


@pytest.mark.parametrize("how", ["review", "removed"])
@pytest.mark.parametrize("ends", ["review", "removed"])
def test_a_notice_that_waits_survives_a_bot_that_blocks_and_frees_and_goes_out_once(
    db: Database, how: str, ends: str
) -> None:
    held = str(ticket(db, OWNER_ID, assignee_id="api-lead")["key"])

    def move(who: str, status: str) -> None:
        version = tickets.get_ticket(db, "WEB-1")["version"]
        board.move_ticket(
            db, None, "WEB-1", actor_id=who, version=version, status=status, after_id=None
        )

    def free(who: str, how: str) -> None:
        if how == "review":
            move(who, "review")
        else:
            relations.remove_block(db, None, held, blocker_ref="WEB-1", actor_id=who)

    def block(who: str, how: str) -> None:
        if how == "review":
            move(who, "in_progress")
        else:
            relations.add_block(db, None, held, blocker_ref="WEB-1", actor_id=who)

    move(OWNER_ID, "in_progress")
    relations.add_block(db, None, held, blocker_ref="WEB-1", actor_id=OWNER_ID)
    with db.write() as conn:
        conn.execute("DELETE FROM deliveries")
    free(OWNER_ID, how)
    line = db.query_one("SELECT * FROM deliveries WHERE reason = 'unblocked'")
    assert line is not None
    for _ in range(3):
        block("some-bot", how)
        assert woken(db) == []  # the ticket is blocked: nothing waits to be typed
        free("some-bot", ends)
        rows = db.query("SELECT * FROM deliveries WHERE reason = 'unblocked'")
        assert [(r["id"], r["state"]) for r in rows] == [(line["id"], "pending")]
        assert relations.unblocked_delivery_valid(db, rows[0])
        if ends != how:
            return
    with db.write() as conn:
        conn.execute("UPDATE deliveries SET state = 'forwarded'")
    block("some-bot", how)
    free("some-bot", ends)
    assert woken(db) == []  # it was typed: no second one


def test_a_block_of_a_person_still_ends_the_notice_for_good(db: Database) -> None:
    held = str(ticket(db, OWNER_ID, assignee_id="api-lead")["key"])
    relations.add_block(db, None, held, blocker_ref="WEB-1", actor_id=OWNER_ID)
    for who in (
        OWNER_ID,
        "some-bot",
    ):  # the same line twice: the second time it is the owner who ends it
        relations.remove_block(db, None, held, blocker_ref="WEB-1", actor_id=who)
        relations.add_block(db, None, held, blocker_ref="WEB-1", actor_id=OWNER_ID)
        with db.write() as conn:  # the postman finds it blocked
            conn.execute(
                "UPDATE deliveries SET state = 'obsolete', last_error = 'blocked_again' WHERE reason = 'unblocked'"
            )
    relations.remove_block(db, None, held, blocker_ref="WEB-1", actor_id="some-bot")
    assert not db.query("SELECT 1 FROM deliveries WHERE reason = 'unblocked' AND state = 'pending'")


def test_the_owner_gives_every_admin_takes_and_what_waits_ends(db: Database) -> None:
    for wakes, per_hour in ((["web-lead"], 20), ([], 21)):
        with pytest.raises(ApiError):
            allow(db, *wakes, per_hour=per_hour, who=ADMIN)
    allow(db, "web-lead", "api-lead", per_hour=60)
    say(db, "some-bot", "@api-lead this one could not be delivered")
    with db.write() as conn:
        conn.execute("UPDATE deliveries SET state = 'unroutable'")
    failed = db.query("SELECT id FROM deliveries")[0]["id"]
    say(db, "some-bot", "@api-lead and @web-lead")
    allow(db, "web-lead", per_hour=5, who=ADMIN)
    assert woken(db) == ["web-lead"]
    with pytest.raises(ApiError):  # and nobody queues the failed one again
        deliveries.requeue(db, None, failed, OWNER_ID)
    assert external_limits.limits_of(db, "some-bot") == external_limits.Limits(5, ("web-lead",))
    with pytest.raises(ApiError):  # no list for one of our own agents
        agent_admin.set_external_limits(
            db, None, OWNER, OWNER_ID, name="web-lead", per_hour=5, wakes=[], revision=1
        )


def test_the_database_holds_both_rules_for_a_build_that_does_not_ask(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(external_limits, "require_room", lambda *_: None)
    monkeypatch.setattr(external_limits, "may_wake", lambda *_, **__: True)
    say(db, "some-bot", "@api-lead it is saved, and wakes nobody")
    say(db, "web-lead", "@api-lead one of our own agents")
    assert woken(db) == ["api-lead"]
    for _ in range(19):
        say(db, "some-bot", "more")
    before = number(db, WRITTEN)
    with pytest.raises(sqlite3.IntegrityError):
        say(db, "some-bot", "the 21st")
    assert number(db, WRITTEN) == before
    for _ in range(25):
        say(db, "web-lead", "no maximum")
