"""Only a permitted explicit withdrawal covers a ticket's wait and its asker."""

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import waits
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.tickets import create_ticket, get_ticket
from crewhub_loops.domain.tx import write_tx
from test_park_kept_every_writer import history, world


def test_only_the_first_permitted_withdrawal_changes_the_ticket() -> None:
    db, _ = world()
    try:
        ticket = create_ticket(db, None, actor_id="nick", project="demo", title="Question")
        tid = str(ticket["id"])
        with db.write() as conn:
            conn.execute(
                "UPDATE tickets SET waiting_on_id = 'nick', waiting_asker_id = 'a1' WHERE id = ?",
                (tid,),
            )
        wj.reset_process_state()
        with pytest.raises(ApiError) as refused, write_tx(db, None) as tx:
            waits.withdraw(tx, tid, "a2")
        assert refused.value.status == 403
        assert not tx.write_scopes
        assert get_ticket(db, tid)["waiting_on_id"] == "nick"

        with write_tx(db, None) as tx:
            withdrawn = waits.withdraw(tx, tid, "a1")
        assert withdrawn["waiting_on_id"] is withdrawn["waiting_asker_id"] is None
        assert withdrawn["version"] == ticket["version"] + 1
        (scope,) = tx.write_scopes.values()
        actions = ("ticket.withdraw_wait",)
        entry = wj.Entry(
            "tickets", "update", tid, columns=frozenset({"wait", "bookkeeping"}), actions=actions
        )
        assert scope == wj.Scope(actions, (entry,))
        # Migration 046 clears the asker in a second update.
        assert wj.counts() == {("tickets", "update", "covered"): 2}
        with write_tx(db, None) as tx:
            repeat = waits.withdraw(tx, tid, "a1")
        assert repeat["version"] == withdrawn["version"]
        assert not tx.write_scopes
        assert history(db, tid, "waiting_on") == [("a1", "nick", None)]
    finally:
        db.close()
