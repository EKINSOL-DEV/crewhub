"""The rows of `test_permission_parity` once more, in a world as every new installation: the project roles are on from
the first start, and nobody touched a setting. The same requests, the same callers, one world for all rows.

The standard roles are made to give each caller what it could do before. So a row answers as the catalogue says,
unless it stands in `DIFFERENT`, by hand, with what each of its requests then gets. Two things change:

* the write boundary refuses while the roles are on: an agent that is not of the project hears `not_a_member`;
* the lead of a project is chosen with the owner's click, and an admin key is no click."""

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

import test_permission_parity as parity
from crewhub_loops.api.routers import projects
from crewhub_loops.domain import project_access, restriction
from crewhub_loops.domain.agents import MEMBERS_ADD
from crewhub_loops.domain.tx import write_tx
from owner_id import OWNER_ID
from permission_parity_world import MEMBER_AGENT, PROJECT, WHO, World
from test_permission_parity import world as world

ROUTER = WHO["router"].id
# Not asked here, and why. They are asked in `test_permission_parity`, on an older installation.
NOT_HERE = {
    "project.first_roles": "every project has its first roles already",
    "project.first_roles:all-at-once-road": "the installation has its roles already",
    "settings.global_feature:roles-on-road": "they are on",
    "project.manage_access:contents-road": "a change of what a role holds stays, and this world has more rows",
}
# A caller that cannot make the thing that the row is about: it is not of the project.
NOT_MADE = {
    ("comment.delete", "router"),
    ("project.report_comment_edit", "router"),
    ("project.reports_change", "router"),
}
Case = tuple[
    str, str, str, str
]  # the action or its variant, the road or the branch, the letter's action, the kind


def _cases() -> Iterator[Case]:
    for action, kind in parity.ROW_CELLS:
        if (action, kind) not in NOT_MADE:
            yield action, "", action, kind
    for name, road, kind in parity.LATER_CELLS:
        action = parity.FORM_CEILING.get(name, name.split(":")[0])
        yield name, " ".join(road), action, kind
    for name, branch, kind in parity.EXTRA_CELLS:
        action = parity.FORM_CEILING.get(name, name.split(":")[0])
        yield name, branch, action, kind


# A person gets or loses their roles in every project, and other rows leave many projects: people and global labels come first.
CASES = sorted(
    {case for case in _cases() if case[0] not in NOT_HERE},
    key=lambda case: (
        not case[0].startswith(("settings.", "project.manage_access", "project.labels")),
        case,
    ),
)
# What each request of a row gets: allowed (y), refused as the catalogue says (n), not a member (m), the owner's
# click is needed (c). The last one is the row's unfavourable request.
# By hand, a line per row: the caller, the answers, the row, and its road or branch. Each group has its reason.
WRITTEN: dict[str, str] = {
    "The router delivers messages and is of no project, so the boundary refuses what it does here.": """
router m card.answer
router m card.answer:send-road POST /api/tickets/{ref}/grill/send
router m comment.create
router m comment.erase_text:question-and-report-roads POST /api/projects/{slug}/reports/{number}/comments/{comment_id}/erase
router m project.reports_bulk
router m project.reports_bulk:undo-road POST /api/projects/{slug}/reports/archive/{batch}/undo
router m release.app_note
router m release.draft
router m release.draft:create-and-withdraw-roads DELETE /api/releases/{release_id}/publish-request
router m release.report
router m ticket.archive
router m ticket.assign
router m ticket.checklist
router m ticket.close
router m ticket.create
router m ticket.create:fields-assignee-wait-links POST /api/tickets
router m ticket.create_done
router m ticket.mark_ready
router m ticket.mark_ready:creation-label POST /api/tickets
router m ticket.mark_ready:generic-patch-label PATCH /api/tickets/{ref}
router m ticket.mark_ready:generic-patch-label remove-ready
router m ticket.move_plan
router m ticket.move_work
router m ticket.override_rules
router m ticket.reject
router m ticket.release_held
router m ticket.set_fields
router m ticket.set_fields:plugin-word-road POST /api/tickets/{ref}/move
router m ticket.unarchive
router m ticket.unpark
router mm automation.propose
router mm automation.propose:scheduled-task-road POST /api/projects/{slug}/scheduled-tasks/proposals
router mm release.delete
router mm release.delete:published DELETE /api/releases/{release_id}
router mm release.edit
router mm release.publish
router mm release.tag
router mm ticket.link
router mm ticket.link:links-and-blockers-roads DELETE /api/tickets/{ref}/blockers/{other}
router mm ticket.link:links-and-blockers-roads DELETE /api/tickets/{ref}/links/{link_id}
router mm ticket.link:links-and-blockers-roads POST /api/tickets/{ref}/links
router mm ticket.milestone:transfer-and-clear PATCH /api/tickets/{ref}
router mm ticket.milestone:transfer-and-clear clear-milestone
router mm ticket.milestone:transfer-and-clear patch-without-target
router mm ticket.progress
router mm ticket.reopen
router mm ticket.reorder
router mm ticket.set_wait:creation-person-wait POST /api/tickets
router mm ticket.subtask
router mm ticket.subtask:patch-assignee-road PATCH /api/tickets/{ref}
router mn ticket.park
router m comment.erase_text:question-and-report-roads POST /api/tickets/{ref}/grill/{position}/erase
router mm milestone.members:held-creation-detach POST /api/milestones/{ref}/detach
router mm milestone.members:held-creation-detach POST /api/milestones/{ref}/tickets/new
router mm milestone.members:held-creation-detach POST /api/tickets
router mm milestone.members
router mm milestone.members:transfer-source-check attach-without-target
router mm milestone.members:transfer-source-check POST /api/milestones/{ref}/attach
router m project.links:change-and-delete-roads DELETE /api/projects/{slug}/links/{link_id}
router m project.links:change-and-delete-roads PATCH /api/projects/{slug}/links/{link_id}
router m project.links
router m project.reports:comment-road POST /api/projects/{slug}/reports/{number}/comments
router m project.reports
""",
    "The router again. The first request has a place for it (it is a member there, or the thing is its own).": """
router ym card.ask
router ym project.reports_export
router ym ticket.edit_text
router ym ticket.set_wait
router ym ticket.set_wait:move-road POST /api/tickets/{ref}/move
router ym ticket.set_wait:replace-person-wait PATCH /api/tickets/{ref}
router ym ticket.set_wait:replace-person-wait clear-wait
router ym ticket.withdraw_wait
router ym comment.edit_own
""",
    "The last request comes from the same agent after it was taken out of the project.": """
agent ym automation.propose
agent ym automation.propose:scheduled-task-road POST /api/projects/{slug}/scheduled-tasks/proposals
agent ym card.ask
agent ym milestone.members
agent ym project.reports_export
""",
    "The last request links to a ticket of another project, where the agent is not.": """
agent ym ticket.link
agent ym ticket.link:links-and-blockers-roads DELETE /api/tickets/{ref}/blockers/{other}
designated_lead ym ticket.link
designated_lead ym ticket.link:links-and-blockers-roads DELETE /api/tickets/{ref}/blockers/{other}
""",
    "An admin key is not the click of the owner, and a lead is chosen with that click.": """
admin_key cn project.lead
""",
}
LINES = [line for group in WRITTEN.values() for line in group.strip().splitlines()]
DIFFERENT: dict[tuple[str, str, str], str] = {
    (name, where, kind): answers
    for kind, answers, name, where in ((*line.split(" ", 3), "")[:4] for line in LINES)
}


def _join(world: World, project: dict[str, Any], agent: str) -> None:  # noqa: F811
    with write_tx(world.client.app.state.chl.db) as tx:
        tx.execute(
            "INSERT INTO agent_projects (agent_id, project_id, added_by, added_at)"
            " VALUES (?, ?, ?, '2026-10-10T00:00:00Z')",
            (agent, project["id"], OWNER_ID),
        )
        restriction.roles_given(tx, agent, project["id"], actor_id=OWNER_ID, action=MEMBERS_ADD)


@pytest.fixture(scope="module")
def with_the_plugins() -> Iterator[None]:
    """Some rows are about a plugin of ours (`no_plugins`: an app has none unless its test says so).
    `as_every_row_starts` asks for it before the world, which reads the folder when it starts."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("CHL_PLUGINS_DIR", str(Path(__file__).resolve().parents[3] / "plugins"))
        yield


@pytest.fixture(scope="module")
def roles_on(world: World) -> Iterator[World]:  # noqa: F811
    """The member agent is a member of every project that a row makes, as it is of the one of the other rows. The rows
    about a report have projects of their own, and there the router is one too: else it has no report."""
    make = World.made

    def with_the_member(w: World, route: Any, *path: str, **more: Any) -> dict[str, Any]:
        made = make(w, route, *path, **more)
        if route is projects.create_project:
            _join(w, made["project"], MEMBER_AGENT)
        return made

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(World, "made", with_the_member)
        for road in parity.variant_roads(
            "project.reports_change:delete-archive-restore-comment-roads"
        ):
            project = parity.new_project(world)
            _join(world, project, ROUTER)
            world.report_projects[road] = project["slug"]
        # the project of the drafts is made by a request, by the first row that needs it
        made, _ = parity.make_draft(world, WHO["admin"])
        parity.discard_draft(world, made.json()["release"])
        drafts = {"id": parity.project_id(world, "drafts")}
        _join(world, drafts, MEMBER_AGENT)
        yield world


@pytest.fixture(autouse=True)
def as_every_row_starts(with_the_plugins: None, roles_on: World) -> Iterator[None]:
    """A row may take an agent out of the project or put one in, and one turns the roles off. The member agent is
    the only one that is a member at the start of a row, so no row leans on an earlier one."""
    db = roles_on.client.app.state.chl.db
    for agent in (MEMBER_AGENT, ROUTER, WHO["operator"].id, WHO["designated_lead"].id):
        if parity.member_of(roles_on, agent, PROJECT) != (agent == MEMBER_AGENT):
            parity.membership(roles_on, agent, agent == MEMBER_AGENT)
    assert project_access.position_or_none(db) == "on"
    yield
    if project_access.position_or_none(db) == "off":
        with db.write() as conn:
            conn.execute("UPDATE global_features SET value='true' WHERE key='roles_enforced'")


def _asked(world: World, name: str, where: str) -> Callable[[Any, str | None], Any]:  # noqa: F811
    if not where:
        return lambda who, state: parity.PROBES[name](world, who, state)
    if (name, where) in parity.EXTRA_PROBES:
        (road,) = parity.variant_roads(name)
        return lambda who, state: parity.EXTRA_PROBES[name, where](world, who, state, road)
    method, path = where.split()
    return lambda who, state: parity.VARIANT_PROBES[name](world, who, state, (method, path))


def _answer(world: World, got: Any, name: str, action: str, kind: str) -> str:  # noqa: F811
    variant = name if ":" in name else None
    said = parity.classify(
        got, action, kind, parity.sent_road(world.client.app, got), variant=variant
    )
    if said in ("allowed", "refused"):
        return "y" if said == "allowed" else "n"
    error = got.json()["error"]
    if (got.status_code, error["code"]) == (404, "not_a_member"):
        return "m"
    if (got.status_code, (error.get("detail") or {}).get("reason")) == (403, "owner_click"):
        return "c"
    return f"[{said}]"


def _as_before(letter: str, requests: int) -> str:
    """The answers that a letter of the catalogue stands for."""
    if letter in "CO":
        return "y" * (requests - 1) + "n"
    return ("y" if letter == "Y" else "n") * requests


def rows(*kinds: str) -> Any:
    """The rows of these callers. They stand in two files, because one file runs in one worker."""
    here = [c for c in CASES if c[3] in kinds]
    return pytest.mark.parametrize(
        "case", here, ids=lambda c: " ".join(filter(None, (c[0], c[1], c[3])))
    )


AGENTS = ("agent", "designated_lead", "operator", "router")
OTHERS = ("admin", "admin_key", "member", "service")


def answers_as_written(world: World, case: Case) -> None:  # noqa: F811
    name, where, action, kind = case
    ask = _asked(world, name, where)
    requests = parity.requests_of(name.split(":")[0], kind)
    got = "".join(_answer(world, ask(who, state), name, action, kind) for who, state in requests)
    before = _as_before(parity.letter(action, kind), len(requests))
    assert got == DIFFERENT.get((name, where, kind), before), (before, "->", got)


@rows(*AGENTS)
def test_a_row_answers_as_before_or_as_written(world: World, case: Case) -> None:  # noqa: F811
    answers_as_written(world, case)


def test_every_written_row_is_a_row_and_is_different(world: World) -> None:  # noqa: F811
    asked = {(name, where, kind): action for name, where, action, kind in CASES}
    assert set(DIFFERENT) <= set(asked) and len(DIFFERENT) == len(LINES)
    for (name, where, kind), answers in DIFFERENT.items():
        letter = parity.letter(asked[name, where, kind], kind)
        assert answers != _as_before(letter, len(answers)), (name, where, kind)


def test_no_row_is_left_out_without_a_reason() -> None:
    assert {kind for *_, kind in CASES} == {*AGENTS, *OTHERS}  # the two files hold them all
    every = {(name, where, kind) for name, where, _, kind in _cases()}
    asked = {(name, where, kind) for name, where, _, kind in CASES}
    assert {name for name, _, _ in every - asked} == set(NOT_HERE) - {parity.FIRST_FILLING}
    assert parity.FIRST_FILLING in NOT_HERE and parity.FIRST_FILLING not in {n for n, _, _ in every}
    assert {(a, k) for a, k in parity.ROW_CELLS if (a, "", k) not in every} == NOT_MADE


@pytest.mark.parametrize(("row", "who"), sorted({(row, who) for row, who, _ in parity.MODE_CASES}))
def test_the_boundary_holds_also_when_its_own_setting_is_off(
    world: World,  # noqa: F811
    row: str,
    who: str,
) -> None:
    """The rows above are asked while that setting is `log`, as in every new installation."""
    action, send, slugs = parity.MODE_ROWS[row]
    principal = parity.MODE_WHO[who]
    kinds = parity.permission_check.caller_kinds(
        principal, designated_lead=who == "designated_lead"
    )
    try:
        parity.set_mode(world, "off")
        got = send(world, principal)
    finally:
        parity.set_mode(world, "log")
    said = (got.status_code, got.json().get("error", {}).get("code"))
    if not all(parity.has_standing(world, principal, slug) for slug in slugs):
        assert said == (404, "not_a_member")
    elif parity.permission_check.decide(action, kinds).outcome == "deny":
        assert said == (403, "forbidden")
    else:
        assert said[0] < 300, got.text[:200]
