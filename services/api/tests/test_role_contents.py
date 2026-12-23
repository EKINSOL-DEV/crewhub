"""What a role contains in a project: without rows nothing differs from the standard, and what is
stored but unknown, locked or unreadable never gives anybody more. In memory."""

import sqlite3
from dataclasses import replace

import pytest

from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.permission_check import decide_by_roles
from crewhub_loops.auth.permission_roles import CONTRIBUTOR, PLANNER, REVIEWER, ROLES, Role
from crewhub_loops.auth.permission_transitions import generate
from crewhub_loops.domain import project_access_preview as model
from crewhub_loops.domain import role_contents as contents
from crewhub_loops.domain.project_access import RoleRow
from test_project_access_s2 import REV, SEED

STANDARD = {role.id: role for role in ROLES}
CLOSE, PLAN = "move:review>done:plain", "move:backlog>planned:open"


def store(db, *, roles=(), actions=(), rules=()) -> None:  # noqa: ANN001
    with db.write() as conn:
        conn.execute(SEED.format(""))
        conn.execute(REV.format(""), (1, "seed1", "seed"))
        for table, columns, rows in (
            ("project_own_roles", "role", [(r,) for r in roles]),
            ("project_own_role_actions", "role, action", actions),
            ("project_status_rules", "change, action", rules),
        ):
            for row in rows:
                marks = ", ".join("?" * len(row))
                conn.execute(
                    f"INSERT INTO {table} (project_id, {columns}, from_rev)"  # noqa: S608
                    f" VALUES ('pr_1', {marks}, 1)",
                    row,
                )


def test_a_project_without_rows_has_the_standard(project_db) -> None:  # noqa: ANN001
    assert contents.in_project(project_db, "pr_1") == STANDARD
    assert contents.status_rules(project_db, "pr_1") == {}
    everything = Role("all", "", frozenset(a.id for a in catalogue.ACTIONS))
    for change, action in contents.CHANGES.items():
        for kind in catalogue.KINDS:
            for held in ((), (CONTRIBUTOR,), (PLANNER, REVIEWER), (everything,)):
                decision = contents.decide_change(change, {}, (kind,), lambda _, h=held: h)
                assert decision == decide_by_roles(action, (kind,), lambda _, h=held: h)


def test_what_is_stored_but_unknown_or_locked_gives_nobody_more(project_db) -> None:  # noqa: ANN001
    store(
        project_db,
        roles=["reviewer", "project_admin", "viewer", "a_later_role"],
        actions=[
            ("reviewer", "ticket.close"),
            ("reviewer", "a.later_action"),
            ("reviewer", "intake.admit"),
            ("reviewer", "project.manage_access"),
            ("viewer", "ticket.close"),
            ("a_later_role", "ticket.close"),
        ],
        rules=[
            ("a:later>change", "ticket.move_work"),
            ("move:review>done:rejected", "ticket.move_work"),
            (PLAN, "a.later_action"),
        ],
    )
    reviewer = replace(REVIEWER, actions=frozenset({"ticket.close", "ticket.mark_ready"}))
    admin = replace(
        STANDARD["project_admin"], actions=frozenset({"intake.requester_view", "intake.erase"})
    )
    found = contents.in_project(project_db, "pr_1")
    assert found == {**STANDARD, "reviewer": reviewer, "project_admin": admin}
    rules = contents.status_rules(project_db, "pr_1")
    assert rules == {PLAN: contents.NOBODY}
    names = contents.unknown(contents.stored(project_db, "pr_1"))
    assert [(u.what, u.name, u.within) for u in names] == [
        ("change", "a:later>change", None),
        ("change", "move:review>done:rejected", None),
        ("change_action", "a.later_action", PLAN),
        ("role", "a_later_role", None),
        ("role", "viewer", None),
        ("role_action", "a.later_action", "reviewer"),
        ("role_action", "intake.admit", "reviewer"),
        ("role_action", "project.manage_access", "reviewer"),
    ]
    assert contents.decide_change(PLAN, rules, ("member",), lambda _: (PLANNER,)).outcome == "deny"


def test_what_an_earlier_own_content_left_behind_never_counts_again(
    project_db,  # noqa: ANN001
) -> None:
    left = [("reviewer", "ticket.close"), ("reviewer", "ticket.reopen")]
    store(project_db, roles=["reviewer"], actions=left)
    add = "INSERT INTO project_own_role_actions VALUES ('pr_1', 'reviewer', ?, ?, NULL)"
    with project_db.write() as conn:
        conn.execute(REV.format(""), (2, "op2", "definition"))
        conn.execute("UPDATE project_own_roles SET to_rev = 2")  # back to the standard
        with pytest.raises(sqlite3.IntegrityError, match="own_role_not_own"):
            conn.execute(add, ("ticket.archive", 2))
        conn.execute(REV.format(""), (3, "op3", "definition"))
        conn.execute("INSERT INTO project_own_roles VALUES ('pr_1', 'reviewer', 3, NULL)")
        conn.execute(add, ("ticket.archive", 3))
    found = contents.in_project(project_db, "pr_1")["reviewer"]
    assert found.actions == {"ticket.archive", "ticket.mark_ready"}


def test_a_rule_never_passes_the_ceiling_of_the_change_itself() -> None:
    rules = {CLOSE: "ticket.move_work"}

    def outcome(*kinds: str) -> str:
        return contents.decide_change(CLOSE, rules, kinds, lambda _: (CONTRIBUTOR,)).outcome

    assert outcome("member") == "allow"
    for kinds in (("agent",), ("router",), ("designated_lead", "operator"), ("intake_person",)):
        assert outcome(*kinds) == "deny"


def test_the_comparison_shows_who_gains_and_who_loses_by_own_contents() -> None:
    def standing(name: str, kind: str, **facts: str) -> model.Standing:
        who = Principal(name, kind, "", "session" if kind == "user" else "key", **facts)
        return model.Standing(who, enabled=True, member=True, admin_right=False)

    narrow = replace(REVIEWER, actions=REVIEWER.actions - {"ticket.reopen"})
    own = contents.Contents(
        tuple(narrow if role is REVIEWER else role for role in ROLES),
        ((PLAN, contents.NOBODY), (CLOSE, "ticket.move_work")),
    )
    lead = standing("lead", "agent", agent_role="lead")
    people = (lead, standing("ann", "user", role="member"), standing("rev", "user", role="member"))
    held = (("ann", "contributor"), ("rev", "reviewer"), ("lead", "planner"))
    rows = tuple(RoleRow(who, role, "admin", 1) for who, role in held)
    project = model.Project("p", False, "lead", people, rows, proposed_contents=own)
    seen = {
        p.principal_id: p for p in model.preview("active", (project,), owner_id=None)[0].principals
    }

    def changed(who: str) -> set[tuple[str | None, str]]:
        found = (*seen[who].actions, *seen[who].transitions)
        return {(c.rule_key or c.id, c.delta) for c in found if c.delta != "same"}

    assert changed("ann") == {(CLOSE, "gain")}
    assert changed("lead") == {(PLAN, "loss")}  # and never a gain at closing
    reopened = {
        (f"move:done>{s}:open", "loss") for s in ("backlog", "planned", "in_progress", "review")
    }
    assert changed("rev") == {("ticket.reopen", "loss"), (CLOSE, "loss")} | reopened


def test_a_rule_counts_only_when_the_roles_do_and_never_for_an_account_that_is_off() -> None:
    who = Principal("ann", "user", "", "session", role="member")
    ann = model.Standing(who, enabled=True, member=True, admin_right=False)
    agent = Principal("lead", "agent", "", "key", agent_role="lead")
    lead = model.Standing(agent, enabled=True, member=True, admin_right=False)
    rows = (RoleRow("ann", "contributor", "admin", 1),)
    opened = contents.Contents(ROLES, ((CLOSE, "ticket.move_work"), (PLAN, contents.NOBODY)))

    def sees(state: str, *, enabled: bool = True, archived: bool = False) -> tuple[str, str]:
        people = (replace(ann, enabled=enabled), lead)
        project = model.Project("p", archived, "lead", people, rows, contents=opened)
        seen = {
            p.principal_id: p for p in model.preview(state, (project,), owner_id=None)[0].principals
        }  # type: ignore[arg-type]
        found = model.status_changes(seen["ann"])
        return found[CLOSE][0], found[PLAN][0]

    assert sees("active") == ("allow", "deny")
    assert sees("seeded") == ("allow", "allow")  # the guards of today, not the rule
    assert sees("active", enabled=False) == sees("active", archived=True) == ("deny", "deny")


def test_contents_that_cannot_be_read_are_an_error_and_never_the_standard(
    project_db,  # noqa: ANN001
) -> None:
    store(project_db, roles=["reviewer"])
    with project_db.write() as conn:
        conn.execute("DROP TABLE project_own_role_actions")
    with pytest.raises(sqlite3.OperationalError):
        contents.in_project(project_db, "pr_1")


def test_every_name_of_today_can_be_stored(project_db) -> None:  # noqa: ANN001
    edges, problems = generate()
    assert problems == []
    changes = sorted({edge.rule_key for edge in edges})
    assert set(contents.CHANGES) < set(changes) and len(contents.CHANGES) == 25
    store(
        project_db,
        roles=[role.id for role in ROLES],
        actions=[("reviewer", action.id) for action in catalogue.ACTIONS],
        rules=[(change, "none") for change in changes],
    )


def test_no_role_or_status_change_that_a_project_can_store_disappears_or_is_renamed() -> None:
    """Red after a new name: add it here. Red after a rename or a removal: what projects stored
    under the old name would be ignored, and a change that nobody may make would be open again. So
    first a migration that ends the old row and begins one with the new name."""
    opened = ("backlog", "planned", "in_progress", "review")
    moves = {f"move:{a}>{b}:open" for a in (*opened, "done") for b in opened}
    done = {f"move:{a}>done:plain" for a in opened} | {"move:done>done:position"}
    assert moves | done == set(contents.CHANGES)
    assert contents.EDITABLE == {
        "contributor",
        "planner",
        "reviewer",
        "project_admin",
        "lead_agent",
        "kept_agent_work",
    }


def test_ready_for_deploy_stays_with_the_roles_that_have_it(project_db) -> None:  # noqa: ANN001
    """An admin can neither take it out of a role nor put it in one, a stored row included."""
    ready = "ticket.mark_ready"
    store(
        project_db,
        roles=["reviewer", "lead_agent", "contributor"],
        actions=[("contributor", ready), ("contributor", "comment.create")],
    )
    now = contents.in_project(project_db, "pr_1")
    assert {name for name, role in now.items() if ready in role.actions} == {
        name for name, role in STANDARD.items() if ready in role.actions
    }
    assert now["contributor"].actions == {"comment.create"}
    assert ready not in contents.ACTIONS
