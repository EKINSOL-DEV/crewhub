"""CL-853: a ticket PATCH records its agent asker independently of other changed fields."""

from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import write_journal as wj
from crewhub_loops.domain.tickets import create_ticket, get_ticket, update_ticket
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
