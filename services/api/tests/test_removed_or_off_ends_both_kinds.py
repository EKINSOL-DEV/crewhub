"""CL-949 with CL-938: what the owner confirmed in the chat and what they approved for a terminal
login end in the same change, each by its own code."""

from collections.abc import Callable
from contextlib import closing
from typing import Any

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.store import AuthStore
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agents, owner_requests, projects
from owner_id import OWNER_ID
from test_cli_logins import make_login
from test_requests_together import SWITCHES, Asked, _is_off, _project, _request, _switch, _world


def _remove(db: Database) -> None:
    agents.remove_agent(db, None, actor=asked.OWNER_P, name="second")


def _account_off_and_on(db: Database) -> None:
    with db.write() as conn:  # another admin, or the account cannot be switched off
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at)"
            " VALUES ('boss', 'user', 'Boss', '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at)"
            " VALUES ('boss', 'admin', '2026-01-01T00:00:00Z')"
        )
    for disabled in (True, False):
        AuthStore(db).update_user(asked.OWNER, disabled=disabled)


class Terminal:
    """An approved request of a terminal login: make `second` the lead of alpha, or another one."""

    def __init__(self, db: Database, *, removal: bool = False, other: Any = None) -> None:
        self.db = db
        _, _, self.login = make_login(db)
        lead = {"slug": "alpha", "revision": _project(db, "alpha")["revision"], "leadId": "second"}
        what = ("agent.remove", {"name": "second"}) if removal else ("project.lead", lead)
        asks = owner_requests.submit(db, None, self.login, *(other or what), OWNER_ID)
        self.id = str(asks["id"])
        owner_requests.decide(
            db, None, asked.OWNER_P, self.id, approve=True, owner_user_id=OWNER_ID
        )

    def state(self) -> str:
        row = self.db.query_one("SELECT state FROM owner_requests WHERE id = ?", (self.id,))
        assert row is not None
        return str(row["state"])

    def pane(self) -> object:
        row = self.db.query_one("SELECT pane_state FROM owner_requests WHERE id = ?", (self.id,))
        assert row is not None
        return row["pane_state"]

    def has_ended(self) -> None:
        with pytest.raises(ApiError, match="ended"):
            owner_requests.execute(self.db, None, self.login, self.id, OWNER_ID)
        assert _project(self.db, "alpha")["lead_id"] == "worker"


@pytest.mark.parametrize("change", [_remove, _account_off_and_on])
def test_both_kinds_of_requests_end_together(
    change: Callable[[Database], None],
) -> None:
    with closing(_world()) as db:
        chat, terminal = Asked(db, _request(db, "right second alpha")), Terminal(db)
        change(db)
        chat.has_ended()
        terminal.has_ended()


@pytest.mark.parametrize("what", ["agent", "project"])
def test_off_and_on_again_ends_the_open_requests_about_it(what: str) -> None:
    switch = SWITCHES[what][0]
    with closing(_world()) as db:
        chat, terminal = Asked(db, _request(db, "right second alpha")), Terminal(db)
        switch(db, on=False)
        assert terminal.state() == "expired"
        switch(db, on=True)
        chat.has_ended()
        terminal.has_ended()


@pytest.mark.parametrize("what", ["agent", "project"])
def test_off_goes_through_when_a_terminal_request_cannot_be_ended_and_on_does_not(
    what: str,
) -> None:
    switch = SWITCHES[what][0]
    with closing(_world()) as db:
        terminal = Terminal(db)
        with db.write() as conn:
            conn.execute(
                "CREATE TRIGGER stuck BEFORE UPDATE OF state ON owner_requests"
                " BEGIN SELECT RAISE(ABORT, 'stuck'); END"
            )
        switch(db, on=False)
        assert _is_off(db, what) and terminal.state() == "approved"
        with pytest.raises(ApiError, match="could not be ended, so nothing changed"):
            switch(db, on=True)
        assert _is_off(db, what)
        with db.write() as conn:
            conn.execute("DROP TRIGGER stuck")
        switch(db, on=True)
        terminal.has_ended()


def test_an_agent_that_is_switched_off_first_can_still_be_removed_and_one_that_is_on_again_not() -> (
    None
):
    second = "SELECT 1 FROM agents WHERE principal_id = 'second'"
    with closing(_world()) as db:
        remove = Terminal(db, removal=True)
        _switch(db, "second", on=False)
        owner_requests.execute(db, None, remove.login, remove.id, OWNER_ID)
        assert db.query_one(second) is None
    with closing(_world()) as db:
        remove = Terminal(db, removal=True)
        _switch(db, "second", on=False)
        _switch(db, "second", on=True)
        remove.has_ended()
        assert db.query_one(second) is not None


KEY = ("lead.key", {"name": "second", "keyDigest": "a" * 64})
LANE = (
    "lane.set",
    {"name": "second", "session": "s", "pane": "w1:p1"}
    | {"kind": "claude", "model": "opus", "cwd": "/home/tester/work", "accountId": 1},
)
NEW = ("lead.new", {**LANE[1], "name": "third", "keyDigest": "b" * 64})
del NEW[1]["pane"]


def _lanes_here(db: Database) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', 'now')"
            " ON CONFLICT(key) DO UPDATE SET value = 'db'"
        )


@pytest.mark.parametrize("other", [KEY, LANE], ids=["key", "lane"])
def test_an_agent_that_is_off_gets_no_key_and_no_lane(other: Any) -> None:
    with closing(_world()) as db:
        _lanes_here(db)
        with db.write() as conn:  # the ending at the switch fails, so the request is still there
            conn.execute(
                "CREATE TRIGGER stuck BEFORE UPDATE OF state ON owner_requests"
                " WHEN NEW.state = 'expired' BEGIN SELECT RAISE(ABORT, 'stuck'); END"
            )
        early = Terminal(db, other=other)
        _switch(db, "second", on=False)
        assert early.state() == "approved"
        with db.write() as conn:
            conn.execute("DROP TRIGGER stuck")
        with pytest.raises(ApiError, match="changed"):
            owner_requests.execute(db, None, early.login, early.id, OWNER_ID)
        with pytest.raises(ApiError, match="switched off"):
            owner_requests.submit(db, None, early.login, *other, OWNER_ID)


@pytest.mark.parametrize("back", [False, True])
def test_the_pane_of_a_new_agent_is_not_recorded_after_it_went_off(back: bool) -> None:
    with closing(_world()) as db:
        _lanes_here(db)
        new = Terminal(db, other=NEW)
        owner_requests.execute(db, None, new.login, new.id, OWNER_ID)
        _switch(db, "third", on=False)
        if back:
            _switch(db, "third", on=True)
        with pytest.raises(ApiError, match="No pane is waiting"):
            owner_requests.record_pane(db, None, new.login, new.id, "w1:p1", OWNER_ID)


@pytest.mark.parametrize("used", [False, True])
def test_a_folder_request_for_a_project_with_the_name_of_the_agent_keeps_what_it_has(
    used: bool,
) -> None:
    """Only a request for a new agent ever opens a pane, so the pane that is closed by name is that
    agent's: a request for a project has none, also when the project has the same name."""
    with closing(_world()) as db:
        with db.write() as conn:
            conn.execute(
                "UPDATE projects SET slug = 'second', root_folder = '/x/second' WHERE slug = 'beta'"
            )
            conn.execute(
                "INSERT INTO project_starts (project_id, owner, repo, created_by, created_at)"
                " VALUES (?, 'o', 'r', ?, 'now')",
                (_project(db, "second")["id"], OWNER_ID),
            )
        folder = Terminal(db, other=("project.checkout", {"slug": "second"}))
        if used:
            owner_requests.execute(db, None, folder.login, folder.id, OWNER_ID)
        row = "SELECT * FROM owner_requests WHERE id = ?"
        before = tuple(db.query_one(row, (folder.id,)) or ())
        assert before and folder.pane() is None
        _switch(db, "second", on=False)
        _switch(db, "second", on=True)
        assert tuple(db.query_one(row, (folder.id,)) or ()) == before


def test_another_agent_or_project_leaves_the_request() -> None:
    with closing(_world()) as db:
        terminal = Terminal(db)
        _switch(db, "ops-lead", on=False)
        revision = _project(db, "beta")["revision"]
        asked.as_owner(db, projects.archive_project, slug="beta", revision=revision)
        owner_requests.execute(db, None, terminal.login, terminal.id, OWNER_ID)
        assert _project(db, "alpha")["lead_id"] == "second"
