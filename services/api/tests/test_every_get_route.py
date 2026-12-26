"""Every GET route of the app answers 200 for a signed-in human admin and for a lead (CL-233).

Born of a deploy rolled back: #509 changed the SQL of the event visibility term and `GET /api/activity`
was a 500 on every call. Nothing walked the feed. This walks every GET route of the real app on an
in-memory database that holds one project, one ticket, one comment, one agent and one DM thread, and
fails with the list of the routes that are not 200 (a skip needs a reason, below).

CL-289d: the walks and the stream-page check share ONE app (module scope) because they only READ. A test that uses `readonly` must NEVER write: every one of them ends
with `still_untouched`, which fails when the database's change counter moved since the seed (a GET route, or a test, that wrote). A test that writes uses `client`
(its own app, built per test).
"""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api.main import create_app
from crewhub_loops.api.security import iter_api_routes
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain.agent_validation import agent_home
from crewhub_loops.domain.write_journal import net_changes
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from full_schema import full_schema  # noqa: F401  (a fixture)
from owner_id import OWNER_ID

pytestmark = pytest.mark.usefixtures("full_schema")


def plain_doc(text: str) -> dict[str, object]:
    para = {"type": "paragraph", "content": [{"type": "text", "text": text}]}
    return {"v": 1, "profile": "ticket", "doc": {"type": "doc", "content": [para]}}


# (path, reason): a route that needs something this world cannot have
SKIP: dict[str, str] = {
    "/api/events/stream": "the event stream never ends: its page query is tested below",
    "/api/projects/{slug}/image": "404 while no picture is set (CL-583): tests/test_entity_images.py",
    "/api/agents/{name}/image": "404 while no picture is set (CL-584): tests/test_entity_images.py",
    "/api/projects/by-root": "the owner's terminal login only (403 for a person or an agent): tests/test_project_by_root.py",
}


def _app(tmp: Path) -> FastAPI:
    (tmp / "config").mkdir()
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "uploads",
        config_dir=tmp / "config",
        watchdog_mode="off",
    )
    return create_app(settings)


ADMIN = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
LEAD = Principal(
    id="loop-lead",
    kind="agent",
    display_name="loop-lead",
    via="key",
    agent_role="lead",
    operator=True,
)
POSTMAN = Principal(
    id="postman", kind="agent", display_name="postman", via="key", agent_role="router"
)
CONFIG = Path(__file__).resolve().parents[3] / "config"

# path parameters the seed fills; a route with any other parameter has no row in this world: it
# must not be a 5xx (a 404 is its right answer), and nothing more is asked
PARAMS = {
    "slug": "crewhub-loops",
    "ref": "CL-1",
    "name": "loop-lead",
    "agent": "loop-lead",
}
QUERY = {
    "/api/tickets/lookup": "?keys=CL-1",
    "/api/projects/key-check": "?key=ZZZ",
    "/api/projects/{slug}/lead-impact": "?leadId=loop-lead",
    "/api/activity/context": "?ticket=CL-1",
}
# a path whose parameter is not the common one (path -> name -> value)
PARAM_OF = {
    "/api/features/global/{key}": {"key": "bubbles"},
    "/api/skills/{name}": {"name": "crewhub-lead"},
    "/api/ticket-templates/{name}": {"name": "feature"},  # CL-369: a stored starter template
}
# routes whose honest answer in this world is not 200 (path -> (status for a human admin, why)); a
# 5xx is never an answer, and any other status is a failure
EXPECT: dict[str, tuple[int, str]] = {
    "/api/agents/me/can": (403, "agents only"),
    "/api/agents/me/queue": (403, "agents only"),
    "/api/deliveries/dm-due": (403, "the router agent only"),
    "/api/deliveries/lane-due": (403, "the router agent only"),
    "/api/notifications": (403, "the router agent only"),
    "/api/owner-requests/context/project": (401, "a terminal login's own route (CL-246)"),
    "/api/owner-requests/context/agent": (401, "a terminal login's own route (CL-246)"),
    "/api/owner-requests/context/key-use": (401, "a terminal login's own route (CL-246)"),
    "/api/owner-requests/context/crewhub-lead": (401, "a terminal login's own route (CL-246)"),
    "/api/owner-requests/context/lane-program-dir": (401, "a terminal login's own route (CL-744)"),
    "/api/cli-logins/me": (401, "a terminal login's own route: a session is not a login (CL-246)"),
    "/api/agents/export": (404, "no export generation exists yet"),
    "/api/agents/export/diff": (404, "no export generation exists yet"),
    "/api/agents/cutover/diff": (404, "no export generation exists yet"),
    "/api/ticket-templates/export": (400, "needs ?names= (CL-377 S3)"),
    "/api/desktop/trust-terminal": (400, "needs ?agent= (CL-350); a server is not the desktop app"),
    "/api/desktop/claude-install": (
        404,
        "a server is not the desktop app: not_desktop (CL-248 Q2)",
    ),
    "/api/desktop/assistant": (404, "a server is not the desktop app: not_desktop (CL-350)"),
    "/api/projects/{slug}/deploys/next": (409, "the deploy feature is off"),
    "/api/projects/{slug}/milestones": (409, "the milestones feature is off"),
    "/api/projects/{slug}/milestones/progress": (409, "the milestones feature is off"),
}


def _app_client(tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "uploads",
        config_dir=CONFIG,  # the repo's seed: its users, agents and projects (read once, never written)
        watchdog_mode="off",
    )
    app = create_app(settings)
    with TestClient(app, base_url="http://localhost") as c:
        app.dependency_overrides[current_principal] = lambda: ADMIN
        with app.state.chl.db.write() as conn:  # the database owns the lanes (after the cutover)
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = 'db'",
                (now_iso(),),
            )
        got = c.get("/api/features/global/bubbles").json()["feature"]
        seeds = [
            ("PUT", "/api/features/global/bubbles", {"value": True, "revision": got["revision"]}),
            (
                "POST",
                "/api/tickets",
                {"project": "crewhub-loops", "title": "A ticket", "kind": "task"},
            ),
            ("POST", "/api/tickets/CL-1/comments", {"body": plain_doc("a comment")}),
            (
                "PUT",
                "/api/projects/crewhub-loops/plugins/hello",
                {"enabled": True, "revision": 0},
            ),  # the hello plugin's GET route answers only where it is on
            (
                "PUT",
                "/api/projects/crewhub-loops/plugins/bitbucket",
                {"enabled": True, "revision": 0},
            ),  # the same for the bitbucket plugin's GET routes
            (
                "PUT",
                "/api/projects/crewhub-loops/plugins/git",
                {"enabled": True, "revision": 0},
            ),  # and for the git plugin's GET routes (CL-501 S3)
            (
                "PUT",
                "/api/agents/loop-lead/lane",
                {
                    "session": "acme",
                    "pane": "w1:p1",
                    "kind": "claude",
                    "accountId": 1,
                    "model": "opus",
                    "cwd": agent_home() + "/work",
                },
            ),
            (
                "POST",
                "/api/dm/threads/loop-lead/messages",
                {"body": plain_doc("hello"), "clientId": "c1"},
            ),
        ]
        for method, path, body in seeds:
            r = c.request(method, path, json=body, headers={"origin": settings.public_url})
            assert r.status_code < 300, (method, path, r.status_code, r.text)
        yield c


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    """One app per test: for a test that WRITES."""
    yield from _app_client(tmp_path)


@pytest.fixture(scope="module")
def readonly(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """One app for every test that only READS (the walks): never write through it."""
    tmp = tmp_path_factory.mktemp("readonly")
    with record_in_memory_for_module_app():
        for c in _app_client(tmp):
            assert not list(tmp.rglob("write-boundary.db*"))
            with c.app.state.chl.db.exclusive("test: count the rows changed by the seed") as raw:
                c.app.state.seeded_changes = net_changes(raw)  # type: ignore[attr-defined]
            yield c


def still_untouched(c: TestClient) -> None:
    """The one assertion that fails if a write slipped into the shared app: nothing changed a row since the seed."""
    with c.app.state.chl.db.exclusive("test: count the rows changed since the seed") as raw:
        changed = net_changes(raw)
    assert changed == c.app.state.seeded_changes, (
        "a test or a GET route WROTE through the shared read-only app"
    )  # type: ignore[attr-defined]


def _routes(client: TestClient) -> list[str]:
    app = client.app
    assert isinstance(app, FastAPI)
    return sorted({r.path for r in iter_api_routes(app) if "GET" in (r.methods or ())} - set(SKIP))


# CL-466: the walk of ~150 routes is cut in PARTS (every fourth route of the sorted list), one test per part, so no test is slower than 50 ms; together they walk every route.
PARTS = 4
PART = pytest.mark.parametrize("part", range(PARTS))


def _walk(client: TestClient, part: int, *, strict: bool = True) -> list[str]:
    """`strict` (a human admin): 200, or the answer EXPECT names; otherwise (a lead): no 5xx."""
    bad: list[str] = []
    for path in _routes(client)[part::PARTS]:
        names = re.findall(r"{(\w+)}", path)
        values = {**PARAMS, **PARAM_OF.get(path, {})}
        no_row = path.startswith("/api/milestones/") or not all(n in values for n in names)
        url = path
        for n in names:
            url = url.replace("{" + n + "}", "nope" if no_row else values[n])
        got = client.get(url + QUERY.get(path, ""))
        want = 200 if not no_row else got.status_code
        if path in EXPECT:
            want = EXPECT[path][0]
        if got.status_code >= 500 or (strict and got.status_code != want and not no_row):
            bad.append(f"{got.status_code} {path}: {got.text[:160]}")
    return bad


@PART
def test_every_get_route_answers_200_for_a_human_admin(readonly: TestClient, part: int) -> None:
    assert isinstance(readonly.app, FastAPI)
    readonly.app.dependency_overrides[current_principal] = lambda: ADMIN
    bad = _walk(readonly, part)
    assert not bad, "\n".join(bad)
    still_untouched(readonly)


@PART
def test_every_get_route_answers_200_for_a_lead(readonly: TestClient, part: int) -> None:
    assert isinstance(readonly.app, FastAPI)
    readonly.app.dependency_overrides[current_principal] = lambda: LEAD
    # a lead is refused by the human-only and admin-only routes (403): what it must never get is a 5xx
    bad = _walk(readonly, part, strict=False)
    assert not bad, "\n".join(bad)
    still_untouched(readonly)


def test_the_stream_page_query_runs_for_every_kind_of_viewer(readonly: TestClient) -> None:
    """The stream's page (`_page`/`fetch_events`) is the other caller of `event_visibility_sql`."""
    from crewhub_loops.api.stream import EventFilter, _page, fetch_events

    assert isinstance(readonly.app, FastAPI)
    db = readonly.app.state.chl.db
    viewers = [
        EventFilter(viewer_id=OWNER_ID, operator=True),
        EventFilter(
            viewer_id=OWNER_ID, project="crewhub-loops", for_me=OWNER_ID, notify_for=OWNER_ID
        ),
        EventFilter(viewer_id="loop-lead", operator=True),
        EventFilter(viewer_id="loop-lead", types=("ticket.created", "comment.created")),
        EventFilter(viewer_id="member-c"),
        EventFilter(),
    ]
    for flt in viewers:
        _page(db, 0, flt)
        fetch_events(db, after=0, limit=5, flt=flt)
    seen = {e["type"] for e in _page(db, 0, viewers[0])}
    assert seen, "the seed made no event: the visibility term was not exercised"
    still_untouched(readonly)


@PART
def test_every_get_route_never_fails_for_the_router_agent(readonly: TestClient, part: int) -> None:
    """The postman reads the deliveries, the due checks and the notification lines."""
    assert isinstance(readonly.app, FastAPI)
    readonly.app.dependency_overrides[current_principal] = lambda: POSTMAN
    bad = _walk(readonly, part, strict=False)
    assert not bad, "\n".join(bad)
    still_untouched(readonly)


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at the folder the safe paths are under, which existed for every test before
def test_an_agents_keys_say_which_scope_each_one_has(client: TestClient) -> None:
    """CL-244: the deploy lead had an agent key and an admin key and nothing showed which was which."""
    import secrets

    assert isinstance(client.app, FastAPI)
    with client.app.state.chl.db.write() as conn:  # an admin key belongs to the crewhub lead
        conn.execute("UPDATE agents SET is_crewhub_lead = 1 WHERE principal_id = 'loop-lead'")
    keys = client.app.state.chl.services["auth"].keys
    keys.register("loop-lead", "chl_" + secrets.token_urlsafe(32), scope="agent")
    keys.register("loop-lead", "chl_" + secrets.token_urlsafe(32), scope="admin")
    own = client.get("/api/agents/loop-lead/keys").json()["keys"]
    listed = next(a for a in client.get("/api/agents").json()["agents"] if a["id"] == "loop-lead")
    assert sorted(k["scope"] for k in own) == ["admin", "agent"]
    assert sorted(k["scope"] for k in listed["keys"]) == ["admin", "agent"]


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at the folder the safe paths are under, which existed for every test before
def test_the_crewhub_lead_removes_a_trial_lead_with_its_admin_key(client: TestClient) -> None:
    """Prod, 7/10 (CL-247): `crewhub agent remove` with the admin key got 403 before the route ran:
    DELETE /api/agents/<name> was not in the admin key's route list."""
    import secrets

    assert isinstance(client.app, FastAPI)
    now = now_iso()
    with client.app.state.chl.db.write() as conn:
        conn.execute("UPDATE agents SET is_crewhub_lead = 1 WHERE principal_id = 'loop-lead'")
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('proof', 'agent', 'proof', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('proof', 's', 'lead')"
        )
    key = "chl_" + secrets.token_urlsafe(32)
    client.app.state.chl.services["auth"].keys.register("loop-lead", key, scope="admin")
    client.app.dependency_overrides.pop(current_principal)  # the key itself is the caller now
    r = client.delete("/api/agents/proof", headers={"authorization": f"Bearer {key}"})
    assert r.status_code == 200, r.text
    assert (
        client.app.state.chl.db.query_one("SELECT 1 FROM agents WHERE principal_id = 'proof'")
        is None
    )


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at the folder the safe paths are under, which existed for every test before
def test_the_admin_key_may_ask_who_it_is_and_nothing_else_new(client: TestClient) -> None:
    """CL-268: a person's shell with the crewhub lead's ADMIN key asks `GET /api/auth/me` (`agent start --worker` checks the caller is a lead). It was refused
    before the route ran (outside the admin key scope); exactly that one read is allowed now."""
    import secrets

    assert isinstance(client.app, FastAPI)
    with client.app.state.chl.db.write() as conn:
        conn.execute("UPDATE agents SET is_crewhub_lead = 1 WHERE principal_id = 'loop-lead'")
    key = "chl_" + secrets.token_urlsafe(32)
    client.app.state.chl.services["auth"].keys.register("loop-lead", key, scope="admin")
    client.app.dependency_overrides.pop(current_principal)  # the key itself is the caller now
    auth = {"authorization": f"Bearer {key}"}
    me = client.get("/api/auth/me", headers=auth)
    assert me.status_code == 200, me.text
    principal = me.json()["principal"]
    assert (principal["id"], principal["kind"], principal["role"]) == ("loop-lead", "agent", "lead")
    # what `lead_caller_check` of the CLI asks of this answer: an agent with role lead
    assert principal["kind"] == "agent" and principal["role"] == "lead"
    assert client.get("/api/users", headers=auth).status_code == 403  # a read outside the list
    assert client.patch("/api/auth/me", headers=auth, json={}).status_code == 403
