"""CL-853: separate the timestamp, claim, wait and reply of a comment or question round."""

from typing import Any

import pytest

from crewhub_loops.db.connection import Database
from crewhub_loops.domain import automation_run, comments, grill
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.tickets import create_ticket, get_ticket
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.hooks import Registration
from test_hook_commands import ADA, LEADER, PROJECT, dispatcher, unit
from test_park_kept_every_writer import history, park


@pytest.fixture
def judged(monkeypatch: pytest.MonkeyPatch) -> list[wj.Scope | None]:
    scopes: list[wj.Scope | None] = []
    covered = wj._covered
    emit = Tx.emit

    def observe(scope: wj.Scope | None, *row: Any) -> bool:
        scopes.append(scope)
        return covered(scope, *row)

    def at_event(tx: Tx, event: str, **kwargs: Any) -> int:
        if event in ("comment.created", "ticket.updated", "ticket.moved"):
            assert not tx.query("SELECT scope_id FROM temp.write_scope_open")
        return emit(tx, event, **kwargs)

    monkeypatch.setattr(wj, "_covered", observe)
    monkeypatch.setattr(Tx, "emit", at_event)
    return scopes


def effect(tid: str, action: str, *columns: str, status: str | None = None) -> wj.Scope:
    entry = wj.Entry(
        "tickets", "update", tid, columns=frozenset(columns), value=status, actions=(action,)
    )
    return wj.Scope((action,), (entry,))


def stamp(tid: str, action: str, status: str) -> wj.Scope:
    return effect(tid, action, "bookkeeping", status=status)


@pytest.mark.parametrize("command", [False, True])
def test_direct_and_hook_comments_touch_the_ticket_without_a_version_bump(
    project_db: Database, judged: list[wj.Scope | None], command: bool
) -> None:
    db = project_db
    ticket = create_ticket(db, None, actor_id="ada", project="alpha", title="First")
    tid = ticket["id"]
    judged.clear()
    if command:
        d = dispatcher(Registration("aa", commands=("comment.create",)))
        with write_tx(db) as tx, unit(d, tx, "aa") as session:
            row = session.commands("aa", ADA, PROJECT).execute("comment.create", ref=tid, text="Hi")
    else:
        body, text = comments.plugin_text_envelope("Hi")
        row = comments.create_comment(db, None, tid, actor_id="ada", body=body, body_text=text)
    assert judged == [stamp(tid, "comment.create", "backlog")]
    after = get_ticket(db, tid)
    assert after["updated_at"] == row["created_at"]
    assert after["version"] == ticket["version"]


@pytest.mark.parametrize("command", [False, True])
def test_a_lead_claims_and_asks_once_then_the_persons_reply_clears_the_wait(
    project_db: Database, judged: list[wj.Scope | None], command: bool
) -> None:
    db = project_db
    ticket = create_ticket(db, None, actor_id="ada", project="alpha", title="Question")
    tid = ticket["id"]
    judged.clear()
    text = "@ada Q: Which day?"
    if command:
        d = dispatcher(Registration("aa", commands=("comment.create",)))
        with write_tx(db) as tx, unit(d, tx, "aa") as session:
            session.commands("aa", LEADER, PROJECT).execute("comment.create", ref=tid, text=text)
    else:
        body, text = comments.plugin_text_envelope(text)
        comments.create_comment(db, None, tid, actor_id="leader", body=body, body_text=text)
    action = "comment.create"
    clear = effect(tid, action, "wait", "bookkeeping")
    assert judged == [
        stamp(tid, action, "backlog"),
        effect(tid, action, "assign", "bookkeeping"),
        clear,
        effect(tid, action, "wait"),
    ]
    current = get_ticket(db, tid)
    assert current["assignee_id"] == current["waiting_asker_id"] == "leader"
    assert current["waiting_on_id"] == "ada" and current["version"] == ticket["version"] + 2
    judged.clear()
    body, text = comments.plugin_text_envelope("Monday.")
    comments.create_comment(db, None, tid, actor_id="ada", body=body, body_text=text)
    assert judged == [stamp(tid, action, "backlog"), clear, clear]  # migration 046 resets the asker
    assert history(db, tid, "waiting_on") == [("leader", None, "ada"), ("ada", "ada", None)]


@pytest.mark.parametrize("parker", ["leader", "ada"])
def test_a_round_claim_clears_its_own_park_and_keeps_another_persons_park(
    project_db: Database, judged: list[wj.Scope | None], parker: str
) -> None:
    db = project_db
    tid = create_ticket(db, None, actor_id="ada", project="alpha", title="Parked")["id"]
    park(db, tid, by=parker, assignee=None)
    judged.clear()
    grill.post_questions(db, None, tid, actor_id="leader", questions=["First?"])
    claim = effect(tid, "card.ask", "assign", "bookkeeping", "park")
    assert judged == [
        stamp(tid, "card.ask", "in_progress"),
        *([claim, claim] if parker == "leader" else [claim]),
        effect(tid, "card.ask", "wait", "bookkeeping"),
        effect(tid, "card.ask", "wait"),
    ]
    before = get_ticket(db, tid)
    assert before["assignee_id"] == "leader"
    assert before["parked_by"] == (None if parker == "leader" else "ada")
    judged.clear()
    grill.withdraw_round(db, None, tid, 1, actor_id="leader")
    clear = effect(tid, "card.withdraw", "wait", "bookkeeping")
    assert judged == [stamp(tid, "card.withdraw", "in_progress"), clear, clear]
    after = get_ticket(db, tid)
    assert after["waiting_on_id"] is after["waiting_asker_id"] is None
    assert after["version"] == before["version"] + 1


def test_a_review_reply_moves_only_this_ticket_before_automations_run(
    project_db: Database, judged: list[wj.Scope | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    db = project_db
    ticket = create_ticket(
        db, None, actor_id="ada", project="alpha", title="Review", status="review"
    )
    tid = ticket["id"]
    grill.post_questions(db, None, tid, actor_id="leader", questions=["Ready?"])
    judged.clear()
    ran: list[str] = []

    def after_reply(tx: Tx) -> None:
        assert not tx.query("SELECT scope_id FROM temp.write_scope_open")
        ran.append(get_ticket(tx, tid)["status"])

    monkeypatch.setattr(automation_run, "run", after_reply)
    body, text = comments.plugin_text_envelope("Please revise.")
    comments.create_comment(db, None, tid, actor_id="ada", body=body, body_text=text)
    assert ran == ["in_progress"]
    move = effect(
        tid, "comment.create", "move", "wait", "position", "bookkeeping", status="in_progress"
    )
    assert judged == [stamp(tid, "comment.create", "review"), move, move]
    # The timestamp precedes the reply. Its scope expires before the ticket moves.
    assert not wj._covered(judged[0], "tickets", "update", tid, None, "bookkeeping", "in_progress")
    assert not wj._covered(judged[0], "tickets", "update", tid, None, "wait", "review")
    assert not wj._covered(move, "tickets", "update", tid, None, "move", "done")
    assert not wj._covered(move, "tickets", "update", tid, None, "assign", "in_progress")
    assert not wj._covered(move, "tickets", "update", "other", None, "wait", "in_progress")


@pytest.mark.parametrize("finish", ["answer", "send", "withdraw"])
def test_a_summary_belongs_to_the_action_that_sent_it_even_when_its_author_is_someone_else(
    project_db: Database, judged: list[wj.Scope | None], finish: str
) -> None:
    db = project_db
    ticket = create_ticket(
        db,
        None,
        actor_id="ada",
        project="alpha",
        title="Review",
        status="review",
        assignee_id="leader",
    )
    tid = ticket["id"]
    judged.clear()
    for question in ("First?", "Second?"):
        grill.post_questions(db, None, tid, actor_id="leader", questions=[question])
    ask = stamp(tid, "card.ask", "review")
    assert judged == [
        ask,
        effect(tid, "card.ask", "wait", "bookkeeping"),
        effect(tid, "card.ask", "wait"),
        ask,  # the second round keeps the first wait
    ]

    judged.clear()
    grill.answer(db, None, tid, 1, actor_id="ada", text="First answer")
    answer = stamp(tid, "card.answer", "review")
    assert judged == [answer]
    assert get_ticket(db, tid)["waiting_on_id"] == "ada"

    judged.clear()
    if finish == "answer":
        grill.answer(db, None, tid, 2, actor_id="ada", text="Second answer")
        expected = [answer, answer]
    elif finish == "send":
        grill.send(db, None, tid, actor_id="ada")
        expected = [answer]
    else:
        grill.withdraw_round(db, None, tid, 2, actor_id="leader")
        expected = [stamp(tid, "card.withdraw", "review")] * 2  # withdrawal note and summary
    if finish == "withdraw":
        expected += [effect(tid, "card.withdraw", "wait")] * 2  # handoff and asker reset
    else:
        move = effect(
            tid, "card.answer", "move", "wait", "position", "bookkeeping", status="in_progress"
        )
        expected += [move, move, effect(tid, "card.answer", "wait")]
    assert judged == expected
    summary = db.query_one(
        "SELECT author_id FROM comments JOIN grill_summaries ON comment_id = id"
        " WHERE grill_summaries.ticket_id = ?",
        (tid,),
    )
    assert summary and summary["author_id"] == "ada"
    after = get_ticket(db, tid)
    assert after["waiting_on_id"] == "leader"
    assert after["status"] == ("review" if finish == "withdraw" else "in_progress")


@pytest.mark.parametrize(
    "word", ["comment.create", "card.ask", "card.answer", "card.withdraw", "x"]
)
def test_only_the_four_known_words_approve_the_stamp(project_db: Database, word: str) -> None:
    """An unknown word is counted as a write nobody approved, and the comment is still saved."""
    db = project_db
    tid = create_ticket(db, None, actor_id="ada", project="alpha", title="First")["id"]
    wj.sandbox(db)  # The unknown word is on purpose: it is this test's, not the session judge's.
    before = wj.counts()
    body, text = comments.plugin_text_envelope("Hi")
    with write_tx(db) as tx:
        row = comments.create_comment_in_tx(
            tx,
            tid,
            timestamp_action=word,  # type: ignore[arg-type]
            actor_id="ada",
            body=body,
            body_text=text,
        )
    after = wj.counts()
    wj.sandbox_take()  # leave nothing of it for a later test
    added = {
        verdict: after.get(("tickets", "update", verdict), 0)
        - before.get(("tickets", "update", verdict), 0)
        for verdict in ("covered", "uncovered")
    }
    assert added == {"covered": int(word != "x"), "uncovered": int(word == "x")}
    assert get_ticket(db, tid)["updated_at"] == row["created_at"]
