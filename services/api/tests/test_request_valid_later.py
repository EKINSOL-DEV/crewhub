"""CL-949: a request that waits for the owner's click is about this moment. It does not become
valid later, by a name that is made afterwards or by a confirmation that nobody used."""

import contextlib
from contextlib import closing
from datetime import timedelta
from typing import Any

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_admin, agents, delegations, rights
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import to_iso, utcnow


def _call(db: Database, action: str, content: dict[str, Any]) -> None:
    write = asked.LISTED[action]
    asked.delegations_wrapped(write)(
        **asked.standard(write.function, db, asked.ASK, asked.ASK.id, **content)
    )


def _click_all(db: Database) -> int:
    cards = delegations.pending_for_owner(db, asked.OWNER)
    for card in cards:
        with write_tx(db) as tx:
            delegations.confirm(tx, card["id"], asked.OWNER_P, asked.OWNER)
    return len(cards)


def _has(db: Database, action: str) -> bool:
    """Whether what the request asks for is so now."""
    query = {
        "rights.grant": "SELECT 1 FROM agent_rights WHERE revoked_at IS NULL",
        "membership.set": "SELECT 1 FROM agent_projects",
        "labels.create": "SELECT 1 FROM labels WHERE name = 'later'",
        "agents.patch": "SELECT 1 FROM principals WHERE display_name = 'Later'",
    }[action]
    return db.query_one(query) is not None


def _give_and_take_by_hand(db: Database, action: str, content: dict[str, Any]) -> None:
    if action == "rights.grant":
        right = asked.as_owner(db, rights.grant_right, **content)
        asked.as_owner(db, rights.revoke_right, right_id=right["id"])
    else:
        for member in (True, False):
            asked.as_owner(db, agents.set_membership, **{**content, "member": member})


def _minutes_later(monkeypatch: pytest.MonkeyPatch, minutes: int) -> None:
    later = utcnow() + timedelta(minutes=minutes)
    monkeypatch.setattr(delegations, "utcnow", lambda: later)
    monkeypatch.setattr(delegations, "now_iso", lambda: to_iso(later))


@pytest.mark.parametrize("minutes", [10, 120])
@pytest.mark.parametrize("action", ["rights.grant", "membership.set"])
def test_a_confirmation_nobody_used_does_not_undo_what_the_owner_did_since(
    action: str, minutes: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(asked.world()) as db:
        content = asked.RECIPES[action](db)
        with pytest.raises(ApiError, match="must confirm"):
            _call(db, action, content)
        assert _click_all(db) == 1
        _give_and_take_by_hand(db, action, content)
        assert not _has(db, action)
        _minutes_later(monkeypatch, minutes)
        with contextlib.suppress(ApiError):
            _call(db, action, content)
        assert not _has(db, action), "it is so again after it was ended by hand"


def test_a_confirmation_that_was_refused_does_not_wait_for_the_reason_to_go_away(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with closing(asked.world()) as db:
        content = asked.RECIPES["rights.grant"](db)
        with pytest.raises(ApiError, match="must confirm"):
            _call(db, "rights.grant", content)
        assert _click_all(db) == 1
        for disabled in (True, False):
            row = db.query_one("SELECT revision FROM agents WHERE principal_id = 'worker'")
            assert row is not None
            asked.as_owner(
                db, agent_admin.patch_agent, name="worker", revision=row["revision"],
                changes={"disabled": disabled},
            )  # fmt: skip
            if disabled:
                with pytest.raises(ApiError, match="has ended"):
                    _call(db, "rights.grant", content)
        _minutes_later(monkeypatch, 120)
        with contextlib.suppress(ApiError):
            _call(db, "rights.grant", content)
        assert not _has(db, "rights.grant"), "it was done two hours after the click"


@pytest.mark.parametrize(
    ("action", "missing"),
    [
        ("rights.grant", "agent"),
        ("membership.set", "agent"),
        ("membership.set", "project"),
        ("labels.create", "project"),
        ("agents.patch", "agent"),
    ],
)
def test_a_request_about_what_does_not_exist_makes_no_card_and_gives_nothing_later(
    action: str, missing: str
) -> None:
    with closing(asked.world()) as db:
        alpha = asked.project(db)
        agent, slug = ("later", "alpha") if missing == "agent" else ("worker", "beta")
        content: dict[str, Any] = {
            "rights.grant": {"agent_id": agent, "project_id": alpha["id"]},
            "membership.set": {"name": agent, "slug": slug, "member": True},
            "labels.create": {"name": "later", "color": "coral", "project_slug": slug},
            "agents.patch": {"name": agent, "revision": 1, "changes": {"display_name": "Later"}},
        }[action]
        with pytest.raises(ApiError) as first:
            _call(db, action, content)
        cards = _click_all(db)
        if missing == "agent":
            asked.as_owner(
                db, agent_admin.create_agent, name=agent, display_name="New", herdr_session="s"
            )
        else:
            asked.project(db, slug)
        with contextlib.suppress(ApiError):
            _call(db, action, content)
        assert not _has(db, action), "it was confirmed before its name existed, and it was done"
        assert cards == 0 and first.value.code != "confirmation_required"


def _by_hand(db: Database, action: str, **content: Any) -> Any:
    return asked.as_owner(db, asked.LISTED[action].function, **content)


def _revision(db: Database, table: str) -> int:
    row = db.query_one(f"SELECT revision FROM {table} ORDER BY rowid DESC")  # noqa: S608
    assert row is not None
    return int(row["revision"])


def _change(db: Database, action: str, content: dict[str, Any]) -> None:
    """What a person changes by hand after the request was made: the same thing, or what the
    request would make. Where it can be, the end looks the same as the beginning."""
    kind, what = action.split(".")
    if action in ("rights.grant", "membership.set"):
        _give_and_take_by_hand(db, action, content)
    elif action == "rights.revoke":
        _by_hand(db, action, **content)
        project = db.query_one("SELECT id FROM projects")
        assert project is not None
        _by_hand(db, "rights.grant", agent_id="worker", project_id=project["id"])
    elif action == "features.set":
        for revision, value in enumerate((True, False)):
            _by_hand(db, action, **{**content, "value": value, "revision": revision})
    elif what == "create":
        _by_hand(db, action, **content)  # it is there already
        if action == "milestones.create":  # two may have one title: here the package goes off
            _by_hand(db, "features.set", slug="alpha", key="milestones", value=False, revision=1)
    elif what == "restore" or action == "repos.unretire":
        back = {"restore": "archive", "unretire": "retire"}[what]
        table = {"projects": "projects", "milestones": "milestones", "repos": "project_repos"}[kind]
        _by_hand(db, action, **content)
        _by_hand(db, f"{kind}.{back}", **{**content, "revision": _revision(db, table)})
    elif action == "milestones.archive":
        _by_hand(db, "milestones.patch", **content, changes={"state": "active"})
        again = {"ref": content["ref"], "revision": _revision(db, "milestones")}
        _by_hand(db, "milestones.patch", **again, changes={"state": "done"})
    elif action == "repos.target":  # the choice is a setting of the project
        revision = content["project_revision"]
        _by_hand(db, "projects.patch", slug="alpha", revision=revision, description="new")
    else:
        patch, edit = {
            "agents": ("agents.patch", {"changes": {"display_name": "By hand"}}),
            "labels": ("labels.patch", {"color": "ink"}),
            "milestones": ("milestones.patch", {"changes": {"title": "By hand"}}),
            "projects": ("projects.patch", {"description": "By hand"}),
            "repos": ("repos.patch", {"default_branch": "by-hand"}),
        }[kind]
        same = {k: content[k] for k in ("name", "label_id", "ref", "slug", "repo_id", "revision")
                if k in content and (k != "name" or kind == "agents")}  # fmt: skip
        _by_hand(db, patch, **same, **edit)


TABLES = ("agents", "principals", "agent_rights", "agent_projects", "labels", "milestones",
          "projects", "project_repos", "project_features")  # fmt: skip


def _all(db: Database) -> dict[str, list[tuple[Any, ...]]]:
    return {t: [tuple(row) for row in db.query(f"SELECT * FROM {t}")] for t in TABLES}  # noqa: S608


# Reading the list of rights changes nothing, so nothing it says can be overtaken
WRITES = sorted(set(asked.LISTED) - {"rights.list"})
# What makes something new has nothing of this moment to compare at the click
ABOUT_WHAT_IS = [action for action in WRITES if not action.endswith(".create")]


@pytest.mark.parametrize("action", WRITES)
def test_a_confirmed_request_is_not_carried_out_after_a_change_by_hand(action: str) -> None:
    with closing(asked.world()) as db:
        content = asked.RECIPES[action](db)
        with pytest.raises(ApiError, match="must confirm"):
            _call(db, action, content)
        assert _click_all(db) == 1
        _change(db, action, content)
        before = _all(db)
        with contextlib.suppress(ApiError):
            _call(db, action, content)
            pytest.fail("it was carried out, or answered as if it was")
        assert _all(db) == before


@pytest.mark.parametrize("action", ABOUT_WHAT_IS)
def test_a_card_cannot_be_confirmed_after_a_change_by_hand(action: str) -> None:
    with closing(asked.world()) as db:
        content = asked.RECIPES[action](db)
        with pytest.raises(ApiError, match="must confirm"):
            _call(db, action, content)
        asked_for = db.query_one("SELECT id FROM delegations")
        assert asked_for is not None
        _change(db, action, content)
        with pytest.raises(ApiError), write_tx(db) as tx:
            delegations.confirm(tx, asked_for["id"], asked.OWNER_P, asked.OWNER)
