"""CL-853: the owner turns the project roles off. Over the real door: a real login and the click.
Off is the way out, so it works while anything about the roles is broken."""

import json
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import permission_catalogue, users_cli
from crewhub_loops.domain import (
    features,
    project_access,
    role_asks,
    roles_switch,
    write_journal,
)
from crewhub_loops.domain.tx import Tx
from full_schema import full_schema  # noqa: F401  (a fixture)
from owner_id import OWNER_ID

BEFORE_THE_ROLES = "the switch is tried from every stand, also from before the first filling"
pytestmark = pytest.mark.usefixtures("full_schema")  # a 400 answer asks for the schema

OFF = "/api/project-access/enforcing/off"
KEY = "roles_enforced"


def _switch(db: Any, stored: str, filled: bool = True) -> None:
    with db.write() as conn:
        if filled and conn.execute("SELECT 1 FROM project_access_seed").fetchone() is None:
            conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','x','t')")
        conn.execute(
            "INSERT INTO global_features (key,value,updated_at,updated_by) VALUES (?,?,'t',?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (KEY, stored, OWNER_ID),
        )


def _stored(db: Any) -> Any:
    row = db.query_one("SELECT value FROM global_features WHERE key=?", (KEY,))
    return None if row is None else row["value"]


def _lines(db: Any) -> list[dict[str, Any]]:
    return [
        {"by": r["actor_id"], "what": r["transition"], **json.loads(r["evidence"])}
        for r in db.query(
            "SELECT * FROM audit_entries WHERE action='feature.global.set' AND target_id=?"
            " ORDER BY id",
            (KEY,),
        )
    ]


def _events(db: Any) -> int:
    found = db.query("SELECT payload FROM events WHERE type='feature.updated'")
    return sum(json.loads(r["payload"])["key"] == KEY for r in found)


def _away(*tables: str) -> Callable[[Any, pytest.MonkeyPatch], None]:
    def take(door: Any, _: pytest.MonkeyPatch) -> None:
        write_journal.sandbox(door.db)  # its triggers read these tables
        with door.db.exclusive("a test takes tables away") as conn:
            conn.execute("PRAGMA legacy_alter_table = ON")
            for table in tables:
                conn.execute(f"ALTER TABLE {table} RENAME TO gone_{table}")

    return take


@pytest.fixture(autouse=True)
def _tables_back(real_door: Any) -> Iterator[None]:
    """The world serves the whole module, and its connection keeps what a rename did."""
    yield
    with real_door.db.exclusive("the tables come back") as conn:
        found = conn.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE 'gone\\_%' ESCAPE '\\'"
        )
        for (name,) in found.fetchall():
            conn.execute(f"ALTER TABLE {name} RENAME TO {name.removeprefix('gone_')}")


@pytest.fixture
def click(real_door: Any) -> Callable[[], Any]:
    owner = real_door.session(OWNER_ID)
    return lambda: owner.post(OFF, headers={"origin": real_door.origin})


def test_off_is_refused_to_everybody_but_the_owner_on_the_page(real_door: Any) -> None:
    owner = real_door.session(OWNER_ID)
    _switch(real_door.db, "true")
    origin = {"origin": real_door.origin}
    said = {
        "nobody": real_door.anonymous().post(OFF, headers=origin),
        "another admin": real_door.session("ann").post(OFF, headers=origin),
        "a member": real_door.session("mia", "member").post(OFF, headers=origin),
        "the admin key": real_door.key("x", scope="admin").post(OFF),
        "an agent": real_door.key("mate").post(OFF),
        "a terminal login": real_door.login(owner).post(OFF),
        "without the page": owner.post(OFF),
    }
    codes = {who: (r.status_code, r.json()["error"]["code"]) for who, r in said.items()}
    assert codes.pop("nobody") == (401, "unauthenticated")
    assert codes.pop("another admin") == (403, "owner_only")
    assert codes.pop("without the page") == (403, "origin_required")
    assert {status for status, _ in codes.values()} == {403}, codes
    # and no request that waits for a click can carry it
    asked = real_door.login(owner).post(
        "/api/owner-requests", json={"operation": "roles.off", "payload": {}}
    )
    assert asked.status_code == 400
    assert _stored(real_door.db) == "true" and _lines(real_door.db) == []


def test_the_write_itself_asks_for_the_owner_too(real_door: Any) -> None:
    real_door.session("ann")
    _switch(real_door.db, "true")
    for who in ("ann", "loop-lead", "system"):
        with pytest.raises(ApiError) as no:
            roles_switch.turn_off(real_door.db, None, actor_id=who, owner_user_id=OWNER_ID)
        assert no.value.status == 403
    assert _stored(real_door.db) == "true"


@pytest.mark.parametrize(("stored", "said"), [("true", "on"), ('"log"', "log"), ("[1]", None)])
def test_the_page_reads_where_the_switch_stands(
    real_door: Any, click: Callable[[], Any], stored: str, said: str | None
) -> None:
    page = real_door.session("ann")
    assert page.get("/api/access/state").json()["position"] == "off"
    _switch(real_door.db, stored)
    assert page.get("/api/access/state").json()["position"] == said
    assert click().status_code == 200
    assert page.get("/api/access/state").json()["position"] == "off"


@pytest.mark.parametrize(
    ("stored", "before"), [("true", "on"), ('"log"', "log"), ("false", "off"), (None, "off")]
)
def test_off_works_from_every_position_and_twice(
    real_door: Any, click: Callable[[], Any], stored: str | None, before: str
) -> None:
    db = real_door.db
    if stored is not None:
        _switch(db, stored)
    first = click()
    assert (first.status_code, first.json()) == (200, {"position": "off"})
    assert click().status_code == 200
    assert _stored(db) == "false" and project_access.position(db) == "off"
    lines = _lines(db)
    assert [(x["by"], x["what"], x["value"]) for x in lines] == [
        (OWNER_ID, f"{before} -> off", False),
        (OWNER_ID, "off -> off", False),
    ]
    assert lines[1]["revision"] == lines[0]["revision"] + 1
    assert _events(db) == (before != "off")


@pytest.mark.parametrize(
    ("stored", "filled"), [('"loog-secret"', True), ("[1]", True), ("true", False)]
)
def test_off_works_when_the_value_cannot_be_read(
    real_door: Any, click: Callable[[], Any], stored: str, filled: bool
) -> None:
    _switch(real_door.db, stored, filled)
    assert click().status_code == 200
    assert project_access.position(real_door.db) == "off" and _events(real_door.db) == 1
    (line,) = _lines(real_door.db)
    assert line["what"] == "unreadable -> off" and "loog" not in json.dumps(line)


def _journal(door: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    write_journal.sandbox(door.db)

    class Broken(set[int]):
        def add(self, _: int) -> None:
            raise RuntimeError("planted")

    monkeypatch.setattr(write_journal, "_active", Broken())  # every write starts with it


def _new_project(door: Any, _: pytest.MonkeyPatch) -> None:
    with door.db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
            " VALUES ('pr_old','older','OLD','Older','loop-lead','t','t')"
        )
    assert "pr_old" in project_access.without_history(door.db)


def _migration(door: Any, _: pytest.MonkeyPatch) -> None:
    with door.db.write() as conn:
        conn.execute(
            """INSERT INTO meta (key,value,updated_at)
            VALUES ('identity_freeze','{"ids":["loop-lead","mate"]}','t')"""
        )


def _no_list(_: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    # As it really runs: the look afterwards needs the list too, and only the tests let its error out
    monkeypatch.setattr(role_asks, "strict", False)
    monkeypatch.setattr(permission_catalogue, "action", lambda *_: 1 / 0)
    monkeypatch.setattr(permission_catalogue, "ACTIONS", None)


def _no_event(_: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Tx, "emit", lambda *_, **__: 1 / 0)


BROKEN: dict[str, Callable[[Any, pytest.MonkeyPatch], None]] = {
    "the write journal": _journal,
    "the projects": _away("projects"),
    "a project without a first version": _new_project,
    "the rules of a project": _away("project_status_rules"),
    "the roles": _away("project_roles", "project_access_revisions"),
    "what a role contains": _away("project_own_roles", "project_own_role_actions"),
    "the list of actions": _no_list,
    "the first filling": _away("project_access_seed"),
    "an identity migration runs": _migration,
    "the event": _no_event,
}


# The record of changes watches these tables, so it stops as well. Off does not wait for it.
STOPS_THE_RECORD = {
    "the write journal",
    "the rules of a project",
    "the roles",
    "what a role contains",
}


@pytest.mark.parametrize("what", BROKEN)
def test_off_works_while_something_else_is_broken(
    real_door: Any, click: Callable[[], Any], monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    _switch(real_door.db, "true")
    BROKEN[what](real_door, monkeypatch)
    assert click().status_code == 200
    assert _stored(real_door.db) == "false" and len(_lines(real_door.db)) == 1
    assert (write_journal.status()["state"] == "failed") == (what in STOPS_THE_RECORD)
    write_journal.revive()


@pytest.mark.parametrize("stored", ["true", "false"])
def test_the_page_can_say_whether_they_are_off_when_the_filling_cannot_be_read(
    real_door: Any, click: Callable[[], Any], monkeypatch: pytest.MonkeyPatch, stored: str
) -> None:
    page = real_door.session("ann")
    _switch(real_door.db, stored)
    _away("project_access_seed")(real_door, monkeypatch)
    before = page.get("/api/access/state")
    assert (before.status_code, before.json()["state"]) == (200, None)
    assert before.json()["position"] == (None if stored == "true" else "off")
    assert click().status_code == 200
    after = page.get("/api/access/state").json()
    assert (after["state"], after["position"]) == (None, "off")


def test_off_says_so_when_the_table_of_the_settings_is_gone(
    real_door: Any, click: Callable[[], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _switch(real_door.db, "true")
    _away("global_features")(real_door, monkeypatch)
    answer = click()
    assert answer.status_code == 503
    assert "were not turned off" in answer.json()["error"]["message"]
    assert _lines(real_door.db) == []


def test_the_value_and_the_audit_line_go_together(
    real_door: Any, click: Callable[[], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _switch(real_door.db, "true")
    monkeypatch.setattr(roles_switch.audit, "record", lambda *_, **__: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        click()
    assert _stored(real_door.db) == "true" and _events(real_door.db) == 0


def test_after_off_the_boundary_counts_as_its_setting_stands(
    real_door: Any, click: Callable[[], Any]
) -> None:
    db = real_door.db
    _switch(db, "true")
    with db.write() as conn:
        conn.execute(
            "INSERT INTO global_features (key,value,updated_at,updated_by)"
            " VALUES ('agent_write_boundary','\"off\"','t',?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (OWNER_ID,),
        )
    assert features.write_boundary_mode(db, owner_user_id=OWNER_ID) == "on"
    assert click().status_code == 200
    assert features.write_boundary_mode(db, owner_user_id=OWNER_ID) == "off"


def test_off_works_after_the_owner_was_switched_off_and_on_again_on_the_computer(
    real_door: Any, click: Callable[[], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    db = real_door.db
    _switch(db, "true")
    monkeypatch.setattr(users_cli, "open_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    assert users_cli.main(["disable", OWNER_ID]) == 1  # never the last admin
    real_door.session("ann")
    assert users_cli.main(["disable", OWNER_ID]) == 0
    assert click().status_code == 401 and _stored(db) == "true"
    assert users_cli.main(["enable", OWNER_ID]) == 0
    owner = real_door.session(OWNER_ID)  # a new login
    assert owner.post(OFF, headers={"origin": real_door.origin}).status_code == 200
    assert _stored(db) == "false"


def test_off_needs_the_right_owner_in_the_settings_of_the_server(
    real_door: Any, click: Callable[[], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _switch(real_door.db, "true")
    with monkeypatch.context() as m:
        other = real_door.state.settings.model_copy(update={"owner_user_id": "somebody"})
        m.setattr(real_door.state, "settings", other)
        assert click().json()["error"]["code"] == "owner_only"
        assert _stored(real_door.db) == "true"
    assert click().status_code == 200 and _stored(real_door.db) == "false"
