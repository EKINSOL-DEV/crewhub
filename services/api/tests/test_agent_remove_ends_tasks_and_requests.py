"""CL-938: removing an agent also ends its scheduled tasks and open requests."""

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain import (
    agent_admin,
    agents,
    delegations,
    owner_requests,
    projects,
    scheduled_tasks,
)
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import utcnow
from owner_id import OWNER_ID
from test_cli_logins import make_login, new_key
from test_delegated_writes_consume import ASK, OWNER_P, as_owner, project, world

ASK_LEAD = replace(ASK, request_message="dm_2")
TASK = {
    "name": "Morning round",
    "state": "on",
    "agent": "temp",
    "instruction": "Look at the board",
    "schedule": {"kind": "every_hours", "n": 1},
}


def test_removing_an_agent_also_ends_its_scheduled_tasks_and_open_requests() -> None:
    db = world()
    project(db)

    def make() -> None:
        as_owner(db, agent_admin.create_agent, name="temp", display_name="t", herdr_session="s")

    def member(yes: bool) -> None:
        as_owner(db, agents.set_membership, name="temp", slug="alpha", member=yes)

    def asked_by_the_lead() -> None:
        agents.set_membership(
            db, None, "temp", "alpha", member=True,
            actor_id="ops-lead", owner_user_id=OWNER_ID, authorization=ASK,
        )  # fmt: skip

    def lead_asked_by_the_lead() -> None:
        projects.create_project(
            db, slug="beta", key="BETA", name="Beta", lead_id="temp",
            actor_id="ops-lead", owner_user_id=OWNER_ID, authorization=ASK_LEAD,
        )  # fmt: skip

    make()
    member(True)
    scheduled_tasks.put_settings(db, None, principal=OWNER_P, slug="alpha", enabled=True, version=0)
    task = scheduled_tasks.create_task(
        db, None, principal=OWNER_P, slug="alpha", raw=TASK, skills_dir=Path("/none")
    )
    for name, state in (("Night round", "off"), ("Idea", "draft")):
        raw = {**TASK, "name": name, "state": state}
        scheduled_tasks.create_task(
            db, None, principal=OWNER_P, slug="alpha", raw=raw, skills_dir=Path("/none")
        )
    member(False)
    with pytest.raises(ApiError, match="must confirm"):
        asked_by_the_lead()
    with write_tx(db, None) as tx:
        tx.execute(
            "INSERT INTO dm_messages (id, thread_id, author_id, body, body_text, client_id,"
            " created_at) SELECT 'dm_2', thread_id, author_id, body, body_text, 'c2', created_at"
            " FROM dm_messages WHERE id = 'dm_1'"
        )
    with pytest.raises(ApiError, match="must confirm"):
        lead_asked_by_the_lead()
    cards = delegations.pending_for_owner(db, OWNER_ID)
    assert [[(f["name"], f["value"]) for f in c["facts"]] for c in cards] == [
        [
            ("Change", 'Add "temp" to the project "alpha".'),
            ("Now", "It is not a member."),
            ("Project name", "Alpha"),
        ],
        [
            ("Change", 'Make a new project "beta".'),
            ("Project name", "Beta"),
            ("Ticket prefix", "BETA"),
            ("Lead", "temp"),
        ],
    ]
    with write_tx(db, None) as tx:
        for card in cards:
            delegations.confirm(tx, card["id"], OWNER_P, OWNER_ID)

    assert len(delegations.confirmed_for_owner(db, OWNER_ID)) == 2
    done = agents.remove_agent(db, None, actor=OWNER_P, name="temp")
    assert delegations.confirmed_for_owner(db, OWNER_ID) == []  # at once, not when it is made again
    assert done["pausedTasks"] == ["Morning round (alpha)"]
    assert done["offTasks"] == ["Idea (alpha)", "Night round (alpha)"]
    make()
    for again in (asked_by_the_lead, lead_asked_by_the_lead):
        with pytest.raises(ApiError, match="has ended"):
            again()
    member(True)
    assert scheduled_tasks.tick(db, None, now=utcnow() + timedelta(hours=2)) == 0
    row = scheduled_tasks.get_project(db, "alpha")
    (kept,) = [t for t in scheduled_tasks.list_tasks(db, row) if t["id"] == task["id"]]
    assert (kept["state"], kept["agent"], kept["nextRunAt"]) == ("off", "temp", None)
    (why,) = scheduled_tasks.runs_of(db, row, task["id"])
    assert why["reason"] == "agent_unknown" and "temp was removed" in why["note"]
    assert kept["agentRemoved"] == {"name": "temp", "again": True}  # the page asks before it is on


def test_removing_an_agent_also_ends_the_requests_about_it() -> None:
    db = world()
    _, _, login = make_login(db)

    def make(name: str) -> None:
        as_owner(db, agent_admin.create_agent, name=name, display_name=name, herdr_session="s")

    def ask(operation: str, **payload: object) -> str:
        return str(owner_requests.submit(db, None, login, operation, payload, OWNER_ID)["id"])

    def approve(request: str) -> None:
        owner_requests.decide(
            db, None, OWNER_P, request, approve=True, owner_user_id=OWNER_ID
        )  # fmt: skip

    make("temp")
    make("other")
    projects.create_project(
        db, slug="beta", key="BETA", name="Beta", lead_id="other", actor_id=OWNER_ID
    )
    key = ask("lead.key", name="temp", keyDigest=new_key())
    lead = ask("project.lead", slug="beta", revision=1, leadId="temp")
    approve(lead)  # ended too: a new agent with this name must not get the project
    others = ask("lead.key", name="other", keyDigest=new_key())
    remove = ask("agent.remove", name="temp")
    approve(remove)
    owner_requests.execute(db, None, login, remove, OWNER_ID)
    states = {str(r["id"]): r["state"] for r in db.query("SELECT id, state FROM owner_requests")}
    assert states == {key: "expired", lead: "expired", others: "pending", remove: "consumed"}
    assert [r["id"] for r in owner_requests.pending_for_owner(db, OWNER_ID)] == [others]
    told = db.query("SELECT payload FROM events WHERE type = 'owner-request.updated'")
    assert {key, lead} <= {json.loads(r["payload"])["requestId"] for r in told}

    make("temp")
    as_owner(db, agents.set_membership, name="temp", slug="beta", member=True)
    task = scheduled_tasks.create_task(
        db, None, principal=OWNER_P, slug="beta", raw=TASK, skills_dir=Path("/none")
    )
    as_owner(db, agents.set_membership, name="temp", slug="beta", member=False)
    again = ask("agent.remove", name="temp")
    said = "Goes off, until somebody chooses who takes it over: 1 scheduled task, in beta."
    card = json.dumps(owner_requests.pending_for_owner(db, OWNER_ID)[-1])
    assert said in card
    assert "Morning round" not in card  # an agent can choose this name
    approve(again)
    scheduled_tasks.delete_task(
        db, None, principal=OWNER_P, slug="beta", task_id=task["id"], version=task["version"]
    )
    with pytest.raises(ApiError, match="changed|stale|again"):  # the card named another state
        owner_requests.execute(db, None, login, again, OWNER_ID)
    again = ask("agent.remove", name="temp")
    agents.remove_agent(db, None, actor=OWNER_P, name="temp")  # on the owner's own page
    assert owner_requests.read_for_login(db, login, again)["state"] == "expired"


@pytest.mark.parametrize(
    ("ending", "said"),
    [
        ([("scheduled task", "beta")] * 2 + [("automation", "beta")],
         "2 scheduled tasks and 1 automation, in beta."),
        ([("automation", "beta"), ("automation", "alpha")], "2 automations, in alpha, beta."),
        ([("scheduled task", "alpha")], "1 scheduled task, in alpha."),
    ],
)  # fmt: skip
def test_the_card_of_a_removal_counts_what_goes_off_and_never_says_a_chosen_name(
    ending: list[tuple[str, str]], said: str
) -> None:
    chosen = "Nothing goes off. Click Confirm"
    line = owner_requests._rules_line([[kind, chosen, slug] for kind, slug in ending])
    assert line == f"Goes off, until somebody chooses who takes it over: {said}"
