"""CL-949: which change ends which open request for the owner's click, and which one does not.

Two requests overlap when they are about the same agent and permission and one project of the two
is in the other, about the same membership, or about the same switch of the same project."""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from inspect import signature
from typing import Any

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.store import AuthStore
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_admin, agents, delegations, milestones
from crewhub_loops.domain.request_ends import ONLY_TAKES_AWAY
from crewhub_loops.domain.tx import write_tx
from test_request_valid_later import _all, _by_hand

Request = tuple[str, dict[str, Any]]


def _world() -> Database:
    """Two projects led by `worker`, and `second`: an agent that has nothing yet."""
    db = asked.world()
    for slug in ("alpha", "beta"):
        asked.project(db, slug)
    asked.as_owner(
        db, agent_admin.create_agent, name="second", display_name="Second", herdr_session="s"
    )
    return db


def _project(db: Database, slug: str) -> sqlite3.Row:
    row = db.query_one("SELECT * FROM projects WHERE slug = ?", (slug,))
    assert row is not None
    return row


def _request(db: Database, name: str) -> Request:
    """`right second alpha`, `right second *`, `no-right second alpha`, `member second alpha`,
    `no-member second alpha`, `on alpha`, `off alpha`, `lead second alpha`, `label alpha` ..."""
    what, *rest = name.split()
    slug = rest[-1]
    if what in ("right", "no-right"):
        project = None if slug == "*" else _project(db, slug)["id"]
        if what == "right":
            return "rights.grant", {"agent_id": rest[0], "project_id": project}
        row = db.query_one(
            "SELECT id FROM agent_rights WHERE agent_id = ? AND project_id IS ?"
            " AND revoked_at IS NULL",
            (rest[0], project),
        )
        assert row is not None
        return "rights.revoke", {"right_id": row["id"]}
    if what in ("member", "no-member"):
        return "membership.set", {"name": rest[0], "slug": slug, "member": what == "member"}
    if what in ("on", "off"):
        content = {"slug": slug, "key": "milestones", "value": what == "on", "revision": 0}
        return "features.set", content
    if what == "lead":
        revision = _project(db, slug)["revision"]
        return "projects.patch", {"slug": slug, "lead_id": rest[0], "revision": revision}
    if what == "project":
        named = {"slug": slug, "key": "GA", "name": "Gamma", "strict_lead": True}
        return "projects.create", {**named, "lead_id": rest[0]}
    made: dict[str, Request] = {
        "agent": ("agents.create", {"name": "made", "display_name": "M", "herdr_session": "s"}),
        "label": ("labels.create", {"name": "made", "color": "ink", "project_slug": slug}),
        "milestone": ("milestones.create", {"slug": slug, "title": "made", "owner_id": None}),
        "repo": ("repos.create", {"slug": slug, "owner": "acme", "name": "made"}),
    }
    return made[what]


class Asked:
    """A request with a message of its own, made and (unless `click` is off) confirmed."""

    def __init__(self, db: Database, request: Request, *, click: bool = True) -> None:
        self.db, (self.action, self.content) = db, request
        count = db.query_one("SELECT count(*) AS n FROM dm_messages")
        assert count is not None
        self.message = f"dm_asked_{count['n']}"
        with db.write() as conn:
            conn.execute(
                "INSERT INTO dm_messages (id, thread_id, author_id, body, body_text, client_id,"
                " created_at) SELECT ?, thread_id, author_id, body, body_text, ?, created_at"
                " FROM dm_messages WHERE id = 'dm_1'",
                (self.message, self.message),
            )
        with pytest.raises(ApiError, match="must confirm"):
            self.carry_out()
        if click:
            self.click()

    def carry_out(self) -> None:
        write = asked.LISTED[self.action]
        who = asked.dataclasses.replace(asked.ASK, request_message=self.message)
        asked.delegations_wrapped(write)(
            **asked.standard(write.function, self.db, who, who.id, **self.content)
        )

    def click(self) -> None:
        row = self.db.query_one("SELECT id FROM delegations WHERE message_id = ?", (self.message,))
        assert row is not None
        with write_tx(self.db) as tx:
            delegations.confirm(tx, row["id"], asked.OWNER_P, asked.OWNER)

    def has_ended(self, *, clicked: bool = True) -> None:
        before = _all(self.db)
        if not clicked:
            with pytest.raises(ApiError):
                self.click()
        with pytest.raises(ApiError):
            self.carry_out()
        assert _all(self.db) == before


def _switch(db: Database, name: str, *, on: bool) -> None:
    row = db.query_one("SELECT revision FROM agents WHERE principal_id = ?", (name,))
    assert row is not None
    changes = {"disabled": not on}
    _by_hand(db, "agents.patch", name=name, revision=row["revision"], changes=changes)


def _archive(db: Database, slug: str, *, back: bool = True) -> None:
    for action in ("projects.archive", "projects.restore")[: 1 + back]:
        _by_hand(db, action, slug=slug, revision=_project(db, slug)["revision"])


OVERLAP = [
    ("", "right second *", "right second alpha"),
    ("", "right second alpha", "right second *"),
    ("right second alpha", "no-right second alpha", "right second *"),
    ("", "member second alpha", "no-member second alpha"),
    ("", "on alpha", "off alpha"),
]


@pytest.mark.parametrize(("first", "carried_out", "ends"), OVERLAP)
def test_a_request_that_is_carried_out_ends_the_one_that_overlaps(
    first: str, carried_out: str, ends: str
) -> None:
    with closing(_world()) as db:
        if first:
            action, content = _request(db, first)
            _by_hand(db, action, **content)
        one, other = (Asked(db, _request(db, name)) for name in (carried_out, ends))
        one.carry_out()
        other.has_ended()


@pytest.mark.parametrize("scopes", [("*", "alpha"), ("alpha", "*")])
def test_a_right_given_and_taken_by_hand_ends_the_request_that_overlaps(
    scopes: tuple[str, str],
) -> None:
    by_hand, in_request = scopes
    with closing(_world()) as db:
        request = Asked(db, _request(db, f"right second {in_request}"))
        for name in (f"right second {by_hand}", f"no-right second {by_hand}"):
            action, content = _request(db, name)
            _by_hand(db, action, **content)
        request.has_ended()


TOGETHER = [
    ("right second alpha", "right second beta"),
    ("right second alpha", "right worker alpha"),
    ("right second *", "right worker *"),
    ("right second alpha", "member second alpha"),
    ("member second alpha", "member second beta"),
    ("member second alpha", "member worker alpha"),
    ("on alpha", "on beta"),
    ("label alpha", "label beta"),
]


@pytest.mark.parametrize("turned", [False, True])
@pytest.mark.parametrize("names", TOGETHER, ids=" and ".join)
def test_two_requests_that_do_not_overlap_are_both_carried_out(
    names: tuple[str, str], turned: bool
) -> None:
    with closing(_world()) as db:
        both = [Asked(db, _request(db, name)) for name in names]
        for request in reversed(both) if turned else both:
            request.carry_out()
        used = db.query_one("SELECT count(*) AS n FROM delegations WHERE consumed_at IS NOT NULL")
        assert used is not None and used["n"] == 2


@pytest.mark.parametrize(
    "between",
    [
        "right worker alpha", "right second beta", "member second beta", "member second alpha",
    ],
)  # fmt: skip
def test_a_change_by_hand_that_does_not_overlap_leaves_the_request(between: str) -> None:
    with closing(_world()) as db:
        request = Asked(db, _request(db, "right second alpha"))
        action, content = _request(db, between)
        _by_hand(db, action, **content)
        request.carry_out()


@pytest.mark.parametrize("clicked", [True, False])
@pytest.mark.parametrize("name", ["right second alpha", "member second alpha", "lead second alpha"])
def test_an_agent_switched_off_and_on_again_ends_the_requests_for_it(
    name: str, clicked: bool
) -> None:
    with closing(_world()) as db:
        request = Asked(db, _request(db, name), click=clicked)
        other = Asked(db, _request(db, "right worker alpha"))
        _switch(db, "second", on=False)
        _switch(db, "second", on=True)
        request.has_ended(clicked=clicked)
        other.carry_out()


@pytest.mark.parametrize("clicked", [True, False])
@pytest.mark.parametrize(
    "name",
    ["right second alpha", "member second alpha", "label alpha", "milestone alpha", "repo alpha"],
)
def test_a_project_archived_and_opened_again_ends_the_requests_for_it(
    name: str, clicked: bool
) -> None:
    with closing(_world()) as db:
        action, content = _request(db, "on alpha")
        _by_hand(db, action, **content)
        request = Asked(db, _request(db, name), click=clicked)
        others = [Asked(db, _request(db, n)) for n in ("member second beta", "right worker *")]
        _archive(db, "alpha")
        request.has_ended(clicked=clicked)
        for other in others:
            other.carry_out()


def _make_and_remove(db: Database, what: str) -> None:
    action, content = _request(db, f"{what} alpha")
    made = _by_hand(db, action, **content)
    if what == "agent":
        agents.remove_agent(db, None, actor=asked.OWNER_P, name="made")
    elif what == "label":
        content = {"label_id": made["id"], "project_slug": "alpha", "revision": made["revision"]}
        _by_hand(db, "labels.delete", **content)
    elif what == "milestone":
        asked.as_owner(db, milestones.delete_milestone, ref=made["id"], revision=made["revision"])
    else:
        content = {"slug": "alpha", "repo_id": made.id, "revision": made.revision}
        _by_hand(db, "repos.retire", **content)


MADE = ["agent", "label", "milestone", "repo"]


@pytest.mark.parametrize("what", MADE)
def test_what_was_made_and_removed_by_hand_is_not_made_again_by_an_open_request(what: str) -> None:
    with closing(_world()) as db:
        action, content = _request(db, "on alpha")
        _by_hand(db, action, **content)
        request = Asked(db, _request(db, f"{what} alpha"))
        other = Asked(db, _request(db, "label beta"))
        _make_and_remove(db, what)
        request.has_ended()
        other.carry_out()


def _with_broken_requests(db: Database, change: Callable[[], None]) -> None:
    """`change`, while the database refuses every end of a request."""
    with db.write() as conn:
        conn.execute(
            "CREATE TRIGGER broken BEFORE UPDATE ON delegations"
            " BEGIN SELECT RAISE(ABORT, 'broken'); END"
        )
    try:
        change()
    finally:
        with db.write() as conn:
            conn.execute("DROP TRIGGER broken")


def test_an_agent_is_switched_off_also_when_its_requests_cannot_be_ended() -> None:
    with closing(_world()) as db:
        request = Asked(db, _request(db, "right second alpha"))
        _with_broken_requests(db, lambda: _switch(db, "second", on=False))
        row = db.query_one("SELECT disabled FROM agents WHERE principal_id = 'second'")
        assert row is not None and row["disabled"] == 1
        _switch(db, "second", on=True)
        request.has_ended()


@pytest.mark.parametrize(
    ("has", "request_for"),
    [("right second alpha", "right second *"), ("member second alpha", "member second alpha")],
)
def test_access_is_taken_away_also_when_the_request_cannot_be_ended(
    has: str, request_for: str
) -> None:
    """And the request is looked at again when it is carried out."""
    with closing(_world()) as db:
        action, content = _request(db, has)
        _by_hand(db, action, **content)
        request = Asked(db, _request(db, request_for))
        action, content = _request(db, f"no-{has}")
        before = _all(db)
        _with_broken_requests(db, lambda: _by_hand(db, action, **content))
        assert _all(db) != before
        request.has_ended()


def _account(db: Database, *, on: bool) -> None:
    """The owner's account; a second admin stays, so that it may be switched off."""
    with db.write() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO principals (id, kind, display_name, created_at)"
            " VALUES ('other-admin', 'user', 'Other', 't')"
        )
        conn.execute(
            "INSERT OR IGNORE INTO users (principal_id, role, updated_at)"
            " VALUES ('other-admin', 'admin', 't')"
        )
    assert AuthStore(db).update_user(asked.OWNER, disabled=not on) is not None


def _project_open(db: Database, *, on: bool) -> None:
    action = "projects.restore" if on else "projects.archive"
    _by_hand(db, action, slug="alpha", revision=_project(db, "alpha")["revision"])


# How each is switched off and on, and what says that it is off.
SWITCHES: dict[str, tuple[Callable[..., None], str]] = {
    "project": (_project_open, "SELECT archived_at IS NOT NULL FROM projects WHERE slug = 'alpha'"),
    "agent": (
        lambda db, *, on: _switch(db, "second", on=on),
        "SELECT disabled FROM agents WHERE principal_id = 'second'",
    ),
    "account": (_account, f"SELECT disabled FROM users WHERE principal_id = '{asked.OWNER}'"),
}


def _is_off(db: Database, what: str) -> bool:
    row = db.query_one(SWITCHES[what][1])
    assert row is not None
    return bool(row[0])


ABOUT = ["right second alpha", "member second alpha"]


@pytest.mark.parametrize("name", ABOUT)
@pytest.mark.parametrize("what", SWITCHES)
def test_nothing_is_carried_out_while_it_is_off_also_when_the_request_could_not_be_ended(
    what: str, name: str
) -> None:
    with closing(_world()) as db:
        request = Asked(db, _request(db, name))
        _with_broken_requests(db, lambda: SWITCHES[what][0](db, on=False))
        assert _is_off(db, what)
        request.has_ended()


@pytest.mark.parametrize("name", ["lead second alpha", "project second gamma"])
def test_an_agent_that_is_off_does_not_become_the_lead_of_a_project(name: str) -> None:
    with closing(_world()) as db:
        request = Asked(db, _request(db, name))
        _with_broken_requests(db, lambda: _switch(db, "second", on=False))
        request.has_ended()


@pytest.mark.parametrize("name", ["label alpha", "milestone alpha", "repo alpha", "right second *"])
def test_nothing_is_made_in_an_archived_project_also_when_the_request_could_not_be_ended(
    name: str,
) -> None:
    with closing(_world()) as db:
        action, content = _request(db, "on alpha")
        _by_hand(db, action, **content)
        request = Asked(db, _request(db, name))
        _with_broken_requests(db, lambda: _project_open(db, on=False))
        if name == "right second *":  # not about this one project
            request.carry_out()
        else:
            request.has_ended()


TAKES_AWAY = [("project", "right"), ("project", "member"), ("agent", "right"), ("agent", "member")]


# What only takes away stands in the product. Everything else gives or changes: also a new action, until somebody chooses,
# and also a membership once it can change more than being a member or not.
GIVES_OR_CHANGES = {
    *("agents.create", "agents.patch", "features.set", "rights.grant", "rights.list"),
    *("labels.create", "labels.delete", "labels.patch"),
    *("milestones.archive", "milestones.create", "milestones.move", "milestones.patch"),
    *("milestones.restore", "projects.archive", "projects.create", "projects.patch"),
    *("projects.restore", "repos.create", "repos.patch", "repos.retire", "repos.target"),
    "repos.unretire",
}


def test_every_action_is_chosen_as_taking_away_or_as_giving_or_changing() -> None:
    assert set(asked.LISTED) == ONLY_TAKES_AWAY | GIVES_OR_CHANGES
    assert not ONLY_TAKES_AWAY & GIVES_OR_CHANGES
    who = {"db", "bus", "actor_id", "owner_user_id", "authorization"}
    asks = {a: set(signature(asked.LISTED[a].function).parameters) - who for a in ONLY_TAKES_AWAY}
    assert asks == {"rights.revoke": {"right_id"}, "membership.set": {"name", "slug", "member"}}


@pytest.mark.parametrize(
    "when", ["asked before", "could not be ended", "asked while off", "on again"]
)
@pytest.mark.parametrize(("what", "kind"), TAKES_AWAY)
def test_what_only_takes_away_is_carried_out_while_it_is_off(
    what: str, kind: str, when: str
) -> None:
    left = {
        "right": "SELECT 1 FROM agent_rights WHERE agent_id = 'second' AND revoked_at IS NULL",
        "member": "SELECT 1 FROM agent_projects WHERE agent_id = 'second'",
    }[kind]
    with closing(_world()) as db:
        action, content = _request(db, f"{kind} second alpha")
        _by_hand(db, action, **content)
        assert db.query(left)
        taking = _request(db, f"no-{kind} second alpha")
        off = lambda: SWITCHES[what][0](db, on=False)  # noqa: E731
        if when == "asked while off":
            off()
        request = Asked(db, taking)
        if when == "asked before":
            off()
        elif when == "could not be ended":
            _with_broken_requests(db, off)
        elif when == "on again":  # the owner's answer still stands: it did not lapse silently
            off()
            SWITCHES[what][0](db, on=True)
        assert _is_off(db, what) == (when != "on again")
        request.carry_out()
        assert not db.query(left)


def test_an_account_that_went_off_does_not_become_the_owner_of_a_milestone() -> None:
    """The request ends with the same words as by hand, and makes no milestone."""
    with closing(_world()) as db:
        action, content = _request(db, "on alpha")
        _by_hand(db, action, **content)
        _account(db, on=True)  # makes the second person
        action, content = _request(db, "milestone alpha")
        content["owner_id"] = "other-admin"
        request = Asked(db, (action, content))
        assert AuthStore(db).update_user("other-admin", disabled=True) is not None
        with pytest.raises(ApiError, match="switched off"):
            request.carry_out()
        with pytest.raises(ApiError, match="switched off"):
            _by_hand(db, action, **{**content, "title": "by hand"})
        assert not db.query("SELECT 1 FROM milestones")


@pytest.mark.parametrize("what", SWITCHES)
def test_it_is_not_switched_on_again_while_the_requests_for_it_cannot_be_ended(what: str) -> None:
    switch = SWITCHES[what][0]
    with closing(_world()) as db:
        requests = [Asked(db, _request(db, name)) for name in ABOUT]
        _with_broken_requests(db, lambda: switch(db, on=False))
        with pytest.raises((ApiError, sqlite3.Error)):
            _with_broken_requests(db, lambda: switch(db, on=True))
        assert _is_off(db, what)
        switch(db, on=True)
        assert not _is_off(db, what)
        for request in requests:
            request.has_ended()


@pytest.mark.parametrize("what", SWITCHES)
def test_it_is_switched_on_again_when_there_is_no_request_to_end(what: str) -> None:
    switch = SWITCHES[what][0]
    with closing(_world()) as db:
        switch(db, on=False)
        _with_broken_requests(db, lambda: switch(db, on=True))
        assert not _is_off(db, what)


@pytest.mark.parametrize("what", ["project", "agent"])
def test_a_request_to_switch_it_on_again_is_carried_out(what: str) -> None:
    with closing(_world()) as db:
        SWITCHES[what][0](db, on=False)
        if what == "project":
            again: Request = (
                "projects.restore",
                {"slug": "alpha", "revision": _project(db, "alpha")["revision"]},
            )
        else:
            row = db.query_one("SELECT revision FROM agents WHERE principal_id = 'second'")
            assert row is not None
            changes = {"disabled": False}
            again = (
                "agents.patch",
                {"name": "second", "revision": row["revision"], "changes": changes},
            )
        Asked(db, again).carry_out()
        assert not _is_off(db, what)
