"""CL-312 S4: automations RUN (the hook in write_tx, before COMMIT, same transaction). In memory:
fires once, switched off, a failing rule does not touch the write, the never list at run time, and a
send_to gives ONE assigned delivery with the `from system: rule <name>` line."""

import json
import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from comment_notices import has_mention
from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import automation_quiet, automation_run, deliveries, waits
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import parse_iso, to_iso, utcnow
from owner_id import OWNER_ID
from shared_app import served, shared_app
from test_automations import ADMIN, AGENT, P, as_, codes, rule


@pytest.fixture
def client(real_door: object, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """One app for the module (tests/shared_app.py): before every test its database and what a test may leave on it are put back."""
    for app in shared_app(real_door, monkeypatch):
        origin = app.state.chl.settings.public_url  # type: ignore[attr-defined]
        with served(app, headers={"origin": origin}) as c:
            yield c


def switch_on(client: TestClient) -> None:
    as_(client, ADMIN)
    assert client.put(P + "/settings", json={"enabled": True, "version": 0}).status_code == 200


def new_ticket(client: TestClient, title: str = "A ticket") -> str:
    made = client.post("/api/tickets", json={"project": "crewhub-loops", "title": title})
    assert made.status_code == 201, made.text
    return str(made.json()["ticket"]["key"])


def runs(client: TestClient) -> list[dict]:
    state = client.app.state.chl  # type: ignore[attr-defined]
    return [dict(r) for r in state.db.query("SELECT * FROM automation_runs ORDER BY rowid")]


def test_an_automation_fires_once_for_an_event_even_if_the_event_is_evaluated_twice(
    client: TestClient,
) -> None:
    switch_on(client)
    client.post(
        P, json=rule(name="Label", state="on", actions=[{"type": "add_label", "label": "board"}])
    )
    key = new_ticket(client)
    state = client.app.state.chl  # type: ignore[attr-defined]
    [only] = runs(client)
    assert only["outcome"] == "ok"
    assert [la["name"] for la in client.get(f"/api/tickets/{key}").json()["ticket"]["labels"]] == [
        "board"
    ]
    comments = lambda: len(client.get(f"/api/tickets/{key}/comments").json()["comments"])  # noqa: E731
    seen = comments()
    assert seen == 1  # one trace comment: "Automation Label ran: added the label board"
    created = state.db.query_one(
        "SELECT seq FROM events WHERE type = 'ticket.created' ORDER BY seq DESC"
    )
    ticket_id = state.db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"]
    with write_tx(state.db, state.bus) as tx:  # the SAME event, evaluated a second time
        tx.automation_candidates = [
            {
                "seq": created["seq"],
                "type": "ticket.created",
                "ticket_id": ticket_id,
                "project_id": None,
                "payload": {},
            }
        ]
    assert len(runs(client)) == 1 and comments() == seen  # once: no second run, no second comment


def test_nothing_happens_when_the_projects_switch_or_the_automations_state_is_off(
    client: TestClient,
) -> None:
    as_(client, ADMIN)
    client.post(
        P, json=rule(name="On", state="on", actions=[{"type": "add_label", "label": "board"}])
    )
    new_ticket(client)  # the project's switch has never been turned on
    assert runs(client) == []
    switch_on(client)
    off = client.post(P, json=rule(name="Off", state="off")).json()["automation"]
    new_ticket(client, "Second")  # switch on: only the `on` one acts
    assert [r["automation_id"] for r in runs(client)] != [off["id"]] and len(runs(client)) == 1
    state = client.app.state.chl  # type: ignore[attr-defined]
    with state.db.write() as conn:
        conn.execute("UPDATE automation_settings SET enabled = 0")
    new_ticket(client, "Third")
    assert len(runs(client)) == 1  # switched off again: nothing new


def test_a_failing_automation_reserves_nothing_and_the_others_still_run(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch_on(client)
    first = client.post(
        P,
        json=rule(
            name="Breaks",
            state="on",
            actions=[
                {"type": "add_label", "label": "board"},
                {"type": "send_to", "agent": "@lead"},
            ],
        ),
    ).json()["automation"]
    second = client.post(
        P,
        json=rule(
            name="Fine",
            state="on",
            actions=[
                {"type": "add_label", "label": "board"},
                {"type": "send_to", "agent": "@lead"},
            ],
        ),
    ).json()["automation"]
    real = automation_run._apply_add_label

    def boom(tx, rule_view, label, ticket_id, project):  # noqa: ANN001, ANN202
        if rule_view.name == "Breaks":
            tx.execute(
                "UPDATE tickets SET title = 'half done' WHERE id = ?", (ticket_id,)
            )  # then it dies
            raise RuntimeError("a rule bug")
        return real(tx, rule_view, label, ticket_id, project)

    monkeypatch.setattr(automation_run, "_apply_add_label", boom)
    key = new_ticket(client)  # the write COMMITS: 201 above
    detail = client.get(f"/api/tickets/{key}").json()["ticket"]
    assert detail["title"] == "A ticket"  # the broken rule's half-done write was rolled back
    # the failed rule reserved neither the label nor the send: the second one did both
    assert [la["name"] for la in detail["labels"]] == ["board"]
    assert detail["assignee"]["id"] == "loop-lead"
    by_id = {r["automation_id"]: r for r in runs(client)}
    assert by_id[first["id"]]["outcome"] == "failed" and by_id[second["id"]]["outcome"] == "ok"
    assert "already sent" not in by_id[second["id"]]["parts_json"]


def test_the_never_list_is_refused_again_at_run_time(client: TestClient) -> None:
    switch_on(client)
    one = client.post(P, json=rule(name="Tampered", state="on")).json()["automation"]
    state = client.app.state.chl  # type: ignore[attr-defined]
    with state.db.write() as conn:  # a stored body that never passed the validator
        conn.execute(
            "UPDATE automations SET actions_json = ? WHERE id = ?",
            ('[{"type":"set_done"},{"type":"add_label","label":"board"}]', one["id"]),
        )
    key = new_ticket(client)
    [row] = runs(client)
    assert row["outcome"] == "failed" and "refused" in row["parts_json"]
    detail = client.get(f"/api/tickets/{key}").json()["ticket"]
    assert detail["status"] != "done" and detail["labels"] == []  # nothing of it was done


def test_send_to_gives_one_assigned_delivery_and_ask_sets_the_wait_without_reassigning(
    client: TestClient,
) -> None:
    switch_on(client)
    state = client.app.state.chl  # type: ignore[attr-defined]
    with state.db.write() as conn:
        conn.execute(
            "INSERT INTO agent_projects (agent_id, project_id, added_by, added_at)"
            f" SELECT 'letters-lead', id, '{OWNER_ID}', '2026-01-01T00:00:00.000Z' FROM projects WHERE slug = 'crewhub-loops'"
        )
    client.post(
        P, json=rule(name="Hand over", state="on", actions=[{"type": "send_to", "agent": "@lead"}])
    )
    client.post(
        P,
        json=rule(
            name="Ask letters-lead",
            state="on",
            actions=[
                {"type": "ask", "agent": "letters-lead", "instruction": "Please check the plan"}
            ],
        ),
    )
    key = new_ticket(client)
    detail = client.get(f"/api/tickets/{key}").json()["ticket"]
    assert detail["assignee"]["id"] == "loop-lead"  # `ask` never reassigns: the send_to did
    assert detail["waitingOn"]["id"] == "letters-lead"
    ticket_id = state.db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"]
    assigned = state.db.query(
        "SELECT * FROM deliveries WHERE ticket_id = ? AND reason = 'assigned'", (ticket_id,)
    )
    assert len(assigned) == 1 and assigned[0]["recipient_id"] == "loop-lead"
    line = deliveries._route_message(state.db, assigned[0], "http://crewhub.test")
    assert ' from system: automation "Hand over" in ' in line
    asked = state.db.query(
        "SELECT * FROM deliveries WHERE ticket_id = ? AND reason = 'comment'", (ticket_id,)
    )
    assert [a["recipient_id"] for a in asked] == ["letters-lead"]
    assert 'by system: automation "Ask letters-lead"' in deliveries._route_message(
        state.db, asked[0], "http://crewhub.test"
    )
    # what an automation did starts no automation: the runs are exactly the two
    assert len(runs(client)) == 2


@pytest.mark.parametrize(
    "spec",
    [
        rule(
            actions=[
                {
                    "type": "ask",
                    "agent": "@lead",
                    "instruction": "Refer to `@member-a` and @outsider-a",
                }
            ]
        ),
        rule(
            actions=[
                {
                    "type": "ask_person",
                    "person": "@creator",
                    "question": "Use `@member-a` and @outsider-a?",
                }
            ]
        ),
        rule(name="Check `@member-a` and @outsider-a"),
    ],
)
def test_an_automation_copying_a_handle_does_not_send_a_mention(
    client: TestClient, spec: dict[str, object]
) -> None:
    from crewhub_loops.auth.deps import Principal
    from crewhub_loops.auth.write_boundary import judge
    from crewhub_loops.domain.tickets import get_ticket

    switch_on(client)
    made = client.post(P, json={**spec, "state": "on"})
    assert made.status_code == 201, made.text
    key = new_ticket(client)
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    (comment,) = db.query(
        "SELECT c.id, c.body_text FROM comments c JOIN tickets t ON t.id = c.ticket_id"
        " WHERE t.key = ? AND c.body_text LIKE ?",
        (key, "%@member-a%"),
    )
    assert not has_mention(db, comment["id"], "member-a")
    assert "@outsider-a" in comment["body_text"]
    ticket = get_ticket(db, key)
    outsider = Principal(
        id="outsider-a", kind="agent", display_name="A", via="key", agent_role="lead"
    )
    verdict = judge(db, outsider, str(ticket["project_id"]), ticket, comment_only=True)
    assert not verdict.allowed and verdict.leg == "no_standing"


def test_a_write_answers_with_the_committed_ticket_and_its_version_is_usable(
    client: TestClient,
) -> None:
    switch_on(client)
    client.post(
        P, json=rule(name="Hand over", state="on", actions=[{"type": "send_to", "agent": "@lead"}])
    )
    made = client.post("/api/tickets", json={"project": "crewhub-loops", "title": "Final"})
    shown = made.json()["ticket"]
    state = client.app.state.chl  # type: ignore[attr-defined]
    stored = state.db.query_one("SELECT version FROM tickets WHERE key = ?", (shown["key"],))
    assert (
        shown["version"] == stored["version"] and shown["assignee"]["id"] == "loop-lead"
    )  # what the automation did
    patched = client.patch(
        f"/api/tickets/{shown['key']}", json={"version": shown["version"], "title": "Renamed"}
    )
    assert patched.status_code == 200, (
        patched.text
    )  # not a 409: the response carried the real version


def test_every_run_has_its_row_and_its_event_but_a_comment_only_when_something_happened(
    client: TestClient,
) -> None:
    switch_on(client)
    client.post(
        P, json=rule(name="One", state="on", actions=[{"type": "add_label", "label": "board"}])
    )
    client.post(
        P, json=rule(name="Two", state="on", actions=[{"type": "add_label", "label": "board"}])
    )
    key = new_ticket(client)
    state = client.app.state.chl  # type: ignore[attr-defined]
    assert len(runs(client)) == 2  # both ran: the second only found the label taken (benign skip)
    ran = state.db.query("SELECT payload FROM events WHERE type = 'automation.ran'")
    assert len(ran) == 2
    comments = client.get(f"/api/tickets/{key}/comments").json()["comments"]
    assert len(comments) == 1  # "Automation One ran"; the all-skipped run of Two leaves no noise


def test_events_beyond_fifty_in_one_change_are_recorded_never_dropped(client: TestClient) -> None:
    switch_on(client)
    one = client.post(
        P, json=rule(name="Label", state="on", actions=[{"type": "add_label", "label": "board"}])
    ).json()["automation"]
    state = client.app.state.chl  # type: ignore[attr-defined]
    from crewhub_loops.domain.tickets import create_ticket_in_tx

    with write_tx(state.db, state.bus) as tx:  # ONE change makes 51 tickets
        for number in range(51):
            create_ticket_in_tx(
                tx, actor_id=OWNER_ID, project="crewhub-loops", title=f"Bulk {number}", route=False
            )
    rows = runs(client)
    assert len(rows) == 51 and {r["automation_id"] for r in rows} == {one["id"]}
    skipped = [r for r in rows if "too many events in one change (50)" in r["parts_json"]]
    assert len(skipped) == 1 and skipped[0]["outcome"] == "partial" and skipped[0]["needs_you"] == 1
    assert (
        state.db.query_one("SELECT COUNT(*) AS n FROM events WHERE type = 'automation.ran'")["n"]
        == 51
    )


def test_the_reserved_labels_are_refused_at_run_time_as_at_save(
    client: TestClient,
) -> None:
    switch_on(client)
    one = client.post(P, json=rule(name="Tampered", state="on")).json()["automation"]
    state = client.app.state.chl  # type: ignore[attr-defined]
    with (
        state.db.write() as conn
    ):  # a stored body that never passed the validator: a reserved label
        conn.execute(
            "UPDATE automations SET actions_json = ? WHERE id = ?",
            ('[{"type":"add_label","label":"smoke"}]', one["id"]),
        )
    key = new_ticket(client)
    [row] = runs(client)
    assert row["outcome"] == "failed" and "reserved label" in row["parts_json"]
    assert client.get(f"/api/tickets/{key}").json()["ticket"]["labels"] == []


def test_overflow_is_one_summary_row_and_one_event_per_automation_not_one_per_event(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-380: the bookkeeping for events beyond the cap is bounded by the NUMBER OF AUTOMATIONS, not by the size of the change (the issue's 1,000 tickets x 50 rules writes at most 50 overflow rows; here the
    cap is 3, 40 tickets and 5 rules, the same arithmetic: 5 rows, never 5 x 37)."""
    monkeypatch.setattr(automation_run, "MAX_EVENTS", 3)
    switch_on(client)
    for number in range(5):
        client.post(
            P,
            json=rule(
                name=f"Rule {number}", state="on", actions=[{"type": "add_label", "label": "board"}]
            ),
        )
    state = client.app.state.chl  # type: ignore[attr-defined]
    from crewhub_loops.domain.tickets import create_ticket_in_tx

    with write_tx(state.db, state.bus) as tx:  # ONE change makes 40 tickets
        for number in range(40):
            create_ticket_in_tx(
                tx, actor_id=OWNER_ID, project="crewhub-loops", title=f"Bulk {number}", route=False
            )
    rows = runs(client)
    overflow = [r for r in rows if automation_run.OVERFLOW in r["parts_json"]]
    assert len(overflow) == 5, len(overflow)  # one per automation
    assert all(r["outcome"] == "partial" and r["needs_you"] == 1 for r in overflow)
    counts = [json.loads(r["parts_json"])[0]["notHandled"] for r in overflow]
    assert counts == [37] * 5  # 40 events - the 3 handled
    ran = state.db.query_one("SELECT COUNT(*) AS n FROM events WHERE type = 'automation.ran'")["n"]
    assert ran == 3 * 5 + 5  # the handled events' runs + ONE event per overflow row
    assert len(rows) == 3 * 5 + 5


def test_a_run_whose_actions_were_all_skipped_leaves_no_comment(client: TestClient) -> None:
    """CL-380: a disabled-agent skip and an already-assigned send are skipped, not done: the run row says so (a disabled agent still needs a person), the ticket gets no comment."""
    switch_on(client)
    state = client.app.state.chl  # type: ignore[attr-defined]
    with state.db.write() as conn:
        conn.execute(
            "INSERT INTO agent_projects (agent_id, project_id, added_by, added_at)"
            f" SELECT 'letters-lead', id, '{OWNER_ID}', '2026-01-01T00:00:00.000Z' FROM projects WHERE slug = 'crewhub-loops'"
        )
    client.post(
        P,
        json=rule(
            name="Hand over", state="on", actions=[{"type": "send_to", "agent": "letters-lead"}]
        ),
    )
    with state.db.write() as conn:
        conn.execute("UPDATE agents SET disabled = 1 WHERE principal_id = 'letters-lead'")
    key = new_ticket(client)
    only = runs(client)[-1]
    assert only["outcome"] == "partial" and only["needs_you"] == 1  # a person still sees it
    assert (
        client.get(f"/api/tickets/{key}/comments").json()["comments"] == []
    )  # ... but the ticket has no noise
    # an already-assigned send: letters-lead enabled, assigned by the first rule, the second rule (on a move) finds it done
    with state.db.write() as conn:
        conn.execute("UPDATE agents SET disabled = 0 WHERE principal_id = 'letters-lead'")
    client.post(
        P,
        json=rule(
            name="Again",
            state="on",
            when={"type": "moved", "from": None, "to": "planned"},
            actions=[{"type": "send_to", "agent": "letters-lead"}],
        ),
    )
    key2 = new_ticket(client, "Second")  # the first rule hands it to letters-lead: one comment
    assert len(client.get(f"/api/tickets/{key2}/comments").json()["comments"]) == 1
    version = client.get(f"/api/tickets/{key2}").json()["ticket"]["version"]
    moved = client.post(
        f"/api/tickets/{key2}/move", json={"version": version, "status": "planned", "afterId": None}
    )
    assert moved.status_code == 200, moved.text
    last = runs(client)[-1]
    assert last["outcome"] == "ok" and "already assigned" in last["parts_json"]
    assert len(client.get(f"/api/tickets/{key2}/comments").json()["comments"]) == 1  # no new one


# -- CL-312 step 7 (b): the action `ask_person` (contract section 17) --


def ask(person: str = "@creator", question: str = "Is the copy final?") -> dict:
    return {"type": "ask_person", "person": person, "question": question}


def test_the_validator_wants_an_enabled_person_a_plain_question_and_one_ask(
    client: TestClient,
) -> None:
    switch_on(client)
    bad = client.post(P, json=rule(actions=[ask("letters-lead", "see <b>x</b>"), ask(OWNER_ID)]))
    assert bad.status_code == 400
    assert codes(bad) == [
        ("actions[0].person", "person_unknown"),
        ("actions[0].question", "question_not_plain"),
        ("actions[1]", "ask_person_twice"),
    ]


def test_the_ticket_waits_on_the_person_and_done_is_never_set(client: TestClient) -> None:
    switch_on(client)
    assert client.post(P, json=rule(state="on", actions=[ask()])).status_code == 201
    key = new_ticket(client)
    detail = client.get(f"/api/tickets/{key}").json()["ticket"]
    assert detail["waitingOn"]["id"] == OWNER_ID
    assert detail["status"] != "done"
    assert runs(client)[0]["outcome"] == "ok"


def test_an_existing_wait_on_a_person_is_not_overwritten(client: TestClient) -> None:
    switch_on(client)
    state = client.app.state.chl  # type: ignore[attr-defined]
    with state.db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at)"
            " VALUES ('mia2', 'user', 'Mia', '2026-01-01T00:00:00.000Z')"
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, disabled, updated_at)"
            " VALUES ('mia2', 'member', 0, '2026-01-01T00:00:00.000Z')"
        )
    client.post(P, json=rule(name="First", state="on", actions=[ask("mia2")]))
    client.post(P, json=rule(name="Second", state="on", actions=[ask("@creator")]))
    key = new_ticket(client)  # the owner's: the first asks mia2, the second must not take over
    detail = client.get(f"/api/tickets/{key}").json()["ticket"]
    assert detail["waitingOn"]["id"] == "mia2"
    assert sorted(r["outcome"] for r in runs(client)) == ["ok", "partial"]


def test_only_the_automation_road_passes_the_named_may_ask_exception(client: TestClient) -> None:
    switch_on(client)
    key = new_ticket(client)
    state = client.app.state.chl  # type: ignore[attr-defined]
    with write_tx(state.db, state.bus) as tx:
        ticket = tx.query_one("SELECT * FROM tickets WHERE key = ?", (key,))
        assert ticket is not None
        with pytest.raises(ApiError) as plain:  # `system` without the flag: refused
            waits.ask_with_card(tx, ticket, "system", OWNER_ID)
        assert plain.value.code == "forbidden"
        with pytest.raises(ApiError) as other:  # the flag with another actor: refused
            waits.ask_with_card(tx, ticket, "letters-lead", OWNER_ID, automation=True)
        assert other.value.code == "forbidden"
        assert waits.ask_with_card(tx, ticket, "system", OWNER_ID, automation=True) == OWNER_ID


def test_the_question_shows_on_the_waiting_page_and_one_rule_asks_once_a_day(
    client: TestClient,
) -> None:
    switch_on(client)
    state = client.app.state.chl  # type: ignore[attr-defined]
    assert client.post(P, json=rule(state="on", actions=[ask()])).status_code == 201
    key = new_ticket(client)
    ticket_id = state.db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"]
    context = client.get("/api/activity/context", params={"ticket": ticket_id}).json()
    question = context["items"][0]["question"]
    assert question["text"] == "Is the copy final?" and question["by"]["id"] == "system"
    # the person answers (the wait is cleared); the SAME rule fires on a new event: no second ask
    with state.db.write() as conn:
        conn.execute("UPDATE tickets SET waiting_on_id = NULL WHERE id = ?", (ticket_id,))
    second = new_ticket(client, "Another")
    other_id = state.db.query_one("SELECT id FROM tickets WHERE key = ?", (second,))["id"]
    assert client.get(f"/api/tickets/{second}").json()["ticket"]["waitingOn"]["id"] == OWNER_ID
    with state.db.write() as conn:
        conn.execute("UPDATE tickets SET waiting_on_id = NULL WHERE id = ?", (other_id,))
    rule_row = state.db.query_one("SELECT id FROM automations LIMIT 1")
    view = automation_run.rules._rule_view(
        state.db.query_one("SELECT * FROM automations WHERE id = ?", (rule_row["id"],))
    )
    with write_tx(state.db, state.bus) as tx:
        assert automation_run._asked_lately(tx, view, ticket_id, OWNER_ID) is True
        assert automation_run._asked_lately(tx, view, ticket_id, "someone") is False
        # CL-411: the database is asked for the last successful ask, not a window of the latest runs:
        # sixty newer runs that only skipped cannot push the ask out of sight
        project = tx.query_one("SELECT project_id FROM tickets WHERE id = ?", (ticket_id,))[
            "project_id"
        ]
        for n in range(60):
            tx.execute(
                "INSERT INTO automation_runs (id, automation_id, project_id, ticket_id, event_seq, ts, outcome, parts_json)"
                " VALUES (?, ?, ?, ?, ?, ?, 'ok', ?)",
                (
                    f"ar_skip{n:04d}",
                    view.id,
                    project,
                    ticket_id,
                    10_000 + n,
                    to_iso(utcnow()),
                    '[{"action": "ask_person", "ok": true, "skipped": true}]',
                ),
            )
        assert automation_run._asked_lately(tx, view, ticket_id, OWNER_ID) is True


def test_the_template_filter_matches_only_tickets_made_from_that_template(
    client: TestClient,
) -> None:
    """CL-373: filters.template reads `ticket_template_use`; an unknown template is refused at save."""
    switch_on(client)
    refused = client.post(P, json=rule(filters={"template": "no-such"}))
    assert refused.status_code == 400 and codes(refused) == [
        ("filters.template", "template_unknown")
    ]
    made = client.post(P, json=rule(state="on", filters={"template": "bug"}))
    assert made.status_code == 201, made.text
    base = {"project": "crewhub-loops", "title": "T"}
    from_template = client.post("/api/tickets", json={**base, "template": "bug"}).json()["ticket"]
    plain = client.post("/api/tickets", json=base).json()["ticket"]
    assert "board" in [label["name"] for label in from_template["labels"]]
    assert '"template":"bug"' in runs(client)[-1]["parts_json"]  # the run record names it
    assert plain["labels"] == []


def quiet_rule(**more: object) -> dict:
    return rule(state="on", when={"type": "quiet", "in": "in_progress", "minutes": 15}, **more)


def make_in_progress(client: TestClient, count: int) -> list[str]:
    state = client.app.state.chl  # type: ignore[attr-defined]
    keys = [new_ticket(client, f"Q{n}") for n in range(count)]
    with state.db.write() as conn:
        conn.execute(
            "UPDATE tickets SET status = 'review' WHERE status = 'in_progress'"
        )  # the seed
        for key in keys:
            conn.execute("UPDATE tickets SET status = 'in_progress' WHERE key = ?", (key,))
    return keys


def later(minutes: int) -> datetime:
    return utcnow() + timedelta(minutes=minutes)


def test_the_quiet_job_handles_a_capped_number_per_tick_and_each_stretch_once(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-312 7a: at most MAX_PER_TICK quiet events per tick (the rest next tick), idempotent per stretch."""
    switch_on(client)
    automation_quiet.reset()
    state = client.app.state.chl  # type: ignore[attr-defined]
    assert client.post(P, json=quiet_rule()).status_code == 201
    keys = make_in_progress(client, 3)
    monkeypatch.setattr(automation_quiet, "MAX_PER_TICK", 2)
    tied = utcnow()  # every ticket quiet since the SAME moment: the order is by id, no crash
    monkeypatch.setattr(
        automation_quiet, "people_activity", lambda tx, ticket_id, stop_at, **kw: tied
    )
    now = later(60)
    assert automation_quiet.tick(state.db, state.bus, now=now) == 2
    assert automation_quiet.tick(state.db, state.bus, now=now) == 1  # the third waited
    assert automation_quiet.tick(state.db, state.bus, now=now) == 0  # every stretch done once
    assert len(runs(client)) == 3
    done = state.db.query_one("SELECT status FROM tickets WHERE key = ?", (keys[0],))
    assert done["status"] == "in_progress"  # nothing moved a ticket


def test_the_rules_own_trace_does_not_restart_the_quiet_stretch_a_person_does(
    client: TestClient,
) -> None:
    switch_on(client)
    automation_quiet.reset()
    state = client.app.state.chl  # type: ignore[attr-defined]
    assert (
        client.post(
            P, json=quiet_rule(actions=[{"type": "ask", "agent": "@lead", "instruction": "Check"}])
        ).status_code
        == 201
    )
    key = make_in_progress(client, 1)[0]
    assert automation_quiet.tick(state.db, state.bus, now=later(60)) == 1
    assert (
        len(client.get(f"/api/tickets/{key}/comments").json()["comments"]) == 2
    )  # its two trace lines
    assert automation_quiet.tick(state.db, state.bus, now=later(120)) == 0  # not activity
    said = client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": "still on it"})
    assert said.status_code in (200, 201), said.text
    assert automation_quiet.tick(state.db, state.bus, now=later(240)) == 1  # a new stretch


def test_the_quiet_pass_reaches_every_ticket_and_a_rule_that_does_not_match_eats_no_cap(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside review r1 on 7a: a small scan window still reaches ticket N+1 (a cursor), and tickets the rule's
    filter excludes do not use the per-tick cap."""
    switch_on(client)
    automation_quiet.reset()
    state = client.app.state.chl  # type: ignore[attr-defined]
    assert client.post(P, json=quiet_rule(filters={"kind": "bug"})).status_code == 201
    keys = make_in_progress(client, 4)  # four tasks the filter excludes
    bug = client.post(
        "/api/tickets", json={"project": "crewhub-loops", "title": "B", "kind": "bug"}
    )
    with state.db.write() as conn:
        conn.execute(
            "UPDATE tickets SET status = 'in_progress' WHERE key = ?",
            (bug.json()["ticket"]["key"],),
        )
    monkeypatch.setattr(automation_quiet, "SCAN_PER_PAIR", 2)
    monkeypatch.setattr(automation_quiet, "MAX_SCAN", 2)
    monkeypatch.setattr(automation_quiet, "MAX_PER_TICK", 1)
    handled = [automation_quiet.tick(state.db, state.bus, now=later(60)) for _ in range(4)]
    assert sum(handled) == 1 and len(runs(client)) == 1  # the 5th ticket was reached, once
    assert keys  # the four tasks never became events


def test_add_checklist_puts_one_fixed_list_on_the_ticket_once_per_rule(client: TestClient) -> None:
    """CL-373 b: the run adds the list once (the same event twice, another event of the same rule: one list),
    the ticket detail shows it, a bad list is refused at save, and the list cannot be changed or deleted."""
    import sqlite3

    switch_on(client)
    bad = client.post(P, json=rule(name="Bad", actions=[{"type": "add_checklist", "items": []}]))
    assert ("actions[0].items", "checklist_items") in codes(bad)
    for items in (["x"] * 9, ["<b>no</b>"], ["a" * 121], [1]):
        refused = client.post(
            P, json=rule(name="Bad", actions=[{"type": "add_checklist", "items": items}])
        )
        assert refused.status_code == 422 or refused.status_code == 400, items
    made = client.post(
        P,
        json=rule(
            name="Checks",
            state="on",
            actions=[
                {
                    "type": "add_checklist",
                    "title": "Before review",
                    "items": ["Tests run", "Docs read"],
                }
            ],
        ),
    )
    assert made.status_code == 201, made.text
    key = new_ticket(client)
    [first] = runs(client)
    assert first["outcome"] == "ok"
    [lst] = client.get(f"/api/tickets/{key}").json()["ticket"]["checklists"]
    assert lst["title"] == "Before review" and lst["automation"]["name"] == "Checks"
    assert [(i["text"], i["done"], i["doneBy"]) for i in lst["items"]] == [
        ("Tests run", False, None),
        ("Docs read", False, None),
    ]
    state = client.app.state.chl  # type: ignore[attr-defined]
    ticket_id = state.db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"]
    created = state.db.query_one(
        "SELECT seq FROM events WHERE type = 'ticket.created' ORDER BY seq DESC"
    )
    with write_tx(state.db, state.bus) as tx:  # the same event again: once
        tx.automation_candidates = [
            {
                "seq": created["seq"],
                "type": "ticket.created",
                "ticket_id": ticket_id,
                "project_id": None,
                "payload": {},
            }
        ]
    assert len(runs(client)) == 1
    assert state.db.query_one("SELECT count(*) AS n FROM ticket_checklists")["n"] == 1
    # another event of the same rule on the same ticket: skipped as benign (no second list, no problem)
    with write_tx(state.db, state.bus) as tx:
        tx.automation_candidates = [
            {
                "seq": created["seq"] + 100000,
                "type": "ticket.created",
                "ticket_id": ticket_id,
                "project_id": None,
                "payload": {},
            }
        ]
    assert state.db.query_one("SELECT count(*) AS n FROM ticket_checklists")["n"] == 1
    # the list is fixed: no change of the list or of a line's text, no delete; only a tick moves
    with state.db.write() as conn:
        with pytest.raises(sqlite3.IntegrityError, match="checklist_fixed"):
            conn.execute("UPDATE ticket_checklists SET title = 'x'")
        with pytest.raises(sqlite3.IntegrityError, match="checklist_fixed"):
            conn.execute("UPDATE ticket_checklist_items SET text = 'x'")
        with pytest.raises(sqlite3.IntegrityError, match="checklist_fixed"):
            conn.execute("DELETE FROM ticket_checklist_items")
        with pytest.raises(sqlite3.IntegrityError, match="checklist_fixed"):
            conn.execute("DELETE FROM ticket_checklists")
        conn.execute(
            f"UPDATE ticket_checklist_items SET done = 1, done_by = '{OWNER_ID}', done_at = '2026-10-15T00:00:00Z' WHERE position = 0"
        )


def test_only_a_person_ticks_a_line_of_a_rules_list_and_a_second_tick_changes_nothing(
    client: TestClient,
) -> None:
    """CL-373 b slice 2: the tick route (PUT .../checklists/{id}/items/{id}): a person ticks and
    unticks; an agent key is refused (it reads); a line of another list or ticket is a 404; the same
    state twice writes and emits nothing; the ticket's version does not move."""
    switch_on(client)
    client.post(
        P,
        json=rule(
            name="Checks", state="on", actions=[{"type": "add_checklist", "items": ["One", "Two"]}]
        ),
    )
    key = new_ticket(client)
    other = new_ticket(client, "Another")
    ticket = client.get(f"/api/tickets/{key}").json()["ticket"]
    [lst] = ticket["checklists"]
    first, second = lst["items"]
    url = f"/api/tickets/{key}/checklists/{lst['id']}/items"
    state = client.app.state.chl  # type: ignore[attr-defined]
    events = lambda: state.db.query_one("SELECT count(*) AS n FROM events")["n"]  # noqa: E731
    as_(client, AGENT)
    refused = client.put(f"{url}/{first['id']}", json={"done": True})
    assert refused.status_code == 403
    as_(client, ADMIN)
    ticked = client.put(f"{url}/{first['id']}", json={"done": True})
    assert ticked.status_code == 200, ticked.text
    [after] = ticked.json()["ticket"]["checklists"]
    assert [i["done"] for i in after["items"]] == [True, False]
    assert after["items"][0]["doneBy"]["id"] == ADMIN.id and after["items"][0]["doneAt"]
    assert ticked.json()["ticket"]["version"] == ticket["version"]  # a tick is not an edit
    seen = events()
    again = client.put(f"{url}/{first['id']}", json={"done": True})
    assert (
        again.status_code == 200 and events() == seen
    )  # the same state: nothing written, nothing emitted
    cleared = client.put(f"{url}/{first['id']}", json={"done": False}).json()["ticket"]
    assert [i["done"] for i in cleared["checklists"][0]["items"]] == [False, False]
    assert cleared["checklists"][0]["items"][0]["doneBy"] is None
    assert client.put(f"{url}/it_nope", json={"done": True}).status_code == 404
    wrong = f"/api/tickets/{other}/checklists/{lst['id']}/items/{second['id']}"
    assert (
        client.put(wrong, json={"done": True}).status_code == 404
    )  # the list is on the other ticket


def test_a_rule_stopped_by_another_leaves_a_durable_row_and_a_failed_hook_leaves_none(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-424: the evaluation of a quiet stretch is the rule's run row, written by the hook: a rule that
    a stopAfter kept back has one (so it never comes back, also after a restart); a hook that
    failed has none (so the next tick tries again)."""
    switch_on(client)
    automation_quiet.reset()
    state = client.app.state.chl  # type: ignore[attr-defined]
    first = client.post(P, json=quiet_rule(name="First", stopAfter=True))
    second = client.post(P, json=quiet_rule(name="Second"))
    assert first.status_code == 201 and second.status_code == 201
    make_in_progress(client, 1)
    real = automation_run._run_event

    def broken(tx: object, candidate: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(automation_run, "_run_event", broken)
    assert automation_quiet.tick(state.db, state.bus, now=later(60)) == 1
    assert runs(client) == []  # the hook failed: nothing was evaluated
    monkeypatch.setattr(automation_run, "_run_event", real)
    assert automation_quiet.tick(state.db, state.bus, now=later(60)) == 1  # tried again
    assert sorted(r["outcome"] for r in runs(client)) == ["ok", "ok"]  # the run + the stopped row
    automation_quiet.reset()  # a restart forgets the cursors, not what was evaluated
    assert automation_quiet.tick(state.db, state.bus, now=later(60)) == 0


def test_the_quiet_pass_visits_a_bounded_number_of_pairs_and_rotates(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch_on(client)
    automation_quiet.reset()
    state = client.app.state.chl  # type: ignore[attr-defined]
    for minutes in (15, 30):
        made = client.post(
            P,
            json=rule(
                name=f"Q{minutes}",
                state="on",
                when={"type": "quiet", "in": "in_progress", "minutes": minutes},
            ),
        )
        assert made.status_code == 201
    make_in_progress(client, 1)
    monkeypatch.setattr(automation_quiet, "MAX_PAIRS", 1)
    handled = [automation_quiet.tick(state.db, state.bus, now=later(120)) for _ in range(3)]
    assert handled == [1, 1, 0]  # one pair per tick, the other next, then nothing left
    assert len(runs(client)) == 2


def test_the_pair_that_has_more_to_read_does_not_hold_the_next_one(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-424 r1: the starting pair moves on after EVERY visit; each pair keeps its own cursor."""
    switch_on(client)
    automation_quiet.reset()
    state = client.app.state.chl  # type: ignore[attr-defined]
    for where in ("in_progress", "review"):
        when = {"type": "quiet", "in": where, "minutes": 15}
        made = client.post(P, json=rule(name=f"Q {where}", state="on", when=when))
        assert made.status_code == 201, made.text
    make_in_progress(client, 3)
    lone = new_ticket(client, "Lone")
    with state.db.write() as conn:
        conn.execute("UPDATE tickets SET status = 'review' WHERE key = ?", (lone,))
    monkeypatch.setattr(automation_quiet, "SCAN_PER_PAIR", 1)  # a pair is never finished in one go
    monkeypatch.setattr(automation_quiet, "MAX_PAIRS", 1)
    automation_quiet.tick(state.db, state.bus, now=later(60))  # the in_progress pair
    automation_quiet.tick(state.db, state.bus, now=later(60))  # the next pair, not the same again
    ran = {r["ticket_id"] for r in runs(client)}
    marks = ",".join("?" * len(ran))
    review = state.db.query(  # (the seed holds review tickets older than the lone one)
        f"SELECT 1 FROM tickets WHERE status = 'review' AND id IN ({marks})",
        tuple(ran),  # noqa: S608
    )
    assert review, "the second pair was never visited"


def test_the_hooks_have_the_ticks_deadline_and_what_they_did_not_reach_is_offered_again(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch_on(client)
    automation_quiet.reset()
    state = client.app.state.chl  # type: ignore[attr-defined]
    assert client.post(P, json=quiet_rule()).status_code == 201
    make_in_progress(client, 1)
    monkeypatch.setattr(automation_quiet, "_deadlines", lambda start: (start + 60, start - 1))
    assert automation_quiet.tick(state.db, state.bus, now=later(60)) == 1
    assert runs(client) == []  # the hook was out of time: the event waits, nothing is lost
    monkeypatch.undo()
    assert automation_quiet.tick(state.db, state.bus, now=later(60)) == 1  # offered again
    assert len(runs(client)) == 1


def test_a_failing_event_waits_its_turn_and_the_tickets_behind_it_still_run(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 21st ticket: an event whose hook always fails backs off (2, 4 ... ticks) instead of taking a cap
    slot every tick; it is retried later, never dropped."""
    switch_on(client)
    automation_quiet.reset()
    state = client.app.state.chl  # type: ignore[attr-defined]
    assert client.post(P, json=quiet_rule()).status_code == 201
    keys = make_in_progress(client, 3)
    bad = state.db.query_one("SELECT id FROM tickets WHERE key = ?", (keys[0],))["id"]
    real = automation_run._run_event

    def flaky(tx: object, candidate: dict) -> None:
        if candidate["ticket_id"] == bad:
            raise RuntimeError("boom")
        real(tx, candidate)  # type: ignore[arg-type]

    monkeypatch.setattr(automation_quiet, "MAX_PER_TICK", 2)
    monkeypatch.setattr(automation_run, "_run_event", flaky)
    automation_quiet.tick(state.db, state.bus, now=later(60))
    automation_quiet.tick(state.db, state.bus, now=later(60))
    assert len(runs(client)) == 2  # the third ticket ran on the 2nd tick, behind the failing one
    assert bad not in {r["ticket_id"] for r in runs(client)}
    monkeypatch.setattr(automation_run, "_run_event", real)  # the cause is gone: it is retried
    for _ in range(8):
        automation_quiet.tick(state.db, state.bus, now=later(60))
    assert bad in {r["ticket_id"] for r in runs(client)}


def test_a_tickets_clock_counts_people_per_source_with_the_link_rule_and_stops_between_sources(
    client: TestClient,
) -> None:
    """CL-429: the quiet clock reads the newest time per source (a system row is not activity; a re-added
    link target is not new; a new one is) and gives up between two sources when its time is out."""
    switch_on(client)
    state = client.app.state.chl  # type: ignore[attr-defined]
    key = make_in_progress(client, 1)[0]
    tid = state.db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"]
    old, mid, new = (
        "2026-01-01T00:00:00.000Z",
        "2026-01-02T00:00:00.000Z",
        "2026-01-03T00:00:00.000Z",
    )
    link = '{"type":"url","ref":"https://example.test/a"}'
    with state.db.write() as conn:
        conn.execute("UPDATE tickets SET status_changed_at = ? WHERE id = ?", (old, tid))
        conn.execute(  # a system comment: not activity
            "INSERT INTO comments (id, ticket_id, root_id, author_id, kind, body_json, body_text, created_at)"
            " VALUES ('cm_s', ?, 'cm_s', 'system', 'normal', '{}', 'x', ?)",
            (tid, new),
        )
        for stamp in (mid, new):  # the same target added twice: only the FIRST add counts
            conn.execute(
                "INSERT INTO ticket_history (ticket_id, actor_id, field, new, ts)"
                f" VALUES (?, '{OWNER_ID}', 'link.added', ?, ?)",
                (tid, link, stamp),
            )
    with write_tx(state.db, state.bus) as tx:
        far = time.monotonic() + 60
        assert automation_quiet.people_activity(tx, tid, far) == parse_iso(mid)
        with pytest.raises(automation_quiet.OutOfTimeError):
            automation_quiet.people_activity(tx, tid, 0.0)


def test_the_link_clock_is_never_computed_from_a_cut_read(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The outside review on #811: a live old link A, a recent add of B, then churn on a URL that has A's identity. The exact
    clock is B's add (10:10: not quiet at 10:12 for 5 minutes); with a bound that would cut B's row away the
    ticket is undecided, never quiet; and 60 re-adds of one target stay at its first add (the postman's rule)."""
    switch_on(client)
    state = client.app.state.chl  # type: ignore[attr-defined]
    key = make_in_progress(client, 1)[0]
    tid = state.db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"]
    early = "2026-01-01T08:00:00.000Z"
    link_b = '{"type":"url","ref":"https://example.test/b"}'
    churn = '{"type":"url","ref":"https://example.test/a?variant=2"}'  # the identity of A
    with state.db.write() as conn:
        conn.execute("UPDATE tickets SET status_changed_at = ? WHERE id = ?", (early, tid))
        conn.execute(
            "INSERT INTO links (id, ticket_id, type, ref, url, added_by, created_at)"
            " VALUES ('ln_a', ?, 'url', 'https://example.test/a', 'https://example.test/a',"
            f" '{OWNER_ID}', ?)",
            (tid, early),
        )
        rows = [(link_b, "2026-01-01T10:10:00.000Z")]  # B, added recently
        rows += [(churn, f"2026-01-01T10:{11 + n % 40:02d}:00.000Z") for n in range(12)]
        for new, stamp in rows:
            conn.execute(
                "INSERT INTO ticket_history (ticket_id, actor_id, field, new, ts)"
                f" VALUES (?, '{OWNER_ID}', 'link.added', ?, ?)",
                (tid, new, stamp),
            )
    with write_tx(state.db, state.bus) as tx:
        far = time.monotonic() + 60
        assert automation_quiet.people_activity(tx, tid, far) == parse_iso(
            "2026-01-01T10:10:00.000Z"
        )
        monkeypatch.setattr(automation_quiet, "LINK_ROWS_MAX", 10)  # the window would drop B
        automation_quiet._limits.clear()
        with pytest.raises(automation_quiet.UndecidedError):
            automation_quiet.people_activity(tx, tid, far)
        assert (tid, "links") in automation_quiet._limits


def test_a_limit_is_said_once_after_the_commit_and_a_failed_notice_is_retried_without_a_new_read(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch_on(client)
    automation_quiet.reset()
    state = client.app.state.chl  # type: ignore[attr-defined]
    assert client.post(P, json=quiet_rule()).status_code == 201
    key = make_in_progress(client, 1)[0]
    tid = state.db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"]
    with state.db.write() as conn:
        for n in range(3):
            conn.execute(
                "INSERT INTO ticket_history (ticket_id, actor_id, field, new, ts)"
                f" VALUES (?, '{OWNER_ID}', 'link.added', ?, ?)",
                (
                    tid,
                    f'{{"type":"url","ref":"https://example.test/x{n}"}}',
                    "2026-01-01T00:00:00.000Z",
                ),
            )
    monkeypatch.setattr(automation_quiet, "LINK_ROWS_MAX", 2)
    from crewhub_loops.domain import tickets  # noqa: PLC0415

    real = tickets.plain_doc

    def broken(text: str) -> dict:
        raise RuntimeError("boom")

    def said() -> int:
        return len(
            state.db.query(
                "SELECT 1 FROM comments WHERE ticket_id = ? AND author_id = 'system'"
                " AND body_text LIKE 'Quiet automations cannot decide%'",
                (tid,),
            )
        )

    monkeypatch.setattr(tickets, "plain_doc", broken)
    automation_quiet.tick(state.db, state.bus, now=later(60))
    assert said() == 0 and (tid, "links") not in automation_quiet._said  # not said, not marked
    # CL-432: the ticket is not read again (the scan visits nothing) and the notice is still owed
    monkeypatch.setattr(automation_quiet, "_visit", lambda *a, **k: (0, 0))
    monkeypatch.setattr(tickets, "plain_doc", real)
    automation_quiet.tick(state.db, state.bus, now=later(60))
    automation_quiet.tick(state.db, state.bus, now=later(60))
    assert said() == 1 and runs(client) == []  # said once; the ticket did not fire


def test_a_ticket_that_runs_out_of_time_does_not_starve_the_quiet_one_before_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch_on(client)
    automation_quiet.reset()
    state = client.app.state.chl  # type: ignore[attr-defined]
    assert client.post(P, json=quiet_rule()).status_code == 201
    keys = make_in_progress(client, 2)  # A is the older one, B the slow one
    slow = state.db.query_one("SELECT id FROM tickets WHERE key = ?", (keys[1],))["id"]
    real = automation_quiet.people_activity

    def clock(tx: object, ticket_id: str, stop_at: float, **kw: object) -> object:
        if ticket_id == slow:
            raise automation_quiet.OutOfTimeError
        return real(tx, ticket_id, stop_at, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(automation_quiet, "people_activity", clock)
    for _ in range(2):  # B times out twice
        automation_quiet.tick(state.db, state.bus, now=later(60))
    ran = {r["ticket_id"] for r in runs(client)}
    assert len(ran) == 1 and slow not in ran  # A ran on the first tick, B is still waiting


def test_a_clock_that_runs_out_after_the_last_ticket_still_acts_on_the_tickets_found(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside review r2 on #803: when the time passes during the LAST ticket's reads (nothing raises), what was found quiet is
    acted on all the same: two visits in a row make progress."""
    switch_on(client)
    automation_quiet.reset()
    state = client.app.state.chl  # type: ignore[attr-defined]
    assert client.post(P, json=quiet_rule()).status_code == 201
    make_in_progress(client, 2)
    real = automation_quiet.people_activity
    clock = {"now": 0.0}

    def slow(tx: object, ticket_id: str, stop_at: float, **kw: object) -> object:
        found = real(tx, ticket_id, 1e9, **kw)  # type: ignore[arg-type]
        clock["now"] += 100.0  # the read took longer than the whole tick
        return found

    monkeypatch.setattr(automation_quiet, "people_activity", slow)
    # the job's own clock is the fake one; its hooks keep the real one (their deadline is far away)
    monkeypatch.setattr(automation_quiet, "time", SimpleNamespace(monotonic=lambda: clock["now"]))
    monkeypatch.setattr(
        automation_quiet, "_deadlines", lambda start: (1.0, time.monotonic() + 3600)
    )
    assert automation_quiet.tick(state.db, state.bus, now=later(60)) == 2
    assert len(runs(client)) == 2


def test_a_pending_notice_whose_ticket_was_archived_is_dropped_and_never_written(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch_on(client)
    automation_quiet.reset()
    state = client.app.state.chl  # type: ignore[attr-defined]
    assert client.post(P, json=quiet_rule()).status_code == 201
    key = make_in_progress(client, 1)[0]
    tid = state.db.query_one("SELECT id FROM tickets WHERE key = ?", (key,))["id"]
    with state.db.write() as conn:
        for n in range(3):
            conn.execute(
                "INSERT INTO ticket_history (ticket_id, actor_id, field, new, ts)"
                f" VALUES (?, '{OWNER_ID}', 'link.added', ?, '2026-01-01T00:00:00.000Z')",
                (tid, f'{{"type":"url","ref":"https://example.test/y{n}"}}'),
            )
    monkeypatch.setattr(automation_quiet, "LINK_ROWS_MAX", 2)
    from crewhub_loops.domain import tickets  # noqa: PLC0415

    real = tickets.plain_doc
    monkeypatch.setattr(tickets, "plain_doc", lambda text: (_ for _ in ()).throw(RuntimeError("x")))
    automation_quiet.tick(state.db, state.bus, now=later(60))
    assert (tid, "links") in automation_quiet._limits  # owed
    with state.db.write() as conn:
        conn.execute(
            "UPDATE tickets SET archived_at = '2026-01-02T00:00:00.000Z' WHERE id = ?", (tid,)
        )
    monkeypatch.setattr(tickets, "plain_doc", real)
    automation_quiet.tick(state.db, state.bus, now=later(60))
    assert (tid, "links") not in automation_quiet._limits  # dropped
    assert not state.db.query(
        "SELECT 1 FROM comments WHERE ticket_id = ? AND author_id = 'system'"
        " AND body_text LIKE 'Quiet automations cannot decide%'",
        (tid,),
    )
    monkeypatch.setattr(automation_quiet, "MAX_OWED", 2)  # and the owed set is bounded
    for n in range(5):
        automation_quiet._owe((f"tk_{n}", "links"))
    assert len(automation_quiet._limits) == 2
