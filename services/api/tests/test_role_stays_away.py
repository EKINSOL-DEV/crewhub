"""CL-853 F3: a role that somebody took away from a person stays away when that person was an admin
for a while. Only somebody gives it back."""

import pytest

from crewhub_loops.api.bus import Bus
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import project_access as access
from crewhub_loops.domain import restriction
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.domain.write_journal import approval
from test_restriction_conversion import _seed
from test_restriction_conversion import member as member
from test_restriction_conversion import requester as requester

ORDINARY = {"contributor", "planner", "reviewer"}
ADMINS = approval("settings.users_admin")


def _roles(db: Database, project: str) -> set[tuple[str, str]]:
    return {(r.role, r.source) for r in access.live_roles(db, project) if r.principal_id == "pat"}


def _convert(db: Database, *roles: str) -> None:
    grants = [restriction.Grant("beta", role) for role in roles]
    shown = restriction.preview_conversion(db, "pat", "ada", "ada", grants)
    restriction.convert(
        db,
        Bus(),
        "pat",
        actor_id="ada",
        owner_user_id="ada",
        grants=grants,
        expected_hash=shown["hash"],
    )


def _admin_and_back(db: Database) -> None:
    for role, follow in (
        ("admin", restriction.standing_given),
        ("member", restriction.standing_taken),
    ):
        with write_tx(db, Bus()) as tx:
            tx.execute("UPDATE users SET role = ? WHERE principal_id = 'pat'", (role,))
            follow(tx, "pat", actor_id="ada", action=ADMINS)


@pytest.mark.parametrize("roles", [("viewer",), ("contributor",), ()])
def test_what_a_person_was_not_given_does_not_come_back(
    requester: Database,  # noqa: F811
    roles: tuple[str, ...],
) -> None:
    _seed(requester)
    _convert(requester, *roles)
    before = _roles(requester, "pr_1"), _roles(requester, "pr_2")
    assert before == (set(), {(role, "conversion") for role in roles})
    _admin_and_back(requester)
    assert (_roles(requester, "pr_1"), _roles(requester, "pr_2")) == before


def test_a_role_that_an_admin_took_by_hand_does_not_come_back(requester: Database) -> None:  # noqa: F811
    _seed(requester)
    _convert(requester, "contributor", "planner")
    with write_tx(requester, Bus()) as tx:  # what the page does (`role_changes.apply`)
        restriction._revise(
            tx,
            "pr_2",
            "pat",
            "op_hand",
            "save",
            "ada",
            [("planner", "conversion")],
            (),
            action=approval("project.manage_access"),
        )
    _admin_and_back(requester)
    assert _roles(requester, "pr_2") == {("contributor", "conversion")}


def test_who_nobody_decided_about_gets_the_ordinary_roles_back(member: Database) -> None:  # noqa: F811
    with member.write() as conn:
        conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','ada','t')")
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,"
            "saved_by,saved_at) VALUES ('pr_1',1,'seed1','seed','ada','t')"
        )
        for role in ORDINARY:
            conn.execute(
                "INSERT INTO project_roles VALUES ('pr_1','pat',?,'standard',1,NULL)", (role,)
            )
    _admin_and_back(member)
    assert _roles(member, "pr_1") == {(role, "standard") for role in ORDINARY}
