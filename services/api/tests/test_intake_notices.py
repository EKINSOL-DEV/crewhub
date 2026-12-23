"""CL-856: who hears of an Intake request, and that no notice holds a word of it."""

import json
from dataclasses import replace

import pytest

from crewhub_loops.api.stream import EventFilter, fetch_events
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import comments, intake_notices
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.notifications import update_prefs
from crewhub_loops.domain.tx import Tx, write_tx
from test_intake_service import (
    ADMIN,
    BOTH,
    OTHER,
    PROJECT,
    REQUESTER,
    SECOND,
    TRIAGER,
    Host,
    prepare_intake,
)

SECRET = "Zebra"
KIM, JO, ELI = REQUESTER.id, TRIAGER.id, BOTH.id


@pytest.fixture
def db(project_db: Database) -> Database:
    prepare_intake(project_db)
    return project_db


def use(tx: Tx, who: object) -> Intake:
    return Intake(tx, who, PROJECT, Host())  # type: ignore[arg-type]


def told(db: Database) -> list[tuple[str, str]]:
    """(who, what) of every notice since the last call; each holds the number and no text."""
    with db.write() as conn:
        rows = conn.execute("SELECT * FROM events WHERE type = 'intake.notice' ORDER BY seq")
        found = [(json.loads(r["payload"]), r["ticket_id"], r["actor_id"]) for r in rows]
        conn.execute("DELETE FROM events WHERE type = 'intake.notice'")
    for payload, ticket, actor in found:
        assert set(payload) == {"recipientId", "what", "key"}
        assert payload["key"].startswith("AL-") and ticket is None and actor == "system"
    return [(p["recipientId"], p["what"]) for p, _, _ in found]


def comment(
    tx: Tx, key: str, who: str, action: str = "comment.create", parent: str | None = None
) -> str:
    row = comments.create_comment_in_tx(
        tx,
        key,
        timestamp_action=action,  # type: ignore[arg-type]
        actor_id=who,
        body={"type": "doc", "content": []},
        body_text=SECRET,
        parent_id=parent,
    )
    return str(row["id"])


def test_each_step_of_a_request_tells_the_right_people(db: Database) -> None:
    with write_tx(db) as tx:
        use(tx, REQUESTER).submit("r1", SECRET, SECRET)
    assert told(db) == [(ELI, "request"), (JO, "request")]
    with write_tx(db) as tx:
        jo = use(tx, TRIAGER)
        jo.ask(jo.triage("r1").scope, SECRET, internal=True)
    assert told(db) == []  # a note is the team's
    with write_tx(db) as tx:
        jo = use(tx, TRIAGER)
        jo.ask(jo.triage("r1").scope, SECRET)
        jo.clarify(jo.triage("r1").scope, frozenset({"copy"}), SECRET)
        key = jo.accept(jo.triage("r1").scope, "backlog")
    assert told(db) == [(KIM, "question"), (KIM, "accepted")]
    with write_tx(db) as tx:
        comment(tx, key, JO)
        card = comment(tx, key, JO, "card.ask")  # a card's question is the team's
        tx.execute(
            "INSERT INTO ticket_grill (question_comment_id, ticket_id, asker_id, question, position)"
            " SELECT id, ticket_id, author_id, 'q', 1 FROM comments WHERE id = ?",
            (card,),
        )
        comment(tx, key, JO, parent=card)  # and so is a comment under it: the requester sees none
        comment(tx, key, KIM)  # their own
    assert told(db) == [(KIM, "reply")]
    with write_tx(db) as tx:
        use(tx, ADMIN).set_visibility("outcome", 0)
        comment(tx, key, JO)  # they are not shown the ticket any more
        use(tx, OTHER).submit("r2", SECRET, SECRET)
        jo = use(tx, TRIAGER)
        jo.decline(jo.triage("r2").scope, SECRET)
    assert told(db) == [(ELI, "request"), (JO, "request"), (OTHER.id, "declined")]


def test_who_proposed_a_correction_hears_how_it_ended(db: Database) -> None:
    with write_tx(db) as tx:
        use(tx, REQUESTER).submit("r1", SECRET, SECRET)
        jo, second = use(tx, TRIAGER), use(tx, SECOND)
        store.append(tx, PROJECT, "r1", 1, "escalate", "leader", {"reason": "failure"})
        jo.clarify(jo.triage("r1").scope, frozenset({"copy"}), SECRET)
        second.refuse_correction(second.review_correction("r1").scope, SECRET)
        jo.correct(jo.triage("r1").scope, frozenset({"copy"}), SECRET)
        second.confirm_correction(second.review_correction("r1").scope)
        jo.correct(jo.triage("r1").scope, frozenset({"billing"}), SECRET)
        jo.correct(jo.triage("r1").scope, frozenset({"copy"}), SECRET)
        use(tx, REQUESTER).reply(jo.triage("r1").scope, SECRET)
        use(tx, REQUESTER).reply(jo.triage("r1").scope, SECRET)  # nothing was open any more
        assert second.review_targets() == []
    assert told(db)[2:] == [
        (JO, "correction_refused"),
        (JO, "correction_confirmed"),
        (JO, "correction_lapsed"),
    ]


def test_who_may_no_longer_read_hears_nothing(db: Database) -> None:
    with write_tx(db) as tx:
        use(tx, REQUESTER).submit("r1", SECRET, SECRET)
        tx.execute("UPDATE users SET disabled = 1 WHERE principal_id = ?", (ELI,))
        use(tx, OTHER).submit("r2", SECRET, SECRET)
        tx.execute("UPDATE users SET disabled = 1 WHERE principal_id = ?", (KIM,))
        jo = use(tx, TRIAGER)
        jo.ask(jo.triage("r1").scope, SECRET)
    assert told(db) == [(ELI, "request"), (JO, "request"), (JO, "request")]


def test_only_the_person_it_is_for_is_served_a_notice(db: Database) -> None:
    with write_tx(db) as tx:
        use(tx, REQUESTER).submit("r1", SECRET, SECRET)
        assert intake_notices.waiting(tx, JO, {PROJECT})[0][2] == "request"
        assert intake_notices.waiting(tx, KIM, {PROJECT}) == []

    def notices(who: str) -> list[object]:
        flt = EventFilter(viewer_id=who, notify_for=who, types=("intake.notice",))
        return [e.get("notify") for e in fetch_events(db, after=0, limit=9, flt=flt)[0]]

    assert [notices(who) for who in (JO, ELI, "ada", KIM, "morgan")] == [
        ["intake"],
        ["intake"],
        [],
        [],
        [],
    ]
    update_prefs(db, JO, types={"intake": False})
    assert notices(JO) == [None]


def test_a_fault_in_intake_never_stops_a_comment(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    with write_tx(db) as tx:
        use(tx, REQUESTER).submit("r1", SECRET, SECRET)
        jo = use(tx, replace(TRIAGER))
        jo.clarify(jo.triage("r1").scope, frozenset({"copy"}), SECRET)
        key = jo.accept(jo.triage("r1").scope, "backlog")
    told(db)

    def broken(*_: object) -> None:
        raise RuntimeError("damaged")

    monkeypatch.setattr(intake_notices.store, "history", broken)
    with write_tx(db) as tx:
        comment(tx, key, JO)
    assert db.query_one("SELECT count(*) AS n FROM comments")["n"] == 1  # type: ignore[index]
    assert told(db) == []
