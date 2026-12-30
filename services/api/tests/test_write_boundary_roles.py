"""CL-853: while the project roles are on, the agent write boundary is on, whatever its own setting
and the owner's account say. Over the real app and routes."""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import crewhub as cli
import pytest
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import write_boundary
from crewhub_loops.domain import boundary_list, project_access_standing
from crewhub_loops.domain.project_access import SwitchUnreadableError
from crewhub_loops.timeutil import iso_after
from test_write_boundary import (
    LOOP_LEAD,
    OPERATOR,
    PERSON,
    REACH_LEAD,
    as_,
    make_client,
    new_ticket,
    patch,
)


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    with record_in_memory_for_module_app():
        yield from make_client(tmp_path_factory.mktemp("wb-roles"))


@pytest.fixture
def ticket(client: TestClient) -> Iterator[str]:
    stand(client)
    yield new_ticket(client, LOOP_LEAD)
    stand(client)


def _db(client: TestClient) -> Any:
    return client.app.state.chl.db  # type: ignore[attr-defined]


def stand(
    client: TestClient, roles: object = False, setting: str = "log", owner_off: bool = False
) -> None:
    with _db(client).write() as conn:
        if conn.execute("SELECT 1 FROM project_access_seed").fetchone() is None:
            conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','x','t')")
        for key, value in (("roles_enforced", roles), ("agent_write_boundary", setting)):
            conn.execute(
                "INSERT INTO global_features (key,value,updated_at,updated_by) VALUES (?,?,'t',?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value), PERSON.id),
            )
        conn.execute("UPDATE users SET disabled=? WHERE principal_id=?", (owner_off, PERSON.id))


def comment(client: TestClient, key: str) -> Any:
    return client.post(f"/api/tickets/{key}/comments", json={"bodyMarkdown": "hello"})


def create(client: TestClient, _key: str) -> Any:
    return client.post("/api/tickets", json={"project": "crewhub-loops", "title": "New"})


def edit(client: TestClient, key: str) -> Any:
    return patch(client, key, priority="low")


WRITES: tuple[Callable[[TestClient, str], Any], ...] = (comment, create, edit)


def answers(client: TestClient, key: str) -> list[tuple[int, str]]:
    """What an agent that is no member hears on each road; the wording of a refusal is that of the
    boundary in `on`."""
    as_(client, REACH_LEAD)
    got = [write(client, key) for write in WRITES]
    return [(r.status_code, r.json().get("error", {}).get("code", "")) for r in got]


def command(client: TestClient, key: str) -> str:
    """The comment that a feature writes for the agent, outside a request."""
    db = _db(client)
    row = db.query_one(
        "SELECT t.* FROM tickets t JOIN projects p ON p.id=t.project_id"
        " WHERE p.key || '-' || t.number = ?",
        (key,),
    )
    try:
        write_boundary.enforce_comment_write(db, REACH_LEAD, row, PERSON.id)
    except ApiError as no:
        return no.code
    return "goes on"


def shown(client: TestClient) -> str:
    as_(client, OPERATOR)
    return str(client.get("/api/write-boundary/record").json()["mode"])


def count(client: TestClient) -> int:
    return int(_db(client).query_one("SELECT count(*) AS n FROM comments")["n"])


@pytest.mark.parametrize("owner_off", [False, True])
@pytest.mark.parametrize("setting", ["off", "log", "on"])
def test_an_outsider_stays_refused_while_the_roles_are_on(
    client: TestClient, ticket: str, setting: str, owner_off: bool
) -> None:
    stand(client, True, setting, owner_off)
    before = count(client)
    assert answers(client, ticket) == [(404, "not_a_member")] * 3  # it can read, so it hears why
    assert command(client, ticket) == "not_found"
    assert shown(client) == "on" and count(client) == before


@pytest.mark.parametrize("roles", [False, "log"])
@pytest.mark.parametrize("setting", ["off", "log"])
def test_the_setting_counts_as_it_stands_while_the_roles_are_not_on(
    client: TestClient, ticket: str, setting: str, roles: object
) -> None:
    stand(client, True, setting)
    assert answers(client, ticket)[0][0] == 404
    stand(client, roles, setting)  # the roles go off (or to `log`) again
    assert [status for status, _ in answers(client, ticket)] == [201, 201, 200]
    assert command(client, ticket) == "goes on" and shown(client) == setting


@pytest.mark.parametrize("setting", ["off", "log", "on"])
def test_a_write_is_refused_while_nobody_can_read_whether_the_roles_are_on(
    client: TestClient, ticket: str, setting: str
) -> None:
    stand(client, "loog", setting)
    before = count(client)
    assert answers(client, ticket) == [(503, "unavailable")] * 3
    assert comment(client, ticket).json()["error"]["message"] == SwitchUnreadableError().message
    assert command(client, ticket) == "unavailable"
    assert shown(client) == "unreadable" and count(client) == before


@pytest.mark.parametrize(("roles", "mode"), [(True, "on"), (False, "off")])
def test_the_comparison_of_the_roles_reckons_with_the_same_mode(
    client: TestClient, ticket: str, roles: bool, mode: str
) -> None:
    stand(client, roles, "off")
    with _db(client).reading() as reader:
        found = project_access_standing.owner_snapshot(reader, PERSON, PERSON.id)
    assert found.boundary_mode == mode


SETTING = "/api/features/global/agent_write_boundary"


@pytest.mark.parametrize(
    ("roles", "held", "said"),
    [
        (True, "roles", "such writes are refused now, because the project roles are on"),
        ("loog", "unreadable", "so every write that this checks is refused"),
        ("log", None, "The write boundary only records: it refuses nothing now."),
        (False, None, "The write boundary only records: it refuses nothing now."),
    ],
)
def test_the_page_and_the_command_say_when_the_setting_does_not_count(
    client: TestClient,
    ticket: str,
    capsys: pytest.CaptureFixture[str],
    roles: object,
    held: str | None,
    said: str,
) -> None:
    stand(client, roles, "log")
    as_(client, PERSON)
    found = client.get(SETTING).json()
    assert (found["feature"]["value"], found["held"]) == ("log", held)  # the setting as it stands
    assert client.get(SETTING.replace("agent_write_boundary", "bubbles")).json()["held"] is None
    as_(client, LOOP_LEAD)  # what the roles do is told to an admin alone
    assert client.get(SETTING).json()["held"] is None
    as_(client, OPERATOR)
    api = SimpleNamespace(request=lambda method, path: client.request(method, path).json())
    cli.cmd_write_boundary(api, SimpleNamespace(days=7, json=False, format="text"))
    out = capsys.readouterr().out
    assert said in out
    assert ("What is refused now is not written down." in out) is (held == "unreadable")
    assert ("nothing recorded" in out) is (held != "unreadable")


def setting_at(client: TestClient) -> str:
    row = _db(client).query_one(
        "SELECT updated_at FROM global_features WHERE key='agent_write_boundary'"
    )
    return str(row["updated_at"])


def test_the_owner_sees_what_was_refused_since_the_roles_went_on(
    client: TestClient, ticket: str
) -> None:
    stand(client, True, "off")
    with _db(client).write() as conn:
        at = "UPDATE global_features SET updated_at=? WHERE key=?"
        conn.execute(at, (iso_after(-3600), "roles_enforced"))
        conn.execute(at, (iso_after(-60), "agent_write_boundary"))

    def since(roles: object, setting: str) -> str | None:
        with _db(client).write() as conn:
            for key, value in (("roles_enforced", roles), ("agent_write_boundary", setting)):
                conn.execute(
                    "UPDATE global_features SET value=? WHERE key=?", (json.dumps(value), key)
                )
        db = _db(client)
        found = boundary_list.refused(
            db, boundary_list.read(db).now, owner_user_id=PERSON.id,
            path=Path("/nowhere/at/all.db"), recording=True,
        )  # fmt: skip
        return None if found is None else str(found["since"])

    rows = _db(client).query("SELECT key, updated_at FROM global_features")
    at_of = {str(r["key"]): str(r["updated_at"]) for r in rows}
    for setting in ("off", "log", "on"):  # On was saved later: refused since the roles all the same
        assert since(True, setting) == at_of["roles_enforced"]
    assert since("loog", "on") == since(False, "on") == at_of["agent_write_boundary"]
    assert since(False, "off") is None and since("loog", "log") is None
    with _db(client).write() as conn:
        conn.execute(at, (iso_after(-7200), "agent_write_boundary"))  # On from before the roles
    assert since(True, "on") == setting_at(client) < at_of["roles_enforced"] == since(True, "log")
