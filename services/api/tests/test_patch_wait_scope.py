"""CL-853: a ticket PATCH records its agent asker independently of other changed fields."""

from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import tickets, waits
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.tickets import create_ticket, get_ticket, update_ticket
from crewhub_loops.domain.tx import write_tx
from test_park_kept_every_writer import history, world


def test_only_the_agent_asking_a_person_records_the_asker_in_a_mixed_patch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _ = world()
    try:
        ticket = create_ticket(
            db, None, actor_id="nick", project="demo", title="Plan", assignee_id="a1"
        )
        tid = ticket["id"]
        seen: list[wj.Scope | None] = []
        covered = wj._covered

        def observe(scope: wj.Scope | None, *row: Any) -> bool:
            seen.append(scope)
            return covered(scope, *row)

        monkeypatch.setattr(wj, "_covered", observe)
        with pytest.raises(ApiError) as refused:
            update_ticket(
                db,
                None,
                tid,
                actor_id="a2",
                version=ticket["version"],
                changes={"waiting_on_id": "nick"},
            )
        assert refused.value.code == "forbidden"
        assert not seen and get_ticket(db, tid) == ticket

        updated = update_ticket(
            db,
            None,
            tid,
            actor_id="a1",
            version=ticket["version"],
            changes={"title": "New plan", "assignee_id": "a2", "waiting_on_id": "nick"},
        )
        assert updated["title"] == "New plan" and updated["assignee_id"] == "a2"
        assert updated["waiting_on_id"] == "nick" and updated["waiting_asker_id"] == "a1"
        assert updated["version"] == ticket["version"] + 1
        actions = ("ticket.set_wait",)
        entry = wj.Entry("tickets", "update", tid, columns=frozenset({"wait"}), actions=actions)
        asker = wj.Scope(actions, (entry,))
        fields, recorded, version = seen
        assert recorded == asker and fields != asker and version != asker

        seen.clear()
        cleared = update_ticket(
            db,
            None,
            tid,
            actor_id="nick",
            version=updated["version"],
            changes={"waiting_on_id": None},
        )
        assert cleared["waiting_on_id"] is cleared["waiting_asker_id"] is None
        assert asker not in seen
        assert history(db, tid, "waiting_on") == [("a1", None, "nick"), ("nick", "nick", None)]
    finally:
        db.close()


@pytest.mark.parametrize("own_state", [False, True])
def test_recording_an_asker_cannot_borrow_an_enclosing_wait_or_own_state(
    own_state: bool, strict_on: None
) -> None:
    db, _ = world()
    try:
        ticket = create_ticket(
            db, None, actor_id="nick", project="demo", title="Question", waiting_on_id="nick"
        )
        tid = ticket["id"]
        outer = wj.Entry("tickets", "update", tid, columns=frozenset({"wait"}))
        actions = () if own_state else ("ticket.set_wait",)
        wj.sandbox(db)
        with write_tx(db) as tx, wj.authorize(tx, actions, (outer,), own_state=own_state):
            waits.record_asker(tx, tid, "a1")
        rows, off = wj.sandbox_take()
        assert not off and len(rows) == 1
        assert rows[0][:3] == ("tickets", "update", tid)
        assert rows[0][3].endswith("domain/waits.py::record_asker")
        # Observation leaves the legacy write untouched, including its version.
        after = get_ticket(db, tid)
        assert after["waiting_asker_id"] == "a1" and after["version"] == ticket["version"]
    finally:
        db.close()


def test_asker_evidence_must_match_the_ticket_both_parties_and_a_question_action(
    strict_on: None,
) -> None:
    db, _ = world()
    try:
        ticket = create_ticket(
            db, None, actor_id="nick", project="demo", title="Question", waiting_on_id="nick"
        )
        tid = ticket["id"]
        withdrawn: Any = "card.withdraw"
        unsupported: Any = "unknown"
        # A caller might accidentally forward the scope of its own operation.
        wrong: tuple[Any, ...] = (
            waits.AskerIntent("other", "a1", "nick", "ticket.set_wait"),
            waits.AskerIntent(tid, "a2", "nick", "ticket.set_wait"),
            waits.AskerIntent(tid, "a1", "other", "ticket.set_wait"),
            waits.AskerIntent(tid, "a1", "nick", "ask_person"),
            waits.AskerIntent(tid, "a1", "nick", withdrawn),
            waits.AskerIntent(tid, "a1", "nick", unsupported),
            wj.Scope((), (wj.Entry("tickets", "update", tid),), own_state=True),
        )
        wj.sandbox(db)
        with write_tx(db) as tx:
            for intent in wrong:
                waits.record_asker(tx, tid, "a1", person_id="nick", intent=intent)
        rows, off = wj.sandbox_take()
        assert not off and len(rows) == len(wrong)
        assert all(row[3].endswith("domain/waits.py::record_asker") for row in rows)
        assert get_ticket(db, tid)["waiting_asker_id"] == "a1"
    finally:
        db.close()


def test_an_unclassified_patch_supplies_no_asker_evidence(
    monkeypatch: pytest.MonkeyPatch, strict_on: None
) -> None:
    db, _ = world()
    try:
        ticket = create_ticket(
            db, None, actor_id="nick", project="demo", title="Question", assignee_id="a1"
        )
        monkeypatch.setattr(tickets, "_patch_effects", lambda *args, **kwargs: None)
        wj.sandbox(db)
        updated = update_ticket(
            db,
            None,
            ticket["id"],
            actor_id="a1",
            version=ticket["version"],
            changes={"waiting_on_id": "nick"},
        )
        rows, off = wj.sandbox_take()
        assert not off and len(rows) == 3
        assert rows[1][3].endswith("domain/waits.py::record_asker")
        assert updated["waiting_on_id"] == "nick" and updated["waiting_asker_id"] == "a1"
        assert updated["version"] == ticket["version"] + 1
    finally:
        db.close()
