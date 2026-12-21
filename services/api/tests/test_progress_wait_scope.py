"""A question still sets the wait when the progress line hits its rate limit."""

from datetime import UTC, datetime

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import progress
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.tickets import create_ticket, get_ticket
from crewhub_loops.domain.tx import write_tx
from test_park_kept_every_writer import world


@pytest.mark.parametrize("limited", [False, True])
def test_question_changes_only_its_wait_and_records_the_asker_once(limited: bool) -> None:
    db, _ = world()
    try:
        ticket = create_ticket(db, None, actor_id="nick", project="demo", title="Question")
        tid = str(ticket["id"])
        clock = datetime(2026, 1, 1, tzinfo=UTC)
        if limited:
            with write_tx(db, None) as tx:
                progress.record_explicit(tx, tid, "lead", "Starting", "start", now=clock)
            assert not tx.write_scopes
        with pytest.raises(ApiError) as refused, write_tx(db, None) as tx:
            progress.record_explicit(tx, tid, "a2", "Which day?", "question", now=clock)
        assert refused.value.status == 403
        assert not tx.write_scopes

        wj.reset_process_state()
        with write_tx(db, None) as tx:
            result = progress.record_explicit(tx, tid, "lead", "Which day?", "question", now=clock)
        assert bool(result.wait) is limited
        assert result.wait_changed and result.waiting_on_id == "nick"
        after = get_ticket(db, tid)
        assert after["waiting_asker_id"] == "lead"
        assert after["version"] == ticket["version"] + 1
        actions = ("ticket.progress",)
        assert list(tx.write_scopes.values()) == [
            wj.Scope(actions, (wj.Entry("tickets", "update", tid, columns=cols, actions=actions),))
            for cols in (frozenset({"wait", "bookkeeping"}), frozenset({"wait"}))
        ]
        assert wj.counts() == {("tickets", "update", "covered"): 2}
        with write_tx(db, None) as tx:
            repeat = progress.record_explicit(tx, tid, "lead", "Which day?", "question", now=clock)
        assert not repeat.wait_changed
        assert not tx.write_scopes
        assert get_ticket(db, tid)["version"] == after["version"]
    finally:
        db.close()
