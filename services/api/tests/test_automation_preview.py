"""CL-312 S2: the PREVIEW of an automation (contract section 13): what it WOULD have done on the project's
recent history. Read-only; nothing runs. In memory."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.domain import automations
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID
from test_automations import ADMIN, CONFIG, MEMBER, P, as_, rule


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "uploads",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    with TestClient(
        create_app(settings), base_url="http://localhost", headers={"origin": settings.public_url}
    ) as c:
        yield c


def make_ticket(client: TestClient, title: str, **more: object) -> str:
    made = client.post("/api/tickets", json={"project": "crewhub-loops", "title": title, **more})
    assert made.status_code == 201, made.text
    return str(made.json()["ticket"]["key"])


def test_a_preview_lists_what_the_automation_would_do_in_order_and_judges_agents_as_the_run_will(
    client: TestClient,
) -> None:
    as_(client, ADMIN)
    state = client.app.state.chl  # type: ignore[attr-defined]
    with (
        state.db.write() as conn
    ):  # letters-lead is a lead of the project, then switched off after the save
        conn.execute(
            "INSERT INTO agent_projects (agent_id, project_id, added_by, added_at)"
            f" SELECT 'letters-lead', id, '{OWNER_ID}', '2026-01-01T00:00:00.000Z' FROM projects"
            " WHERE slug = 'crewhub-loops'"
        )
    bug = make_ticket(client, "A bug", kind="bug")
    task = make_ticket(client, "A task")
    saved = client.post(
        P,
        json=rule(
            name="Look at bugs",
            filters={"kind": "bug"},
            actions=[
                {"type": "add_label", "label": "board"},
                {"type": "ask", "agent": "letters-lead", "instruction": "Please look"},
                {"type": "send_to", "agent": "@lead"},
            ],
        ),
    ).json()["automation"]
    with state.db.write() as conn:
        conn.execute("UPDATE agents SET disabled = 1 WHERE principal_id = 'letters-lead'")
    got = client.get(f"{P}/{saved['id']}/preview")
    assert got.status_code == 200, got.text
    shown = got.json()
    assert shown["ok"] is True and shown["window"]["limit"] == 20
    assert shown["window"]["events"] == len(shown["entries"]) <= 20
    assert [e["ticket"]["key"] for e in shown["entries"][:2]] == [task, bug]  # newest event first
    not_touched, would = shown["entries"][:2]
    assert not_touched["result"] == "not_touched" and "bug" in not_touched["reason"]
    assert not_touched["actions"] == []
    assert would["result"] == "would_act" and would["event"]["type"] == "created"
    assert [(a["type"], a["verdict"]) for a in would["actions"]] == [
        ("add_label", "would"),
        ("ask", "skipped"),  # letters-lead is switched off now: exactly what the run will say
        ("send_to", "would"),
    ]
    assert would["actions"][1]["reason"] == "letters-lead is switched off"
    assert (
        would["actions"][2]["text"] == "would send to loop-lead"
    )  # @lead = the project's lead now
    assert shown["counts"]["wouldAct"] >= 1 and shown["counts"]["stopped"] == 0
    assert sum(shown["counts"].values()) == len(shown["entries"])


def test_two_automations_that_both_send_the_second_is_shown_as_skipped(client: TestClient) -> None:
    as_(client, MEMBER)  # a member may preview
    as_(client, ADMIN)
    make_ticket(client, "A ticket")
    first = client.post(
        P,
        json=rule(name="First", state="on", actions=[{"type": "send_to", "agent": "@lead"}]),
    ).json()["automation"]
    second = client.post(
        P,
        json=rule(
            name="Second",
            actions=[
                {"type": "send_to", "agent": "loop-lead"},
                {"type": "add_label", "label": "board"},
            ],
        ),
    ).json()["automation"]
    as_(client, MEMBER)
    entry = client.get(f"{P}/{second['id']}/preview").json()["entries"][0]  # the newest event
    sends, label = entry["actions"]
    assert sends["verdict"] == "skipped" and sends["reason"] == "already sent by First"
    assert label["verdict"] == "would"  # its other actions still run
    assert entry["others"] == [{"id": first["id"], "name": "First", "acts": True, "sends": True}]
    # an unsaved draft is judged the same way, and one the validator refuses answers ok:false
    draft = client.post(
        P + "/preview",
        json={"automation": rule(name="Draft", actions=[{"type": "send_to", "agent": "@lead"}])},
    ).json()
    assert (
        draft["ok"] is True
        and draft["entries"][0]["actions"][0]["reason"] == "already sent by First"
    )
    refused = client.post(P + "/preview", json={"automation": rule(actions=[{"type": "set_done"}])})
    assert refused.status_code == 200 and refused.json()["ok"] is False
    assert refused.json()["entries"] == [] and refused.json()["errors"][0]["code"] == "never_action"
    # plan() is pure: the same inputs, the same plan, no database in sight
    view = automations.RuleView(
        "r", "R", 0, {"type": "created"}, {}, ({"type": "send_to", "agent": "@lead"},), False
    )
    ticket = automations.TicketView(
        "T-1", "t", "backlog", "task", "normal", frozenset(), OWNER_ID, "user"
    )
    project = automations.ProjectView(
        "lead",
        frozenset(),
        {"lead": automations.AgentFacts(True, "lead", False, True)},
        frozenset(),
    )
    event = automations.EventView("created", 1, "2026-01-01T00:00:00.000Z")
    assert automations.plan([view, view], event, ticket, project) == automations.plan(
        [view, view], event, ticket, project
    )


def test_a_preview_writes_nothing_every_table_has_the_same_rows_before_and_after(
    client: TestClient,
) -> None:
    as_(client, ADMIN)
    state = client.app.state.chl  # type: ignore[attr-defined]
    make_ticket(client, "One")
    saved = client.post(
        P, json=rule(state="on", actions=[{"type": "add_label", "label": "board"}])
    ).json()["automation"]

    def counts() -> dict[str, int]:
        tables = [
            r["name"]
            for r in state.db.query(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        return {t: state.db.query(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"] for t in tables}  # noqa: S608

    before = counts()
    assert client.get(f"{P}/{saved['id']}/preview").status_code == 200
    assert (
        client.post(P + "/preview", json={"automation": rule(), "id": saved["id"]}).status_code
        == 200
    )
    assert client.post(P + "/preview", json={"automation": rule(actions=[])}).status_code == 200
    assert client.get(f"{P}/au_NOSUCHAUTOMATION/preview").status_code == 404
    assert (
        counts() == before
    )  # no row anywhere: no audit entry, no event, no revision, no run, no delivery
    assert state.db.query("SELECT COUNT(*) AS n FROM automation_runs")[0]["n"] == 0


def test_the_scan_is_bounded_by_the_projects_own_events_and_says_when_it_was_cut(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    as_(client, ADMIN)
    saved = client.post(P, json=rule(actions=[{"type": "add_label", "label": "board"}])).json()[
        "automation"
    ]
    state = client.app.state.chl  # type: ignore[attr-defined]
    own = state.db.query(
        "SELECT COUNT(*) AS n FROM events e JOIN tickets t ON t.id = e.ticket_id"
        " WHERE t.project_id = (SELECT id FROM projects WHERE slug = 'crewhub-loops')"
    )[0]["n"]
    cap = (
        own + 3
    )  # CL-466: a cap just above the project's own events (it was 25, with 60 foreign tickets and 40 moves: 2300 requests)
    monkeypatch.setattr(automations, "SCAN_CAP", cap)
    for number in range(
        8
    ):  # more events of ANOTHER project than the room left under the cap: never examined
        made = client.post("/api/tickets", json={"project": "acme-ops", "title": f"Other {number}"})
        assert made.status_code == 201
    shown = client.get(f"{P}/{saved['id']}/preview").json()
    assert shown["window"]["scanned"] == own < cap and shown["window"]["cut"] is False
    assert all(not e["ticket"]["key"].startswith("AO-") for e in shown["entries"])
    key = make_ticket(client, "Busy")  # the project's OWN events now exceed the cap
    version = client.get(f"/api/tickets/{key}").json()["ticket"]["version"]
    for status in ("planned", "backlog") * 3:
        moved = client.post(
            f"/api/tickets/{key}/move", json={"version": version, "status": status, "afterId": None}
        )
        version = moved.json()["ticket"]["version"]
    cut = client.get(f"{P}/{saved['id']}/preview").json()["window"]
    assert cut["scanned"] == cut["scanCap"] == cap and cut["cut"] is True


def test_the_scan_is_cut_only_when_older_events_exist_beyond_the_cap(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-379 (P3): a project with EXACTLY as many events as the cap has nothing older, so the window is not cut; one event fewer in the cap and it is."""
    as_(client, ADMIN)
    saved = client.post(P, json=rule(actions=[{"type": "add_label", "label": "board"}])).json()[
        "automation"
    ]
    state = client.app.state.chl  # type: ignore[attr-defined]
    own = state.db.query(
        "SELECT COUNT(*) AS n FROM events e JOIN tickets t ON t.id = e.ticket_id"
        " WHERE t.project_id = (SELECT id FROM projects WHERE slug = 'crewhub-loops')"
    )[0]["n"]
    assert own >= 2
    monkeypatch.setattr(automations, "SCAN_CAP", own)
    exact = client.get(f"{P}/{saved['id']}/preview").json()["window"]
    assert exact["scanned"] == exact["scanCap"] == own and exact["cut"] is False
    monkeypatch.setattr(automations, "SCAN_CAP", own - 1)
    short = client.get(f"{P}/{saved['id']}/preview").json()["window"]
    assert short["scanned"] == short["scanCap"] == own - 1 and short["cut"] is True


def test_the_preview_reads_a_projects_newest_events_by_an_index(client: TestClient) -> None:
    """CL-379 (P2): the database work is bounded by the cap, not by the history. The real query's plan is a search on `idx_events_project_seq`, never a scan of the events table."""
    state = client.app.state.chl  # type: ignore[attr-defined]
    plan = " | ".join(
        str(r["detail"])
        for r in state.db.query("EXPLAIN QUERY PLAN " + automations.RECENT_EVENTS_SQL, ("pr_x", 5))
    )
    assert "idx_events_project_seq" in plan and "SCAN" not in plan.replace("SEARCH", ""), plan
    assert "TEMP B-TREE" not in plan, plan  # no sorting of a large set either


def test_the_preview_says_a_list_would_be_put_on_the_ticket_and_not_twice() -> None:
    """CL-373 b: pure plan(): the list is put once per rule and ticket."""
    action = {"type": "add_checklist", "title": "Before review", "items": ["a", "b"]}
    view = automations.RuleView("r1", "R", 0, {"type": "created"}, {}, (action,), False)
    project = automations.ProjectView(None, frozenset(), {}, frozenset())
    event = automations.EventView("created", 1, "2026-01-01T00:00:00.000Z")

    def ticket(lists: frozenset[str]) -> automations.TicketView:
        return automations.TicketView(
            "T-1", "t", "backlog", "task", "normal", frozenset(), OWNER_ID, "user", checklists=lists
        )

    [fresh] = automations.plan([view], event, ticket(frozenset()), project)
    assert fresh.actions[0].verdict == "would"
    assert "Before review" in fresh.actions[0].text and "2 lines" in fresh.actions[0].text
    [again] = automations.plan([view], event, ticket(frozenset({"r1"})), project)
    assert again.actions[0].verdict == "skipped"
    assert again.actions[0].reason == automations.CHECKLIST_THERE
