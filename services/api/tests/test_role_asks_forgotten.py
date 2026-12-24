"""CL-853: at the end of a request crewhub looks back whether a write of a project asked the roles.
In every other test a forgotten question is an error (`strict`, tests/conftest.py)."""

import itertools
import logging
from typing import Any

import pytest

from crewhub_loops.api import permission_observer_mw
from crewhub_loops.auth import caller
from crewhub_loops.auth import permission_catalogue as catalogue
from crewhub_loops.auth.permission_roles import PROJECT_ADMIN
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import held_roles, project_access, role_asks
from crewhub_loops.domain.tx import Tx, write_tx
from test_permission_parity import PROJECT, WHO, World, draft_attachment
from test_permission_parity import world as world
from test_ties import AGENT, OWNER, change, ok, state

NUMBER = itertools.count()
EDIT = ("PATCH", "/api/tickets/{ref}")


@pytest.fixture
def forgets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody asks: as a road would be where the question was forgotten."""
    monkeypatch.setattr(role_asks, "ask", lambda *_, **__: None)
    monkeypatch.setattr(role_asks, "_forgotten", set())


def test_a_forgotten_question_is_an_error_in_the_tests(
    world: World,  # noqa: F811
    forgets: None,
) -> None:
    key = _ticket(world)
    with pytest.raises(AssertionError, match=r"PATCH /api/tickets/\{ref\} wrote and asked no role"):
        change(world, key, title="Another")


def _ticket(w: World) -> str:
    role_asks.strict = False
    try:
        return w.ticket()
    finally:
        role_asks.strict = True
        role_asks._forgotten.clear()


def test_outside_the_tests_it_is_one_line_for_each_road_and_refuses_nothing(
    world: World,  # noqa: F811
    forgets: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(role_asks, "strict", False)
    key = world.ticket()
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger=role_asks.__name__):
        ok(change(world, key, title="Another"))
        ok(change(world, key, title="And another"))
    said = [r.getMessage() for r in caplog.records]
    assert said == ["PATCH /api/tickets/{ref} wrote something and asked no role"]


@pytest.mark.parametrize(
    ("forgot", "status", "road", "noticed"),
    [
        (True, 200, EDIT, True),
        (False, 200, EDIT, False),
        (True, 409, EDIT, False),  # refused, but something was noted
        (True, 200, ("POST", "/api/tickets/{ref}/move"), True),
        (True, 200, ("POST", "/api/intake/{project_id}/requests"), True),
        (True, 200, ("POST", "/api/labels"), False),  # for all projects
        (True, 200, ("POST", "/api/users"), False),  # of the installation
        (True, 200, ("POST", "/no/such/road"), False),
    ],
)
def test_only_a_write_of_a_project_that_went_through_counts(
    forgot: bool, status: int, road: tuple[str, str], noticed: bool
) -> None:
    seen = caller.Seen(wrote=True, forgot=forgot)
    if noticed:
        with pytest.raises(AssertionError, match="asked no role"):
            role_asks.look_back(*road, status, seen)
    else:
        role_asks.look_back(*road, status, seen)
    role_asks.look_back(*road, status, None)  # nobody signed in


def test_every_road_that_may_stay_silent_is_a_road(world: World) -> None:  # noqa: F811
    assert role_asks.ASK_NOTHING <= set(catalogue.ROADS)
    assert not any(role_asks.must_ask(*road) for road in role_asks.ASK_NOTHING)
    assert sum(role_asks.must_ask(*road) for road in catalogue.ROADS) > 80


def test_a_move_asks_and_a_move_that_forgets_is_noticed(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ok(world.move(world.ticket(), "planned", OWNER))
    key = world.ticket()
    monkeypatch.setattr(role_asks, "ask_change", lambda *_: None)
    with pytest.raises(AssertionError, match="move wrote and asked no role"):
        world.move(key, "planned", OWNER)


def test_a_label_of_one_project_is_out_of_reach_of_the_roads_that_ask_nothing(
    world: World,  # noqa: F811
) -> None:
    made = world.send(
        OWNER, "POST", f"/api/projects/{PROJECT}/labels", json={"name": "ours", "color": "coral"}
    )
    label = made.json()["label"]
    url, revision = f"/api/labels/{label['id']}", {"revision": label["revision"]}
    for got in (
        world.send(OWNER, "PATCH", url, json={**revision, "name": "theirs"}),
        world.send(OWNER, "DELETE", url, params=revision),
    ):
        assert got.status_code == 404, got.text
    assert not {road for road in role_asks.ASK_NOTHING if "{slug}" in road[1]}


def test_a_second_write_that_forgets_is_noticed_after_a_first_one_that_asked(
    world: World,  # noqa: F811
) -> None:
    db = state(world).db
    seen = caller.Seen()
    token = caller.seen.set(seen)
    try:
        with write_tx(db) as tx:
            role_asks.ask(tx, OWNER.id, "ticket.create", _project(db))
            _write(tx)
        assert (seen.wrote, seen.forgot) == (True, False)
        with write_tx(db) as tx:
            tx.query_one("SELECT 1 FROM meta")  # it changes nothing, so it has nothing to ask
        with write_tx(db) as tx:
            role_asks.asks_nothing(tx, "link title")
            _write(tx)
        assert not seen.forgot
        with write_tx(db) as tx:
            _write(tx)
        assert seen.forgot
    finally:
        caller.seen.reset(token)
    with write_tx(db) as tx, pytest.raises(ValueError, match="no such reason"):
        role_asks.asks_nothing(tx, "because")


def _write(tx: Tx) -> None:
    tx.execute("INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES ('x', 'y', 't')")


def _project(db: Database) -> str:
    return str(db.query_one("SELECT id FROM projects WHERE slug = ?", (PROJECT,))["id"])


@pytest.mark.parametrize("broken", ["must_ask", "_forgotten", "the log too"])
def test_a_fault_in_looking_back_never_reaches_a_request_that_is_saved(
    world: World,  # noqa: F811
    forgets: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    broken: str,
) -> None:
    monkeypatch.setattr(role_asks, "strict", False)
    key = world.ticket()

    def fault(*_: Any, **__: Any) -> None:
        raise RuntimeError("private")

    if broken == "_forgotten":
        monkeypatch.setattr(role_asks, "_forgotten", None)
    else:
        monkeypatch.setattr(role_asks, "must_ask", fault)
    if broken == "the log too":
        monkeypatch.setattr(permission_observer_mw.log, "exception", fault)
    caplog.clear()
    assert ok(change(world, key, title="Another"))["ticket"]["title"] == "Another"
    said = [r.getMessage() for r in caplog.records if r.name == permission_observer_mw.__name__]
    line = "It could not be looked back whether a write asked the roles"
    assert said == ([] if broken == "the log too" else [line])


@pytest.mark.parametrize("position", ["off", "on"])
@pytest.mark.parametrize("who", ["member", "a project admin", "agent", "designated_lead"])
def test_the_labels_of_all_projects_stay_closed_to_who_has_no_right_there(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    who: str,
    position: str,
) -> None:
    db, person = state(world).db, WHO["member" if who == "a project admin" else who]
    new = {"name": f"All {next(NUMBER)}", "color": "coral"}
    label = ok(world.send(OWNER, "POST", "/api/labels", json=new))["label"]
    url, revision = f"/api/labels/{label['id']}", {"revision": label["revision"]}
    monkeypatch.setattr(project_access, "position", lambda _: position)
    if who == "a project admin":
        roles = (PROJECT_ADMIN,)
        monkeypatch.setattr(held_roles, "held_roles", lambda *_: roles)
        monkeypatch.setattr(held_roles, "roles_or_fault", lambda *_: roles)
    before = [tuple(r) for r in db.query("SELECT * FROM labels ORDER BY id")]
    for got in (
        world.send(person, "POST", "/api/labels", json={**new, "name": "Mine"}),
        world.send(person, "PATCH", url, json={**revision, "name": "Mine"}),
        world.send(person, "DELETE", url, params=revision),
    ):
        assert got.status_code == 403, got.text
    assert [tuple(r) for r in db.query("SELECT * FROM labels ORDER BY id")] == before


def _file(w: World, by: Any, where: str) -> str:
    ident, db = draft_attachment(w, by), state(w).db
    if where == "ticket":
        url, body = f"/api/tickets/{w.ticket()}/comments", {"bodyMarkdown": "see"}
        ok(w.send(by, "POST", url, json={**body, "attachmentIds": [ident]}))
    if where == "chat":
        n = next(NUMBER)
        with db.write() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO dm_threads VALUES ('th_1', ?, 't', 't')", (AGENT.id,)
            )
            conn.execute(
                "INSERT INTO dm_messages (id, thread_id, author_id, body, body_text, client_id,"
                " created_at) VALUES (?, 'th_1', ?, '{}', 'x', ?, 't')",
                (f"dm_{n}", by.id, str(n)),
            )
            conn.execute(
                "UPDATE attachments SET dm_message_id = ? WHERE id = ?", (f"dm_{n}", ident)
            )
    return ident


@pytest.mark.parametrize(
    ("where", "by", "who", "status"),
    [
        ("loose", "member", "member", 204),
        ("loose", "member", "admin", 404),
        ("loose", "agent", "designated_lead", 404),
        ("chat", "agent", "agent", 204),
        ("chat", "agent", "admin", 204),
        ("chat", "agent", "member", 404),
        ("chat", "admin", "agent", 403),
    ],
)
def test_a_file_that_belongs_to_no_project_is_removed_without_a_question(
    world: World,  # noqa: F811
    where: str,
    by: str,
    who: str,
    status: int,
) -> None:
    ident = _file(world, WHO[by], where)
    got = world.send(WHO[who], "DELETE", f"/api/attachments/{ident}")
    assert got.status_code == status, got.text


def test_a_file_on_a_ticket_still_has_to_ask(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ident = _file(world, OWNER, "ticket")
    monkeypatch.setattr(role_asks, "ask", lambda *_, **__: None)
    with pytest.raises(AssertionError, match="DELETE /api/attachments/.* asked no role"):
        world.send(OWNER, "DELETE", f"/api/attachments/{ident}")
