"""CL-959: the lead of a project, or the owner of a milestone, whose account is switched off."""

from collections.abc import Iterator
from contextlib import closing

import crewhub as cli
import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.serializers import Lookup, project_out, projects_out
from crewhub_loops.api.serializers_milestones import milestone_out, milestone_summaries
from crewhub_loops.auth.store import AuthStore
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_admin, milestones, projects, request_cards
from crewhub_loops.domain.tx import write_tx
from test_requests_together import _account, _by_hand, _project, _request, _world


@pytest.fixture
def db() -> Iterator[Database]:
    with closing(_world()) as db:
        action, content = _request(db, "on alpha")  # the milestones of alpha
        _by_hand(db, action, **content)
        _account(db, on=True)  # makes the person `other-admin`
        yield db


def _agent(db: Database, name: str, *, on: bool) -> None:
    row = db.query_one("SELECT revision FROM agents WHERE principal_id = ?", (name,))
    assert row is not None
    asked.as_owner(
        db, agent_admin.patch_agent, name=name, revision=row["revision"], changes={"disabled": not on}
    )  # fmt: skip


def _person(db: Database, *, on: bool) -> None:
    assert AuthStore(db).update_user("other-admin", disabled=not on) is not None


def test_a_project_says_that_its_lead_is_off(db: Database) -> None:
    def said() -> list[bool]:
        rows = db.query("SELECT * FROM projects WHERE slug = 'alpha'")
        one = project_out(db, Lookup(db), rows[0])
        return [one.lead_off, *(p.lead_off for p in projects_out(db, rows))]

    assert said() == [False, False]
    _agent(db, "worker", on=False)  # switching a lead off stays allowed
    assert said() == [True, True]
    _agent(db, "worker", on=True)
    assert said() == [False, False]


def test_opening_a_project_says_that_nobody_leads_it(db: Database) -> None:
    def card() -> dict[str, str]:
        with write_tx(db) as tx:
            return {
                n: str(v) for n, v in request_cards.project_restore_lines(tx, {"slug": "alpha"})
            }

    row = _project(db, "alpha")
    asked.as_owner(db, projects.archive_project, slug="alpha", revision=row["revision"])
    assert "Its lead" not in card()
    _agent(db, "worker", on=False)
    assert "is switched off. Nobody leads this project then." in card()["Its lead"]
    row = _project(db, "alpha")
    back = asked.as_owner(db, projects.restore_project, slug="alpha", revision=row["revision"])
    assert project_out(db, Lookup(db), back).lead_off


@pytest.mark.parametrize("who", ["other-admin", "second"])
def test_an_account_that_is_off_is_not_chosen_as_owner(db: Database, who: str) -> None:
    made = asked.as_owner(db, milestones.create_milestone, slug="alpha", title="M")
    _person(db, on=False)
    _agent(db, "second", on=False)
    choose = {"ref": made["id"], "revision": made["revision"], "changes": {"owner_id": who}}
    for refused in (
        lambda: asked.as_owner(
            db, milestones.create_milestone, slug="alpha", title="N", owner_id=who
        ),
        lambda: asked.as_owner(db, milestones.patch_milestone, **choose),
    ):
        with pytest.raises(ApiError, match="This account is switched off") as error:
            refused()
        assert error.value.detail == {"field": "ownerId", "reason": "owner_off"}
    assert [r["owner_id"] for r in db.query("SELECT owner_id FROM milestones")] == [None]


@pytest.mark.parametrize("who", ["other-admin", "second"])
def test_an_owner_that_goes_off_later_stays_and_is_said_to_be_off(db: Database, who: str) -> None:
    made = asked.as_owner(db, milestones.create_milestone, slug="alpha", title="M", owner_id=who)
    assert not milestone_out(db, made).owner_off
    _person(db, on=False)
    _agent(db, "second", on=False)
    new = asked.as_owner(  # the page may send the owner of today along with another change
        db, milestones.patch_milestone, ref=made["id"], revision=made["revision"],
        changes={"title": "New", "owner_id": who},
    )  # fmt: skip
    (listed,) = milestone_summaries(db, [new])
    for shown in (milestone_out(db, new), listed):
        assert shown.title == "New" and shown.owner_off
        assert shown.owner is not None and shown.owner.id == who


def test_the_command_says_it_too() -> None:
    lead = {"slug": "alpha", "lead": {"id": "worker"}}
    owner = {"owner": {"id": "kim"}}
    assert "switched off: nobody leads this project" in cli.project_human(
        lead | {"leadOff": True}, []
    )
    assert "switched off" not in cli.project_human(lead, [])  # an older server does not say it
    assert "kim (switched off)" in cli.milestone_human(owner | {"ownerOff": True}, {})
    assert "switched off" not in cli.milestone_human(owner, {})
