"""CL-856: who hears of an Intake request, and that no notice holds a word of it."""

import json
from dataclasses import replace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.stream import EventFilter, fetch_events
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import board, comments, intake_notices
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
    found = [f for f in found if f[0]["what"] != "rules_looser"]  # `test_intake_kept_check.py`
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
    assert [news for news in told(db) if news[0] == JO][1:] == [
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


def test_who_must_look_next_is_told(db: Database) -> None:
    """The second person of an open correction, who may accept a class that needs a person, and the
    triagers when the requester writes again."""
    with write_tx(db) as tx:
        use(tx, ADMIN).publish_policy({"copy": "allow", "billing": "needs_human"}, 0)
        use(tx, REQUESTER).submit("r1", SECRET, SECRET)
        jo = use(tx, TRIAGER)
        jo.ask(jo.triage("r1").scope, SECRET)
        assert not jo.triage("r1").answered
    told(db)
    with write_tx(db) as tx:
        use(tx, REQUESTER).reply_to("r1", 2, SECRET)
        use(tx, REQUESTER).reply_to("r1", 3, SECRET)  # the same news
        jo = use(tx, TRIAGER)
        assert jo.triage("r1").answered
    assert told(db) == [(ELI, "answered"), (JO, "answered")]
    with write_tx(db) as tx:
        jo = use(tx, TRIAGER)
        jo.clarify(jo.triage("r1").scope, frozenset({"billing"}), SECRET)
        assert not jo.triage("r1").answered
    assert told(db) == [(ELI, "person_needed")]  # triager and sensitive reviewer
    with write_tx(db) as tx:
        jo = use(tx, TRIAGER)
        jo.correct(jo.triage("r1").scope, frozenset({"copy"}), SECRET)
    assert told(db) == [(ELI, "correction_waiting"), (SECOND.id, "correction_waiting")]
    with write_tx(db) as tx:
        use(tx, REQUESTER).reply_to("r1", 6, SECRET)
    assert sorted(told(db)) == [(ELI, "answered"), (JO, "correction_lapsed")]
    with write_tx(db) as tx:
        jo = use(tx, TRIAGER)
        jo.clarify(jo.triage("r1").scope, frozenset({"billing", "copy"}), SECRET)
        eli = use(tx, BOTH)
        eli.accept(eli.triage("r1").scope, "backlog")
    told(db)
    with write_tx(db) as tx:
        eli = use(tx, BOTH)
        use(tx, REQUESTER).reply_to("r1", eli.triage("r1").scope.revision, SECRET)
    assert told(db) == [(ELI, "followup"), (JO, "followup")]


def test_a_question_goes_from_the_list_once_its_answer_is_written(db: Database) -> None:
    with write_tx(db) as tx:

        def listed() -> list[str]:
            return [what for _, _, what, _ in intake_notices.waiting(tx, KIM, {PROJECT})]

        use(tx, REQUESTER).submit("r1", SECRET, SECRET)
        jo = use(tx, TRIAGER)
        jo.ask(jo.triage("r1").scope, SECRET)
        jo.ask(jo.triage("r1").scope, SECRET)
        assert listed() == ["question", "question"]
        use(tx, REQUESTER).reply(jo.triage("r1").scope, SECRET)
        assert listed() == []
        jo.ask(jo.triage("r1").scope, SECRET)
        assert listed() == ["question"]
        jo.decline(jo.triage("r1").scope, SECRET)
        assert listed() == ["declined", "question"]


def test_a_triager_reads_what_was_proposed_and_by_whom(db: Database) -> None:
    with write_tx(db) as tx:
        use(tx, ADMIN).publish_policy({"copy": "allow", "billing": "needs_human"}, 0)
        use(tx, REQUESTER).submit("r1", SECRET, SECRET)
        jo = use(tx, TRIAGER)
        jo.clarify(jo.triage("r1").scope, frozenset({"billing"}), SECRET)
        assert jo.triage("r1").proposal is None
        jo.correct(jo.triage("r1").scope, frozenset({"copy"}), "Only a label")
        mine, theirs = jo.triage("r1").proposal, use(tx, BOTH).triage("r1").proposal
        assert mine and theirs and (mine.mine, theirs.mine) == (True, False)
        assert (theirs.classes, theirs.reason, theirs.author) == ({"copy"}, "Only a label", "Jo")
        assert jo.class_rules() == {"billing": "needs_human", "copy": "allow"}
        with pytest.raises(ApiError):
            use(tx, SECOND).class_rules()


def test_without_anybody_who_may_accept_it_the_triagers_hear_that(db: Database) -> None:
    with write_tx(db) as tx:
        use(tx, REQUESTER).submit("r1", SECRET, SECRET)
    told(db)
    with write_tx(db) as tx:  # who could accept it named its classes just now, so cannot any more
        intake_notices.decision_waits(tx, PROJECT, "r1", ELI, KIM, (KIM, ELI), proposal=False)
    assert told(db) == [(JO, "person_needed")]
    with write_tx(db) as tx:
        tx.execute("UPDATE users SET disabled = 1 WHERE principal_id = ?", (ELI,))
        intake_notices.decision_waits(tx, PROJECT, "r1", "leader", KIM, (KIM,), proposal=False)
    assert told(db) == [(JO, "person_needed")]


def test_a_ticket_that_goes_back_and_forth_gives_one_notice_that_is_true(db: Database) -> None:
    with write_tx(db) as tx:
        use(tx, REQUESTER).submit("r1", SECRET, SECRET)
        jo = use(tx, TRIAGER)
        jo.clarify(jo.triage("r1").scope, frozenset({"copy"}), SECRET)
        key = jo.accept(jo.triage("r1").scope, "planned")
    told(db)

    def move(status: str, *no: str) -> None:
        with write_tx(db) as tx:
            [row] = tx.query("SELECT version FROM tickets WHERE key = ?", (key,))
            board.move_ticket_in_tx(
                tx, key, actor_id=JO, version=row["version"], status=status, after_id=None,
                resolution=no[0] if no else None, reason=SECRET if no else None,
            )  # fmt: skip

    def hears() -> tuple[list[str], list[str]]:
        """What Kim is told by the page of a restricted person, and what a stream would say."""
        flt = EventFilter(viewer_id=KIM, notify_for=KIM, types=("intake.notice",))
        sent = fetch_events(db, after=0, limit=20, flt=flt)[0]
        with write_tx(db) as tx:
            waits = [what for _, _, what, _ in intake_notices.waiting(tx, KIM, {PROJECT})]
        return waits, [str(e["payload"]["what"]) for e in sent if e.get("notify")]

    move("done", "rejected")
    move("done", "rejected")  # only its place in the column
    assert hears() == (["ticket_rejected"], ["ticket_rejected"])
    move("planned")
    assert hears() == (["ticket_reopened"], ["ticket_reopened"])
    move("done", "rejected")
    move("backlog")
    move("done", "rejected")
    assert hears() == (["ticket_rejected"], ["ticket_rejected"])
    with write_tx(db) as tx:  # and one that is no longer true without a notice after it
        use(tx, REQUESTER)
        tx.execute("UPDATE users SET disabled = 1 WHERE principal_id = ?", (KIM,))
    move("planned")
    with write_tx(db) as tx:
        tx.execute("UPDATE users SET disabled = 0 WHERE principal_id = ?", (KIM,))
    assert hears() == ([], [])
    assert told(db) == [(KIM, w) for w in ("ticket_rejected", "ticket_reopened") * 2] + [
        (KIM, "ticket_rejected")
    ]


def test_a_move_goes_on_when_its_requester_cannot_be_told(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    with write_tx(db) as tx:
        use(tx, REQUESTER).submit("r1", SECRET, SECRET)
        jo = use(tx, TRIAGER)
        jo.clarify(jo.triage("r1").scope, frozenset({"copy"}), SECRET)
        key = jo.accept(jo.triage("r1").scope, "planned")

    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("no notice")

    monkeypatch.setattr(intake_notices, "answered", broken)
    with write_tx(db) as tx:
        moved, _ = board.move_ticket_in_tx(
            tx, key, actor_id=JO, version=1, status="done", after_id=None,
            resolution="rejected", reason=SECRET,
        )  # fmt: skip
    assert moved["resolution"] == "rejected"
