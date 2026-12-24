"""CL-853: with the write boundary on, the comparison measures an agent from outside a project by what
the boundary leaves it (`domain/let_in.py`). In every other mode everything counts, as before."""

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

import test_permission_parity as parity
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth import role_counts, write_boundary
from crewhub_loops.auth.deps import Principal
from crewhub_loops.contracts.permission_preview import (
    PermissionPreviewRequest,
    PermissionPreviewResponse,
)
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import ties
from crewhub_loops.domain.permission_preview import preview_page
from crewhub_loops.domain.project_access_preview import (
    PrincipalPreview,
    Project,
    Standing,
    preview,
)
from crewhub_loops.settings import Settings
from first_filling import seed
from test_permission_parity import PROJECT, World
from test_permission_parity import world as world
from test_ties import AGENT, Write, as_outsider, assigned, at_the_boundary, ok, refused, state
from test_ties import roles as roles

OUT = Standing(Principal("out", "agent", "", "key", agent_role="lead"), True, False, False)
FROM_OUTSIDE = {
    "plain": OUT,
    "off": replace(OUT, enabled=False),
    "external": replace(OUT, external=True),
    "may administer": replace(OUT, admin_right=True),
    "leads crewhub": replace(OUT, installation_lead=True),
}
OTHERS = {
    "a member": replace(OUT, member=True),
    "a router": replace(OUT, principal=replace(OUT.principal, agent_role="router")),
    "an operator": replace(OUT, principal=replace(OUT.principal, operator=True)),
    "a reader": replace(OUT, principal=replace(OUT.principal, reader=True)),
    "a person": Standing(Principal("out", "user", "", "session", role="member"), True, False, False),
}  # fmt: skip


def _seen(actor: Standing, *, on: bool, lead: bool = False, **more: Any) -> PrincipalPreview:
    project = Project("p", False, "out" if lead else None, (actor,), None, **more)
    return preview("unseeded", (project,), owner_id=None, boundary_on=on)[0].principals[0]


def _changed(seen: PrincipalPreview) -> dict[str, str]:
    rows = (*seen.actions, *seen.transitions)
    return {r.id: r.delta for r in rows if r.delta != "same" and not r.planned and not r.new}


@pytest.mark.parametrize("who", FROM_OUTSIDE)
def test_with_the_boundary_on_an_agent_from_outside_loses_nothing(who: str) -> None:
    actor = FROM_OUTSIDE[who]
    lost = _changed(_seen(actor, on=False))
    assert set(lost.values()) == {"loss"} and {"ticket.create", "comment.create"} <= set(lost)
    seen = _seen(actor, on=True)
    assert _changed(seen) == {}
    now = {r.id: (r.current, r.proposed) for r in seen.actions}
    for refused_already in ("ticket.create", "project.reports", "ticket.reopen", "ticket.park"):
        assert now[refused_already] == ("deny", "deny")
    for depends in ("comment.create", "ticket.move_work", "release.edit", "attachment.delete"):
        assert now[depends] == ("conditional", "conditional")


@pytest.mark.parametrize("who", [*OTHERS, "the lead"])
def test_nobody_else_is_measured_by_the_boundary(who: str) -> None:
    actor, lead = OTHERS.get(who, OUT), who == "the lead"
    assert _seen(actor, on=True, lead=lead) == _seen(actor, on=False, lead=lead)


def test_the_milestone_of_a_ticket_stays_a_loss_for_who_owns_one() -> None:
    assert _changed(_seen(replace(OUT, owns_milestone=True), on=True)) == {
        "ticket.milestone": "loss"
    }


@pytest.mark.parametrize("name", ["assignee", "own_comment", "own_file", "assignee_by_automation"])
def test_a_tie_that_does_not_count_brings_its_losses_back(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """An assigned ticket has two ties for the same actions, so there both go."""
    gone = {name, "assignee"} if name.startswith("assignee") else {name}
    gone |= {"assignee_by_automation"} if name == "assignee" else set()
    mine = {a for t in ties.TIES if t.name in gone for a in t.actions}
    left = tuple(replace(t, active=False) if t.name in gone else t for t in ties.TIES)
    still = {a for t in left if t.active and t.kind == "ticket" for a in t.actions}
    monkeypatch.setattr(ties, "TIES", left)
    lost = {a for a in _changed(_seen(OUT, on=True)) if ":" not in a}
    assert lost == mine - (still if "assignee" in gone else set())


def test_a_road_that_the_boundary_does_not_judge_brings_its_losses_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    less = tuple(row for row in write_boundary.COVERED if row[1] != "release")
    monkeypatch.setattr(write_boundary, "COVERED", less)
    assert _changed(_seen(OUT, on=True)) == {"release.edit": "loss", "release.publish": "loss"}


# -- the setting, the owner's page and the filling ------------------------------------------------


@pytest.fixture
def app(project_db: Database) -> AppState:
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id,kind,display_name,created_at) VALUES ('out','agent','x','t')"
        )
        conn.execute(
            "INSERT INTO agents (principal_id,herdr_session,role) VALUES ('out','s','lead')"
        )
    return AppState(Settings.model_construct(owner_user_id="ada"), project_db, Bus())


ADA = Principal("ada", "user", "", "session", role="admin")


def _set(app: AppState, mode: str) -> None:
    with app.db.write() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO global_features(key,value,revision,updated_at,updated_by)"
            " VALUES ('agent_write_boundary',?,"
            " 1 + coalesce((SELECT revision FROM global_features WHERE key='agent_write_boundary'),0),"
            " 't','ada')",
            (json.dumps(mode),),
        )


def _look(app: AppState) -> PermissionPreviewResponse:
    return preview_page(app, ADA, PermissionPreviewRequest())


@pytest.mark.parametrize("mode", ["off", "log"])
def test_only_on_lets_the_filling_through(app: AppState, mode: str) -> None:
    _set(app, mode)
    shown = _look(app)
    assert shown.agent_write_boundary == mode
    assert [(o.kind, o.changed) for o in shown.filling_obstacles] == [("rights", 1)]
    with pytest.raises(ApiError, match="would change existing project access"):
        seed(app, ADA, expected_version=shown.version)

    _set(app, "on")
    shown = _look(app)
    assert shown.agent_write_boundary == "on" and shown.filling_obstacles == []
    _set(app, mode)  # between the page and the click
    with pytest.raises(ApiError) as stale:
        seed(app, ADA, expected_version=shown.version)
    assert stale.value.code == "stale"
    assert not app.db.query("SELECT 1 FROM project_access_seed")

    _set(app, "on")
    assert seed(app, ADA, expected_version=_look(app).version)


def test_who_owns_a_milestone_is_read_per_project_and_stops_the_filling(app: AppState) -> None:
    _set(app, "on")
    with app.db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
            " VALUES ('pr_2','beta','BE','Beta','leader','t','t')"
        )
        conn.execute(
            "INSERT INTO milestones (id,project_id,number,title,owner_id,created_by,created_at,updated_at)"
            " VALUES ('ms','pr_1',1,'M','out','ada','t','t')"
        )
    shown = _look(app)
    assert [(o.kind, o.projects) for o in shown.filling_obstacles] == [("rights", ["alpha"])]
    with pytest.raises(ApiError, match="would change existing project access"):
        seed(app, ADA, expected_version=shown.version)


# -- the same at the real door --------------------------------------------------------------------


def _new_ticket(w: World) -> Write:
    return "POST", "/api/tickets", {"project": PROJECT, "title": "T"}


def _report(w: World) -> Write:
    return "POST", f"/api/projects/{PROJECT}/reports", {"title": "R", "bodyMarkdown": "hi"}


def _reopen(w: World) -> Write:
    key = w.done()
    parity.give(w, key, AGENT)
    return "POST", f"/api/tickets/{key}/move", {"version": w.version(key), "status": "planned"}


def _park(w: World, has_it: bool = True) -> Write:
    key = w.planned()
    if has_it:
        parity.give(w, key, AGENT)
    body = {"version": w.version(key), "until": parity.soon(), "reason": "later"}
    return "PUT", f"/api/tickets/{key}/park", body


@pytest.mark.parametrize(
    ("write", "code"),
    [
        (_new_ticket, 404),
        (_report, 404),
        (_reopen, 404),
        (_park, 403),
        (lambda w: _park(w, has_it=False), 404),
    ],
    ids=["new ticket", "report", "reopen", "park its own", "park another"],
)
def test_the_boundary_refuses_already_what_is_no_loss(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    write: Any,
    code: int,
) -> None:
    assert at_the_boundary(world, monkeypatch, write(world)) == code


def test_the_milestone_of_a_ticket_is_a_real_loss(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    roles: dict[str, Any],  # noqa: F811
) -> None:
    mine = parity.milestone(world, AGENT.id)

    def write() -> Write:
        key = assigned(world)
        body = {"version": world.version(key), "milestoneId": mine["id"]}
        return "PATCH", f"/api/tickets/{key}", body

    assert at_the_boundary(world, monkeypatch, write()) == 200
    assert refused(as_outsider(world, roles, write()))


def test_log_counts_the_milestone_of_a_ticket_also_when_it_was_given_after_the_filling(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    roles: dict[str, Any],  # noqa: F811
) -> None:
    """Nothing compares again before On, so the days on Log must show it when it is used."""
    db, kept = state(world).db, []
    counter = SimpleNamespace(put=kept.extend, gap=lambda why: kept.append(why))
    monkeypatch.setitem(role_counts._of, db, counter)
    mine = parity.milestone(world)  # nobody's, on the day of the filling
    url = f"/api/milestones/{mine['key']}"
    ok(world.admin("PATCH", url, json={"revision": mine["revision"], "ownerId": AGENT.id}))
    monkeypatch.setattr(write_boundary, "_mode", lambda _: "on")
    key = assigned(world)
    for milestone in (mine["id"], None):  # put in it, and taken out again
        body = {"version": world.version(key), "milestoneId": milestone}
        write = "PATCH", f"/api/tickets/{key}", body
        kept.clear()
        ok(as_outsider(world, roles, write, at="log"))
        world.changed(key)
        (row,) = kept
        said = dict(
            zip(
                "project action kind roles answer why apart tie almost account".split(),
                row,
                strict=True,
            )
        )
        assert (said["action"], said["answer"], said["why"]) == (
            "ticket.milestone",
            "no",
            "no role",
        )
        assert (said["account"], said["tie"], said["apart"]) == (AGENT.id, "", "")
