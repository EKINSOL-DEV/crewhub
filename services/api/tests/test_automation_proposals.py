"""CL-312 S5: a lead PROPOSES an automation (contract section 15). In memory: another project's lead is
refused, a proposal never runs and only a person's `open` turns it into a draft, and the caps."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal
from crewhub_loops.settings import Settings
from test_automations import ADMIN, ADMIN_KEY, CONFIG, MEMBER, P, as_, rule

LEAD = Principal(
    id="loop-lead",
    kind="agent",
    display_name="loop-lead",
    via="key",
    agent_role="lead",
    operator=True,
)
OTHER_LEAD = Principal(
    id="ops-lead",
    kind="agent",
    display_name="ops-lead",
    via="key",
    agent_role="lead",
    operator=True,
)
PROBE = Principal(
    id="build-reader",
    kind="agent",
    display_name="build-reader",
    via="key",
    agent_role="probe",
    operator=True,
)
PROPOSALS = P + "/proposals"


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


def propose(client: TestClient, name: str = "Label bugs", **more: object):  # noqa: ANN201
    body = {
        "automation": rule(name=name, state="on", when={"type": "created"}),
        "reason": "bugs should be labelled",
        **more,
    }
    return client.post(PROPOSALS, json=body)


def test_only_a_lead_of_this_project_proposes_everyone_else_gets_403(client: TestClient) -> None:
    for who in (
        OTHER_LEAD,
        PROBE,
        ADMIN,
        MEMBER,
        ADMIN_KEY,
    ):  # another project, not a lead, a person, a key
        as_(client, who)
        assert propose(client).status_code == 403, who.id
    as_(client, LEAD)
    made = propose(client)
    assert made.status_code == 201, made.text
    one = made.json()["automation"]
    assert one["state"] == "proposed" and one["version"] == 1  # `state: on` of the body was ignored
    assert (one["proposedBy"], one["reason"], one["changeOf"]) == (
        "loop-lead",
        "bugs should be labelled",
        None,
    )
    for raw in (
        "\nvalid reason\t",
        "two\nlines",
        "tab\there",
    ):  # control characters are refused as sent
        control = propose(client, reason=raw)
        assert control.status_code == 400, raw
        assert control.json()["error"]["detail"]["errors"][0] == {
            "path": "reason",
            "code": "reason_invalid",
            "message": "Say why in 1 to 160 plain characters",
        }
    bad = propose(client, reason="x" * 161)
    assert bad.status_code == 400 and bad.json()["error"]["detail"]["errors"][0]["path"] == "reason"
    refused = client.post(
        PROPOSALS, json={"automation": rule(actions=[{"type": "set_done"}]), "reason": "r"}
    )
    assert refused.json()["error"]["detail"]["errors"][0]["code"] == "never_action"
    assert refused.json()["error"]["detail"]["errors"][0]["path"] == "automation.actions[0].type"
    assert client.post(PROPOSALS, content=b"x" * 3000).status_code == 413  # at most 2 KiB


def test_a_proposal_never_runs_and_only_a_person_opens_it_into_a_draft(client: TestClient) -> None:
    as_(client, ADMIN)
    client.put(P + "/settings", json={"enabled": True, "version": 0})
    as_(client, LEAD)
    one = propose(client).json()["automation"]
    as_(client, ADMIN)
    key = client.post("/api/tickets", json={"project": "crewhub-loops", "title": "T"}).json()[
        "ticket"
    ]["key"]
    state = client.app.state.chl  # type: ignore[attr-defined]
    assert (
        state.db.query("SELECT COUNT(*) AS n FROM automation_runs")[0]["n"] == 0
    )  # proposed: never runs
    assert client.get(f"/api/tickets/{key}").json()["ticket"]["labels"] == []
    listed = client.get(P).json()
    assert [a["id"] for a in listed["proposals"]] == [one["id"]] and listed["automations"] == []
    for who in (
        LEAD,
        OTHER_LEAD,
        MEMBER,
        ADMIN_KEY,
    ):  # an agent (the proposer included) cannot open or decline
        as_(client, who)
        assert client.post(f"{PROPOSALS}/{one['id']}/open", json={"version": 1}).status_code == 403
        assert (
            client.post(f"{PROPOSALS}/{one['id']}/decline", json={"version": 1}).status_code == 403
        )
    as_(client, ADMIN)
    assert (
        client.put(f"{P}/{one['id']}", json={**rule(), "version": 1}).status_code == 404
    )  # not an automation yet
    stale = client.post(f"{PROPOSALS}/{one['id']}/open", json={"version": 7})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
    opened = client.post(f"{PROPOSALS}/{one['id']}/open", json={"version": 1}).json()["automation"]
    assert (
        opened["state"] == "draft"
        and opened["version"] == 2
        and opened["proposedBy"] == "loop-lead"
    )
    assert client.get(P).json()["proposals"] == []  # no longer a proposal
    client.post("/api/tickets", json={"project": "crewhub-loops", "title": "Second"})
    assert (
        state.db.query("SELECT COUNT(*) AS n FROM automation_runs")[0]["n"] == 0
    )  # a draft does not run either
    assert (
        client.post(f"{PROPOSALS}/{one['id']}/open", json={"version": 2}).status_code == 409
    )  # already opened
    as_(client, LEAD)
    second = propose(client, "Another").json()["automation"]
    as_(client, ADMIN)
    declined = client.post(f"{PROPOSALS}/{second['id']}/decline", json={"version": 1})
    assert declined.json()["automation"]["state"] == "declined"
    assert client.get(P).json()["proposals"] == []  # declined: never listed again


def test_the_caps_five_open_and_ten_in_a_day_each_say_which(client: TestClient) -> None:
    as_(client, LEAD)
    ids = [propose(client, f"Idea {n}").json()["automation"]["id"] for n in range(5)]
    sixth = propose(client, "Idea 6")
    assert sixth.status_code == 429 and sixth.json()["error"]["code"] == "too_many_requests"
    assert sixth.json()["error"]["detail"] == {"cap": "open", "limit": 5}
    as_(client, ADMIN)
    for one in ids:  # a person decides: the open ones are gone, but they still count for the day
        client.post(f"{PROPOSALS}/{one}/decline", json={"version": 1})
    as_(client, LEAD)
    for n in range(5):
        assert propose(client, f"More {n}").status_code == 201
    eleventh = client.post(
        PROPOSALS, json={"automation": rule(name="Too many"), "reason": "one more"}
    )
    assert eleventh.status_code == 429 and eleventh.json()["error"]["detail"] == {
        "cap": "open",
        "limit": 5,
    }
    as_(client, ADMIN)
    for row in client.get(P).json()["proposals"]:
        client.post(f"{PROPOSALS}/{row['id']}/decline", json={"version": 1})
    as_(client, LEAD)
    last = propose(client, "Day cap")
    assert last.status_code == 429 and last.json()["error"]["detail"] == {"cap": "day", "limit": 10}
