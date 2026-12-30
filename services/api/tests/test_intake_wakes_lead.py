"""CL-857: a request that waits for the lead's first look tells the lead, through an ordinary delivery."""

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.domain import deliveries, dm, intake_lead
from crewhub_loops.domain.intake_access import Host
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.tx import write_tx
from test_intake_service import PROJECT, REQUESTER, TRIAGER
from test_intake_service import Host as AllMay
from test_plugin_intake_host import ADMIN, _switch, change_roles, mount
from test_plugin_intake_host import app as app

SECRET = "Zebra"


def submit(app: AppState, host: Host, request: str = "r1") -> None:
    with write_tx(app.db) as tx:
        Intake(tx, REQUESTER, PROJECT, host).submit(request, SECRET, SECRET)


def woken(app: AppState) -> int:
    """How many deliveries wait for the lead; the last call's count as delivered."""
    with app.db.write() as conn:
        rows = conn.execute(
            "SELECT d.*, m.author_id, m.body_text FROM deliveries d"
            " JOIN dm_messages m ON m.delivery_id = d.id WHERE d.state = 'pending'"
        ).fetchall()
        conn.execute("UPDATE deliveries SET state = 'forwarded'")
    for row in rows:
        assert (row["recipient_id"], row["author_id"]) == ("leader", "system")
        assert f"crewhub intake advise --project {PROJECT} " in row["body_text"]
        assert SECRET not in row["body_text"]
    return len(rows)


def test_a_new_request_wakes_the_lead_once_until_it_heard(app: AppState) -> None:
    host, _ = mount(app)
    submit(app, host)
    submit(app, host, "r2")  # the lead reads all that waits, so one message is enough
    assert woken(app) == 1
    submit(app, host, "r3")
    assert woken(app) == 1


def test_a_reply_wakes_the_lead_only_while_nobody_decided(app: AppState) -> None:
    mount(app)
    host = AllMay()
    submit(app, host)
    assert woken(app) == 1
    with write_tx(app.db) as tx:
        jo, kim = (Intake(tx, who, PROJECT, host) for who in (TRIAGER, REQUESTER))
        jo.ask(jo.triage("r1").scope, "Which one?")
        kim.reply_to("r1", 2, SECRET)
    assert woken(app) == 1
    with write_tx(app.db) as tx:
        jo, kim = (Intake(tx, who, PROJECT, host) for who in (TRIAGER, REQUESTER))
        jo.clarify(jo.triage("r1").scope, frozenset({"copy"}), "Read it")
        jo.accept(jo.triage("r1").scope, "backlog")
        kim.reply(jo.triage("r1").scope, SECRET)
    assert woken(app) == 0


@pytest.mark.parametrize("why", ["no role", "nothing is delivered", "a fault"])
def test_a_request_is_sent_also_when_the_lead_hears_nothing(
    app: AppState, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    host, _ = mount(app)
    if why == "a fault":
        monkeypatch.delattr(dm, "notice")
    else:
        with write_tx(app.db) as tx:
            if why == "no role":
                change_roles(tx, "leader")
            else:
                tx.execute(
                    "INSERT OR REPLACE INTO meta (key, value, updated_at)"
                    " VALUES ('dispatch_enabled', '0', 't')"
                )
    submit(app, host)
    assert woken(app) == 0
    with write_tx(app.db) as tx:
        assert Intake(tx, TRIAGER, PROJECT, host).triage("r1").lead_state == "waiting"


def claim(app: AppState) -> dict | None:
    return deliveries.claim(app.db, app.bus, public_url="http://x", actor_id="system")


@pytest.mark.parametrize("when", ["before the claim", "before it is typed"])
@pytest.mark.parametrize("what", ["Intake off", "another lead", "no triage role", "nothing"])
def test_a_line_that_waits_goes_out_only_while_it_is_true(
    app: AppState, what: str, when: str
) -> None:
    host, _ = mount(app)
    submit(app, host)
    claimed = claim(app) if when == "before it is typed" else None
    if what == "Intake off":
        _switch(app, "plugins", False, 1, ADMIN, plugin="intake")
        with write_tx(app.db) as tx:  # the role ended with it: the switch alone is enough too
            change_roles(tx, "leader", "lead_triage")
    elif what == "another lead":  # the old one still is a lead, so a message may go to it
        with app.db.write() as conn:
            conn.execute(
                "INSERT INTO principals (id,kind,display_name,created_at)"
                " VALUES ('other','agent','other','t')"
            )
            conn.execute(
                "INSERT INTO agents (principal_id,herdr_session,role) VALUES ('other','s','lead')"
            )
            conn.execute("UPDATE projects SET lead_id = 'other' WHERE id = 'pr_1'")
        with write_tx(app.db) as tx:  # the new one takes part, so only the recipient is wrong
            change_roles(tx, "other", "lead_triage")
            assert intake_lead._lead(tx, PROJECT) == "other"
    elif what == "no triage role":
        with write_tx(app.db) as tx:
            change_roles(tx, "leader")
    if claimed is None:
        assert (claim(app) is not None) is (what == "nothing")
    else:
        sent = str(claimed["delivery"]["id"]), str(claimed["attempt_id"])
        if what == "nothing":
            deliveries.started(app.db, app.bus, *sent)
        else:
            with pytest.raises(ApiError, match="request in Intake"):
                deliveries.started(app.db, app.bus, *sent)
    ((state, code),) = app.db.query("SELECT state, last_error FROM deliveries")
    told = app.db.query(
        "SELECT 1 FROM events WHERE type = 'delivery.updated'"
        " AND json_extract(payload, '$.state') = 'obsolete'"
    )
    ended = ("claimed", None, 0) if what == "nothing" else ("obsolete", "intake_over", 1)
    assert (state, code, len(told)) == ended
    assert app.db.query("SELECT 1 FROM notifications") == []
