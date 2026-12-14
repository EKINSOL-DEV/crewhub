"""CL-675: `POST /api/links/{link_id}/refresh` follows the read rule of the link's ticket's project (`auth.builder.sees_project`). A caller
who may not read that project gets the same 404 `not_found` as for a link id that does not exist, before any fetch or cooldown.

Every caller allowed today (a person of any role, a lead's agent key) reads every project, and today's project-limited keys (builder,
reader) are refused 403 by their own table before the route body: so no answer of today changes (the door test of #1373,
`test_real_door_content_rest.py`, stays as it is). No real caller can be hidden today, so the hidden case fakes the rule to say no for the
link's project, through the REAL route; the real case arrives with the next key class limited to some projects. The background refreshes
(a link added, a ticket opened) call the service directly and are never judged. In memory; every value invented."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api.main import create_app
from crewhub_loops.api.routers import links as links_router
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.db.connection import Database
from crewhub_loops.links.service import get_service
from crewhub_loops.settings import Settings
from owner_id import OWNER_ID

CONFIG = Path(__file__).resolve().parents[3] / "config"
OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
PROJECT = "crewhub-loops"


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    tmp = tmp_path_factory.mktemp("links")
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "u",
        socket_path=tmp / "run" / "api.sock",
        config_dir=CONFIG,
        watchdog_mode="off",
    )
    with (
        record_in_memory_for_module_app(),
        TestClient(
            create_app(settings),
            base_url="http://localhost",
            headers={"origin": settings.public_url},
        ) as c,
    ):
        assert isinstance(c.app, FastAPI)
        assert not list(tmp.rglob("write-boundary.db*"))
        c.app.dependency_overrides[current_principal] = lambda: OWNER
        yield c


def db_of(c: TestClient) -> Database:
    return c.app.state.chl.db  # type: ignore[attr-defined,no-any-return]


def a_link(c: TestClient) -> tuple[str, dict[str, Any]]:
    """A ticket-type link between two new tickets (its fetch is a local lookup: no network)."""
    one = c.post("/api/tickets", json={"project": PROJECT, "title": "A", "kind": "task"}).json()[
        "ticket"
    ]
    two = c.post("/api/tickets", json={"project": PROJECT, "title": "B", "kind": "task"}).json()[
        "ticket"
    ]
    made = c.post(f"/api/tickets/{one['key']}/links", json={"type": "ticket", "ref": two["key"]})
    assert made.status_code == 201, made.text
    return str(made.json()["link"]["id"]), one


def snapshot(db: Database) -> dict[str, list[tuple[Any, ...]]]:
    """What a refresh can write: the link's cache, an event (`link.updated`) and an audit row (none today)."""
    return {
        t: sorted(map(tuple, db.query(f"SELECT * FROM {t}")), key=repr)  # noqa: S608 (three literals)
        for t in ("links", "events", "audit_entries")
    }


def hidden(monkeypatch: pytest.MonkeyPatch, db: Database, link_id: str) -> None:
    """The read rule says no for the project of this link's ticket, and yes for every other project."""
    row = db.query_one(
        "SELECT t.project_id FROM links l JOIN tickets t ON t.id = l.ticket_id WHERE l.id = ?",
        (link_id,),
    )
    assert row is not None
    secret = str(row["project_id"])
    monkeypatch.setattr(
        links_router, "sees_project", lambda db, principal, project_id: project_id != secret
    )


def test_a_link_the_caller_may_not_see_answers_exactly_like_a_missing_one(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = db_of(client)
    link_id, _ = a_link(client)
    svc = get_service(client.app.state.chl)  # type: ignore[attr-defined]
    missing = client.post("/api/links/lk_does_not_exist/refresh")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "not_found"

    hidden(monkeypatch, db, link_id)

    async def never(*args: Any, **kw: Any) -> Any:
        raise AssertionError("a hidden link was fetched")

    monkeypatch.setattr(svc, "fetch", never)
    stamp = svc._last_refresh.get(link_id)
    before = snapshot(db)
    answer = client.post(f"/api/links/{link_id}/refresh")
    assert (answer.status_code, answer.json()) == (
        missing.status_code,
        missing.json(),
    )  # status, code, message, detail
    assert answer.content == missing.content
    assert svc._last_refresh.get(link_id) == stamp  # the cooldown stamp is untouched
    assert snapshot(db) == before  # nothing written


def test_a_link_the_caller_may_see_is_refreshed_as_today(client: TestClient) -> None:
    link_id, _ = a_link(client)
    answer = client.post(f"/api/links/{link_id}/refresh")
    assert answer.status_code == 200, answer.text
    assert answer.json()["link"]["title"] == "B" and answer.json()["link"]["fetchedAt"] is not None


def test_a_link_of_an_archived_project_is_refreshed_as_today(client: TestClient) -> None:
    """Today the refresh does not look at the project's archive state: an archived project's link refreshes (200). Unchanged."""
    db = db_of(client)
    link_id, _ = a_link(client)
    with db.write() as conn:
        conn.execute(
            "UPDATE projects SET archived_at = '2026-11-01T00:00:00Z' WHERE slug = ?", (PROJECT,)
        )
    try:
        answer = client.post(f"/api/links/{link_id}/refresh")
        assert answer.status_code == 200, answer.text
    finally:
        with db.write() as conn:
            conn.execute("UPDATE projects SET archived_at = NULL WHERE slug = ?", (PROJECT,))


def test_the_background_refreshes_are_never_judged(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link added and a ticket opened refresh through the service, not the route: they update a link the request rule would hide."""
    db = db_of(client)
    link_id, ticket = a_link(client)
    hidden(monkeypatch, db, link_id)
    svc = get_service(client.app.state.chl)  # type: ignore[attr-defined]

    def unfetched() -> None:
        with db.write() as conn:
            conn.execute(
                "UPDATE links SET fetched_at = NULL, title = NULL WHERE id = ?", (link_id,)
            )

    def fetched() -> bool:
        row = db.query_one("SELECT fetched_at, title FROM links WHERE id = ?", (link_id,))
        return row is not None and row["fetched_at"] is not None and row["title"] == "B"

    unfetched()
    anyio.run(svc.fetch_in_background, link_id)  # the road of a link added
    assert fetched()
    unfetched()
    anyio.run(svc.refresh_stale_in_background, str(ticket["id"]))  # the road of a ticket opened
    assert fetched()
    unfetched()
    assert (
        client.get(f"/api/tickets/{ticket['key']}").status_code == 200
    )  # the read itself schedules it
    assert fetched()
    assert (
        client.post(f"/api/links/{link_id}/refresh").status_code == 404
    )  # while a request is judged


def test_the_membership_rule_stands_in_one_place() -> None:
    """CL-675 (B): `check_builder_read`'s six places (a project query and its parents, a project slug, a ticket, a scheduled run, an
    attachment) and the refresh route ask ONE function, `sees_project`; the member test `in member_projects(...)` is written once.
    Threat model: an honest mistake (a seventh place written by hand), not hostile code."""
    import ast
    import inspect

    from crewhub_loops.auth import builder

    check = ast.parse(inspect.getsource(builder.check_builder_read))
    compares = [
        n
        for n in ast.walk(check)
        if isinstance(n, ast.Compare) and isinstance(n.ops[0], ast.In | ast.NotIn)
    ]
    assert compares == [], [ast.unparse(c) for c in compares]  # no membership test of its own
    calls = [
        n
        for n in ast.walk(check)
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "outside"
    ]
    assert len(calls) == 6, len(calls)
    reads = [
        n
        for n in ast.walk(check)
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "member_projects"
    ]
    assert len(reads) == 1, len(reads)  # ONE snapshot of the request (the outside review on #1406)
    rule = ast.unparse(ast.parse(inspect.getsource(builder.sees_project)))
    assert "return project_id in members" in rule
    assert (
        inspect.getsource(builder).count("project_id in members") == 1
    )  # the membership test, written once
    assert inspect.getsource(links_router).count("sees_project(") == 1


# -- the outside review on #1406 (P1): the gate judges ONE request against ONE snapshot of the member projects ------------------------------------


def _gate_request(db: Database, query: dict[str, list[str]]) -> Any:
    """`GET /api/tickets` as `check_builder_read` reads it (route template, method, query, the app's database)."""
    from types import SimpleNamespace

    return SimpleNamespace(
        method="GET",
        scope={"route": SimpleNamespace(path="/api/tickets")},
        headers={},
        query_params=SimpleNamespace(getlist=lambda k: list(query.get(k, []))),
        path_params={},
        app=SimpleNamespace(state=SimpleNamespace(chl=SimpleNamespace(db=db))),
        state=SimpleNamespace(),
    )


def _project_id(db: Database, slug: str) -> str:
    row = db.query_one("SELECT id FROM projects WHERE slug = ?", (slug,))
    assert row is not None
    return str(row["id"])


@pytest.mark.parametrize("reader", [False, True], ids=["builder key", "reader key"])
def test_the_gate_reads_the_member_projects_once_per_request(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, reader: bool
) -> None:
    from crewhub_loops.auth import builder

    db = db_of(client)
    parents = [a_link(client)[1]["key"] for _ in range(3)]  # three tickets of the member project
    alpha = _project_id(db, PROJECT)
    calls: list[str] = []

    def counted(_db: Any, principal_id: str) -> set[str]:
        calls.append(principal_id)
        return {alpha}

    monkeypatch.setattr(builder, "member_projects", counted)
    builder.check_builder_read(
        _gate_request(db, {"project": [PROJECT], "parent": parents}), "bld", reader=reader
    )
    assert calls == ["bld"]  # one read for the project and its three parents


@pytest.mark.parametrize("reader", [False, True], ids=["builder key", "reader key"])
def test_a_membership_change_during_the_request_does_not_change_the_answer(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, reader: bool
) -> None:
    """The outside review's request: `GET /api/tickets?project=alpha&parent=BETA-1`, the key a member of alpha only, and beta granted by another request
    between the checks. As on main, the snapshot taken first rules: the parent of beta is 404 `Ticket not found`."""
    from crewhub_loops.api.errors import ApiError
    from crewhub_loops.auth import builder

    db = db_of(client)
    alpha, beta = _project_id(db, PROJECT), _project_id(db, "acme-ops")
    other = client.post("/api/tickets", json={"project": "acme-ops", "title": "B", "kind": "task"})
    assert other.status_code == 201, other.text
    answers = iter([{alpha}, {alpha, beta}])  # a second read would see the grant
    monkeypatch.setattr(builder, "member_projects", lambda _db, _id: next(answers))
    query = {"project": [PROJECT], "parent": [other.json()["ticket"]["key"]]}
    with pytest.raises(ApiError) as refused:
        builder.check_builder_read(_gate_request(db, query), "bld", reader=reader)
    assert (refused.value.status, refused.value.code, refused.value.message) == (
        404,
        "not_found",
        "Ticket not found",
    )
