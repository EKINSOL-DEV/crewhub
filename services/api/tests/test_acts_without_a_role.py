"""CL-853: what goes on without a question to the roles, with the project roles on and nobody
holding one. Four writes act in a project and ask nothing, each because the right to do it was asked
elsewhere: a finished deploy, putting the sample project away, removing an agent, and the owner's
new project with its lead (`test_leads_from_web`). And two things that no role decides: refreshing a link, and reading the
burn-up of a milestone."""

from collections.abc import Iterator
from typing import Any

import pytest

import test_permission_parity as parity
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.domain import held_roles, project_access, role_asks, tutorial
from crewhub_loops.links.service import get_service
from permission_parity_world import OPERATOR, PROJECT_LEAD, WHO, World
from test_permission_parity import world as world

__all__ = ["world"]
MEMBER = WHO["member"]
# A road on this list asks no role on purpose. One that asks after all belongs in `catalogue.ROADS`.
FOUR = (
    ("POST", "/api/deploys/{ident}/report"),
    ("DELETE", "/api/tutorial"),
    ("DELETE", "/api/agents/{name}"),
    ("POST", "/api/leads"),
)


class Roles:
    """`on()`: the roles are on and nobody holds one. `asked`: every question since then."""

    def __init__(self, patch: pytest.MonkeyPatch) -> None:
        self.patch, self.asked = patch, list[Any]()
        for name in ("ask", "ask_change"):
            patch.setattr(role_asks, name, self._heard(getattr(role_asks, name)))

    def _heard(self, real: Any) -> Any:
        def ask(*given: Any, **more: Any) -> Any:
            self.asked.append(given[1:3])
            return real(*given, **more)

        return ask

    def on(self) -> None:
        self.asked.clear()
        self.patch.setattr(project_access, "position", lambda _: "on")
        self.patch.setattr(held_roles, "kinds", lambda *_: ())


@pytest.fixture
def roles(monkeypatch: pytest.MonkeyPatch) -> Iterator[Roles]:
    yield Roles(monkeypatch)


def ok(answer: Any) -> Any:
    assert answer.status_code in (200, 201), answer.text
    return answer.json()


def test_the_four_stand_in_no_list_of_roads_that_ask() -> None:
    assert not set(FOUR) & set(catalogue.ROADS)
    assert not any(role_asks.must_ask(*road) for road in FOUR)


def test_a_finished_deploy_moves_its_tickets_to_review(world: World, roles: Roles) -> None:  # noqa: F811
    key = parity.deploy_world(world)
    base = f"/api/projects/{parity.DEPLOY_SLUG}/deploys"
    deploy = ok(world.admin("POST", base, json=parity.deploy_seen(world)))["deploy"]
    url, operator = f"/api/deploys/{deploy['id']}", WHO["operator"]
    assert operator.id == OPERATOR
    taken = ok(world.send(operator, "POST", f"{url}/claim", json={"revision": deploy["revision"]}))
    done = {"state": "done", "outcome": "check_ok", "deployedSha": deploy["sha"]}
    roles.on()
    said = {"revision": taken["deploy"]["revision"], **done}
    ended = ok(world.send(operator, "POST", f"{url}/report", json=said))["deploy"]
    assert (ended["state"], roles.asked) == ("done", [])
    assert ok(world.admin("GET", f"/api/tickets/{key}"))["ticket"]["status"] == "review"


def test_the_sample_project_is_put_away_with_what_somebody_added(
    world: World,  # noqa: F811
    roles: Roles,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample = tutorial.SampleTicket(title="Example", seedId="demo")
    monkeypatch.setattr(tutorial, "load_sample", lambda _: [sample])
    monkeypatch.setattr(tutorial, "_lead_id", lambda _: PROJECT_LEAD)
    db = world.client.app.state.chl.db  # type: ignore[attr-defined]
    tutorial.start(db, None, actor_id=WHO["admin"].id, config_dir=parity.Path("unused"))
    added = {"project": "tutorial", "title": "Mine"}
    mine = ok(world.send(MEMBER, "POST", "/api/tickets", json=added))["ticket"]["id"]
    roles.on()
    ok(world.admin("DELETE", "/api/tutorial"))
    assert roles.asked == []
    left = "SELECT 1 FROM projects WHERE slug = 'tutorial' AND archived_at IS NULL"
    assert db.query(left) == []
    gone = db.query_one("SELECT archived_at FROM tickets WHERE id = ?", (mine,))
    assert gone["archived_at"] is not None


def test_removing_an_agent_switches_off_what_it_did_in_a_project(
    world: World, roles: Roles
) -> None:  # noqa: F811
    agent = {"name": "temp", "displayName": "T", "role": "lead", "herdrSession": "acme"}
    ok(world.admin("POST", "/api/agents", json=agent))
    base = "/api/projects/round"
    led = {"slug": "round", "key": "RND", "name": "Round", "leadId": "temp"}
    ok(world.admin("POST", "/api/projects", json=led))
    task = {"name": "Round", "agent": "temp", "instruction": "Look.", "state": "on"}
    task["schedule"] = {"kind": "every_hours", "n": 6}  # type: ignore[assignment]
    ok(world.admin("POST", f"{base}/scheduled-tasks", json=task))
    revision = ok(world.admin("GET", base))["project"]["revision"]
    ok(world.admin("PATCH", base, json={"revision": revision, "leadId": PROJECT_LEAD}))
    roles.on()
    ok(world.admin("DELETE", "/api/agents/temp"))
    assert roles.asked == []
    db = world.client.app.state.chl.db  # type: ignore[attr-defined]
    (left,) = db.query("SELECT state FROM scheduled_tasks WHERE agent = 'temp'")
    assert left["state"] == "off"


def test_a_link_is_refreshed_and_a_burn_up_is_read(world: World, roles: Roles) -> None:  # noqa: F811
    key, other = world.ticket(), world.ticket(title="The other")
    body = {"type": "ticket", "ref": other}
    link = ok(world.admin("POST", f"/api/tickets/{key}/links", json=body))["link"]["id"]
    milestone = parity.milestone(world)["key"]
    parity.held_ticket(world, {"key": milestone})
    db = world.client.app.state.chl.db  # type: ignore[attr-defined]
    with db.write() as conn:
        conn.execute("UPDATE links SET title = 'Old' WHERE id = ?", (link,))
    get_service(world.client.app.state.chl)._last_refresh.clear()  # type: ignore[attr-defined]
    roles.on()
    fresh = ok(world.send(MEMBER, "POST", f"/api/links/{link}/refresh"))["link"]
    assert (fresh["title"], fresh["fetchError"]) == ("The other", None)
    read = ok(world.send(MEMBER, "GET", f"/api/milestones/{milestone}/burnup"))
    assert read["days"][-1]["scope"] == 1
    assert roles.asked == []
