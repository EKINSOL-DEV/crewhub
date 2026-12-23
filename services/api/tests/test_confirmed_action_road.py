"""CL-917 B: a confirmed action keeps its own road when roles decide: that one action, once, with
the content that was asked, while the owner and the agent may still do it. It gives the agent that
carries it no role.

Here: the installation lead's admin key. `test_cli_logins.py` holds the requests of
`owner_requests.py`."""

import json
from contextlib import closing
from typing import Any

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth.permission_check import caller_kinds, decide, decide_by_roles
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import delegations, projects, write_journal
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import UPDATE, authorize, one_row

ROLES_ON = (
    "INSERT INTO global_features (key,value,updated_at,updated_by)"
    f" VALUES ('roles_enforced','true','t','{asked.OWNER}')"
)


def _call(db: Database, name: str) -> Any:
    write = asked.LISTED["projects.patch"]
    revision = db.query_one("SELECT revision FROM projects WHERE slug='alpha'")
    assert revision is not None
    return asked.delegations_wrapped(write)(
        **asked.standard(
            projects.update_project,
            db,
            asked.ASK,
            asked.ASK.id,
            slug="alpha",
            revision=revision["revision"],
            name=name,
        )
    )


def _confirmed(db: Database) -> str:
    """The agent asks to rename the project, and the owner clicks."""
    asked.project(db)
    with pytest.raises(ApiError) as waiting:
        _call(db, "Asked")
    assert waiting.value.code == "confirmation_required"
    ident = str(waiting.value.detail["delegationId"])  # type: ignore[index]
    with write_tx(db) as tx:
        delegations.confirm(tx, ident, asked.OWNER_P, asked.OWNER)
    return ident


def _name(db: Database) -> str:
    row = db.query_one("SELECT name FROM projects WHERE slug='alpha'")
    assert row is not None
    return str(row["name"])


def test_roles_change_nothing_for_a_confirmed_action() -> None:
    kinds = caller_kinds(asked.ASK)
    for action in catalogue.ACTIONS:
        if action.status != "planned":
            assert decide_by_roles(action.id, kinds, lambda _: ()) == decide(action.id, kinds)


def test_with_the_rules_on_it_goes_through_once_with_its_stamp_and_gives_no_role() -> None:
    """Nothing in this road reads the switch yet, so today the test above is the proof. This one
    starts to count for the switch when the roles are really asked."""
    with closing(asked.world()) as db:
        ident = _confirmed(db)
        with db.write() as conn:
            conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','x','t')")
            conn.execute(
                "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,"
                "saved_by,saved_at) SELECT id,1,'seed1','seed','x','t' FROM projects"
            )
            conn.execute(ROLES_ON)
        _call(db, "Asked")
        assert _name(db) == "Asked"
        rows = db.query("SELECT * FROM audit_entries WHERE delegation_id=?", (ident,))
        assert [r["action"] for r in rows] == ["delegation.consume", "projects.patch"]
        assert {(r["actor_id"], r["on_behalf_of"]) for r in rows} == {(asked.ASK.id, asked.OWNER)}
        (event,) = db.query("SELECT payload FROM events WHERE type='project.updated'")
        assert json.loads(event["payload"])["delegationId"] == ident
        assert not db.query("SELECT 1 FROM project_roles")
        with pytest.raises(ApiError) as again:
            _call(db, "Asked")
        assert again.value.code == "delegation_used"


def test_roles_do_not_decide_about_an_owner_request() -> None:
    roads = [r for r in catalogue.EXEMPT if r[1].startswith("/api/owner-requests")]
    assert ("POST", "/api/owner-requests/{request_id}/execute") in roads
    assert not [r for r in catalogue.ROADS if r[1].startswith("/api/owner-requests")]


GONE = pytest.mark.parametrize(
    "sql",
    [
        f"UPDATE users SET disabled=1 WHERE principal_id='{asked.OWNER}'",
        f"UPDATE users SET role='member' WHERE principal_id='{asked.OWNER}'",
        "UPDATE agents SET disabled=1 WHERE principal_id='ops-lead'",
        "UPDATE agents SET is_crewhub_lead=0 WHERE principal_id='ops-lead'",
    ],
    ids=["owner off", "owner no admin", "agent off", "agent no lead"],
)


@GONE
def test_a_right_that_went_away_after_the_click_stops_it(sql: str) -> None:
    with closing(asked.world()) as db:
        ident = _confirmed(db)
        with db.write() as conn:
            conn.execute(sql)
        _stopped(db, ident)


@GONE
def test_a_right_that_goes_away_while_the_command_runs_stops_it(
    monkeypatch: pytest.MonkeyPatch, strict_on: None, sql: str
) -> None:
    """After the first look, before the write: the write looks again itself."""
    looks = []
    real = delegations.verify

    def verify(tx: Tx, *args: Any, **kwargs: Any) -> Any:
        found = real(tx, *args, **kwargs)
        looks.append(1)
        if len(looks) == 1:
            with authorize(tx, IDENTITY, one_row("users", UPDATE, asked.OWNER, "disabled", "role")):
                tx.execute(sql)
        return found

    with closing(asked.world()) as db:
        ident = _confirmed(db)
        # the change of the right is this test's own, inside a transaction of the product
        write_journal.sandbox(db)
        monkeypatch.setattr(delegations, "verify", verify)
        _stopped(db, ident)
        assert looks == [1]  # the first look had said yes


def _stopped(db: Database, ident: str) -> None:
    with pytest.raises(ApiError):
        _call(db, "Asked")
    assert _name(db) == "Alpha"
    assert db.query("SELECT 1 FROM delegations WHERE id=? AND consumed_at IS NULL", (ident,))


def test_other_content_than_was_asked_is_refused() -> None:
    with closing(asked.world()) as db:
        _confirmed(db)
        with pytest.raises(ApiError) as other:
            _call(db, "Not asked")
        assert other.value.code == "delegation_invalid" and _name(db) == "Alpha"
