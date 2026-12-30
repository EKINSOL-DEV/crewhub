"""CL-536 slice 6 (design note 6a, proof item 8): the desktop-style routes on a SERVICE install, as ONE parametrised test over the table of `service_profile.TABLE`
itself: every row, every method of the row, every kind of caller, on the main listener, and the rows the table closes on the SHARING listener. In memory: the app is
`create_app` with an in-memory database; the callers are principals set on the dependency (the sign-in itself has its own tests); the sharing listener is told
apart by the port the request came in on (8001 = main + 1), as in production, never by the Host header.

Also here: the profile is its own setting (the app's owner flag switches nothing on), a path that is in no row is absent, the one-time setup code route answers only
on the unix socket, and the first account becomes the owner (no flag of the app needed)."""

import asyncio
import re
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops import service_profile as sp
from crewhub_loops.api import security
from crewhub_loops.api.main import create_app
from crewhub_loops.api.routers import desktop_assistant
from crewhub_loops.api.security import iter_api_routes
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain import claude_install, desktop_trust
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID

GENERIC = Path(__file__).resolve().parents[3] / "config" / "generic"
NAME = "box.tail1234.ts.net"
APP_FLAG = next(
    name for name in Settings.model_fields if name.startswith("owner_from_")
)  # the Mac app's owner flag (see test_service_profile_domain)
ORIGIN = {"origin": "http://127.0.0.1:8000"}
OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
OTHER = Principal(id="bob", kind="user", display_name="Bob", via="session", role="admin")
AGENT = Principal(id="builder", kind="agent", display_name="builder", via="key", agent_role="lead")
ADMIN_KEY = Principal(
    id="crewhub-lead",
    kind="agent",
    display_name="lead",
    via="key",
    agent_role="lead",
    key_scope="admin",
)
DIGEST = "0" * 64
LEAD_FIELDS = {
    "projectName": "Demo",
    "projectKey": "DM",
    "projectSlug": "demo",
    "leadName": "loop-lead",
    "kind": "claude",
    "model": "opus",
    "folder": "/tmp/demo",
    "session": "default",
}
BODIES = {
    "command-replace": {"fingerprint": f"{DIGEST}:1:1:1"},
    "assistant-setup": {
        "kind": "codex",
        "model": "gpt-5",
        "effort": "medium",
        "planDigest": DIGEST,
    },
    "trust-terminal": {"agent": "trust-lead", "digest": DIGEST},
    "claude-install": {"digest": DIGEST},
    "claude-install-retry": {},
    "lead-plan": LEAD_FIELDS,
    "lead": {**LEAD_FIELDS, "planDigest": DIGEST},
    "sharing": {"host": None},
    "proof": {},
}


@pytest.fixture(scope="module", params=["linux", "darwin"])
def service_platform(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture(scope="module")
def app_client(
    tmp_path_factory: pytest.TempPathFactory, service_platform: str
) -> Iterator[TestClient]:
    tmp = tmp_path_factory.mktemp("service")
    with pytest.MonkeyPatch.context() as patch:
        # Exercise both service profiles without changing the host interpreter's platform.
        system = SimpleNamespace(platform=service_platform)
        patch.setattr(security, "sys", system)
        patch.setattr(desktop_assistant, "sys", system)
        patch.setattr(desktop_trust, "PLATFORM", service_platform)
        env = claude_install.Env(system=service_platform, machine="arm64", home=tmp)
        patch.setattr(claude_install, "Env", lambda: env)
        patch.setattr(claude_install, "PROGRAM_DIRS", ("~/.local/bin",))
        patch.setenv("CHL_AGENT_HOME", str(tmp))
        patch.setenv("HOME", str(tmp))
        settings = Settings(
            state_dir=tmp / "xs" / "state",
            db_path=Path(":memory:"),
            uploads_dir=tmp / "xs" / "uploads",
            socket_path=tmp / "xs" / "run" / "api.sock",
            config_dir=GENERIC,
            watchdog_mode="off",
            owner_user_id=OWNER_ID,
            service_profile=True,
            service_dir=tmp / "xd",
            jobs_status_file=tmp / "xs" / "run" / "jobs-status.json",
            allowed_hosts=["127.0.0.1", "localhost"],
            allowed_origins=["http://127.0.0.1:8000"],
            port=8000,
        )
        with (
            record_in_memory_for_module_app(),
            TestClient(create_app(settings), base_url="http://127.0.0.1:8000") as client,
        ):
            assert not list(settings.state_dir.rglob("write-boundary.db*"))
            db = client.app.state.chl.db  # type: ignore[attr-defined]
            with db.write() as conn:
                conn.execute(
                    f"INSERT OR IGNORE INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'Owner', ?)",
                    (now_iso(),),
                )
                conn.execute(
                    f"INSERT OR IGNORE INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
                    (now_iso(),),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO principals (id, kind, display_name, created_at) VALUES ('bob', 'user', 'Bob', ?)",
                    (now_iso(),),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO users (principal_id, role, updated_at) VALUES ('bob', 'admin', ?)",
                    (now_iso(),),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES ('setup_state', 'closed', ?)",
                    (now_iso(),),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES ('desktop_share_host', ?, ?)",
                    (NAME, now_iso()),
                )
                # A real lane without a trust request reaches the handler but never opens Terminal.
                conn.execute(
                    "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('trust-lead', 'agent', 'Trust', ?)",
                    (now_iso(),),
                )
                conn.execute(
                    "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('trust-lead', 'work', 'lead')"
                )
                conn.execute(
                    "INSERT INTO agent_lanes (id, agent_id, session, name, kind, cwd) VALUES ('la_trust', 'trust-lead', 'work', 'trust-lead', 'claude', ?)",
                    (str(tmp / "trust"),),
                )
            yield client


def as_caller(client: TestClient, who: Principal | None) -> None:
    overrides = client.app.dependency_overrides  # type: ignore[attr-defined]
    if who is None:
        overrides.pop(current_principal, None)
    else:
        overrides[current_principal] = lambda: who


def sharing_listener(client: TestClient) -> TestClient:
    """The listener of port 8001 with the owner's tailnet name in force (an earlier row may have switched it off: the PUT with null)."""
    db = client.app.state.chl.db  # type: ignore[attr-defined]
    with db.write() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES ('desktop_share_host', ?, ?)",
            (NAME, now_iso()),
        )
    return TestClient(client.app, base_url="http://127.0.0.1:8001")


def send(client: TestClient, row: sp.Row, method: str, headers: dict[str, str]):  # noqa: ANN201
    path = row.pattern.pattern
    if method == "GET":
        if row.name == "trust-terminal":
            return client.get(path, params={"agent": BODIES[row.name]["agent"]}, headers=headers)
        return client.get(path, headers=headers)
    return client.request(method, path, headers=headers, json=BODIES[row.name])


CASES = [(row, method) for row in sp.TABLE for method in sorted(row.methods)]
IDS = [f"{row.name}-{method}" for row, method in CASES]
CALLERS = ("anonymous", "agent-key", "admin-key", "other-admin-session", "owner-no-origin", "owner")


def expectation(
    row: sp.Row, method: str, caller: str, system: str
) -> tuple[int | None, str | None]:
    """(status, error code) the table promises, or (None, None) = the handler is reached (anything but a refusal of the table or of the sign-in)."""
    if row.kind == "absent":
        return 404, "not_found"
    if row.kind == "darwin" and system != "darwin":
        return 404, "not_supported"
    if caller == "anonymous":
        return 401, None
    if caller in ("agent-key", "admin-key"):
        return 403, None  # an agent key or an admin key is never accepted (the NEVER_ACTIONS rule)
    if row.who == "admin-session":
        return None, None  # any signed-in admin session may read the jobs
    if caller == "other-admin-session":
        return 403, "owner_only"
    if caller == "owner-no-origin" and method != "GET":
        return 403, "origin_forbidden"
    if row.name == "trust-terminal":
        return 409, "not_untrusted"
    return None, None


def principal_of(caller: str) -> Principal | None:
    return {
        "anonymous": None,
        "agent-key": AGENT,
        "admin-key": ADMIN_KEY,
        "other-admin-session": OTHER,
    }.get(caller, OWNER)


def check(response, expected: tuple[int | None, str | None], where: str) -> None:  # noqa: ANN001
    status, code = expected
    if status is None:
        assert response.status_code not in (401, 403, 404) and response.status_code < 500, (
            where,
            response.status_code,
            response.text[:200],
        )
        return
    assert response.status_code == status, (where, response.status_code, response.text[:200])
    if code is not None:
        assert response.json()["error"]["code"] == code, (where, response.text[:200])


def test_only_the_local_owner_gets_the_service_doctor_command(
    app_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "command-home"
    wrapper = home / ".local/bin/crewhub"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text("foreign command")
    monkeypatch.setenv("HOME", str(home))
    for key in ("CREWHUB_LOOPBACK_PORT", "CREWHUB_SOCKET", "CREWHUB_SECRETS_DIR"):
        monkeypatch.setenv(key, "unrelated-setting")
    xd = app_client.app.state.chl.settings.service_dir  # type: ignore[attr-defined]
    as_caller(app_client, OWNER)
    result = app_client.get("/api/desktop/command")
    assert result.status_code == 200 and result.json()["state"] == "foreign"
    line = result.json()["line"]
    assert "unrelated-setting" not in line and "CREWHUB_LOOPBACK_PORT=" in line
    assert f"{home}/.local/state/crewhub-loops/run/api.sock" in line
    assert f"{home}/.config/crewhub-loops/secrets" in line
    assert f"{xd}/current/clients/crewhub.py" in line and line.endswith("doctor --report")
    remote = sharing_listener(app_client).get("/api/desktop/command", headers={"host": NAME})
    as_caller(app_client, OTHER)
    other = app_client.get("/api/desktop/command")
    as_caller(app_client, None)
    assert (remote.status_code, other.status_code) == (404, 403)
    for denied in (remote, other):
        assert str(home) not in denied.text and str(xd) not in denied.text


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
@pytest.mark.parametrize("caller", CALLERS)
@pytest.mark.parametrize(("row", "method"), CASES, ids=IDS)
def test_the_main_listener_follows_the_table_for_every_kind_of_caller(
    app_client: TestClient, row: sp.Row, method: str, caller: str, service_platform: str
) -> None:
    as_caller(app_client, principal_of(caller))
    headers = ORIGIN if caller != "owner-no-origin" else {}
    check(
        send(app_client, row, method, headers),
        expectation(row, method, caller, service_platform),
        f"{row.name} {method} {caller}",
    )


@pytest.mark.parametrize(("row", "method"), CASES, ids=IDS)
def test_the_sharing_listener_closes_exactly_the_local_rows(
    app_client: TestClient, row: sp.Row, method: str, service_platform: str
) -> None:
    """The listener is told by the socket the request came in on (port 8001), with the owner's tailnet name as the Host: a local row is 404 `not_found` before any
    sign-in is asked, the one remote row (the jobs, read only) goes on to the sign-in."""
    as_caller(app_client, None)
    got = send(
        sharing_listener(app_client), row, method, {"host": NAME, "origin": f"https://{NAME}"}
    )
    if row.local:
        assert (got.status_code, got.json()["error"]["code"]) == (404, "not_found"), (
            row.name,
            got.text[:200],
        )
    else:
        check(
            got,
            expectation(row, method, "anonymous", service_platform),
            f"{row.name} on the sharing listener",
        )
    as_caller(
        app_client, OWNER
    )  # the owner's session, from the tailnet: still nothing of a local row
    got = send(
        sharing_listener(app_client), row, method, {"host": NAME, "origin": f"https://{NAME}"}
    )
    if row.local:
        assert got.status_code == 404, (row.name, got.text[:200])
    else:
        assert got.status_code == 200, (row.name, got.text[:200])


@pytest.mark.parametrize(("row", "method"), CASES, ids=IDS)
def test_a_foreign_host_or_a_wrong_origin_is_refused_for_every_row(
    app_client: TestClient, row: sp.Row, method: str
) -> None:
    as_caller(app_client, OWNER)
    for headers in (
        {"host": "evil.example", **ORIGIN},
        {"host": "127.0.0.1:8000", "origin": "http://evil.example"},
        {"host": NAME},
    ):
        got = send(app_client, row, method, headers)
        assert got.status_code == 403 and got.json()["error"]["code"] == "origin_forbidden", (
            row.name,
            headers,
            got.text[:200],
        )


def test_a_path_in_no_row_is_absent_and_the_darwin_rows_depend_on_the_system() -> None:
    for path in (
        "/api/desktop/anything",
        "/api/desktop/",
        "/api/desktop/jobs/x",
        "/API/Desktop/Trust-Terminal/",
    ):
        expected = sp.decide(path, "GET", "linux")
        assert expected is not None and expected[0] == 404, path
    assert sp.decide("/api/desktop/trust-terminal", "GET", "linux") == (404, *sp.NOT_SUPPORTED)
    assert sp.decide("/api/desktop/claude-install/retry", "POST", "linux") == (
        404,
        *sp.NOT_SUPPORTED,
    )
    assert (
        sp.decide("/api/desktop/trust-terminal", "GET", "darwin") is None
    )  # macOS keeps them (slice 7 proves them)
    assert sp.decide("/api/desktop/proof", "POST", "darwin") == (404, *sp.NOT_FOUND)
    assert sp.decide("/api/tickets", "GET", "linux") is None, "only /api/desktop/* is judged here"
    assert sp.closed_on_sharing("/api/service/setup-code") and sp.closed_on_sharing(
        "/api/setup/admin"
    )
    assert not sp.closed_on_sharing("/api/health") and not sp.closed_on_sharing("/api/desktop/jobs")


def test_the_table_covers_every_desktop_route_the_application_has(app_client: TestClient) -> None:
    """A route added under /api/desktop/ without a row would be reachable on a service only by being forgotten: the table must name every mounted one."""
    mounted = {
        (method, route.path)
        for route in iter_api_routes(app_client.app)  # type: ignore[arg-type]
        for method in route.methods
        if route.path.startswith("/api/desktop")
        and method in ("GET", "POST", "PUT", "PATCH", "DELETE")
    }
    assert len(mounted) >= 10, mounted
    named = {(method, row.pattern.pattern) for row in sp.TABLE for method in row.methods}
    missing = {item for item in mounted if item not in named and item[1] != "/api/desktop/proof"}
    assert not missing, missing


def test_the_profile_is_its_own_setting_and_the_apps_owner_flag_switches_nothing_on(
    tmp_path: Path,
) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("CHL_AGENT_HOME", str(tmp_path))
        for flags, closed in (
            ({APP_FLAG: True}, False),
            ({"service_profile": True}, True),
        ):
            settings = Settings(
                config_dir=GENERIC,
                state_dir=tmp_path / "state",
                db_path=Path(":memory:"),
                watchdog_mode="off",
                **flags,
            )
            assert settings.owner_chosen_at_setup is True
            app = create_app(settings)
            names = {route.path for route in iter_api_routes(app)}
            assert ("/api/service/setup-code" in names) is closed, flags
        plain = Settings(
            config_dir=GENERIC,
            state_dir=tmp_path / "state",
            db_path=Path(":memory:"),
            watchdog_mode="off",
        )
        assert plain.owner_chosen_at_setup is False and plain.service_profile is False


def unix_scope(path: str, *, server: tuple[str, int | None]) -> dict:  # type: ignore[type-arg]
    return {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "path": path, "raw_path": path.encode(), "query_string": b"",
        "headers": [(b"host", b"localhost"), (b"content-length", b"0")], "client": None, "server": server, "scheme": "http", "root_path": "",
    }  # fmt: skip


def call_asgi(app, scope: dict) -> tuple[int, bytes]:  # noqa: ANN001, type-arg
    sent: list[dict] = []  # type: ignore[type-arg]

    async def receive() -> dict:  # type: ignore[type-arg]
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send_(message: dict) -> None:  # type: ignore[type-arg]
        sent.append(message)

    asyncio.run(app(scope, receive, send_))
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    return status, b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")


def test_the_setup_code_route_answers_on_the_unix_socket_only(
    app_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """A request that did not arrive on the unix socket (its server address has a port) is a 404 as if there were no such route: the TCP listener, the sharing
    listener and a browser never get a code. On the socket (no port), while setup is open, the answer is the model of `contracts/service.py`."""
    as_caller(app_client, None)
    caplog.set_level("DEBUG")
    sharing_listener(app_client)
    for url, headers in (("http://127.0.0.1:8000", {}), ("http://127.0.0.1:8001", {"host": NAME})):
        got = TestClient(app_client.app, base_url=url).post(
            "/api/service/setup-code", headers=headers
        )
        assert got.status_code == 404, (url, got.text[:200])
    # setup is CLOSED in this fixture: the socket gets the fixed 409, and no code
    status, body = call_asgi(
        app_client.app, unix_scope("/api/service/setup-code", server=("/x/api.sock", None))
    )
    assert status == 409 and b"setup_done" in body and b"chs_" not in body
    # setup OPEN: a code, once, in the model's JSON
    db = app_client.app.state.chl.db  # type: ignore[attr-defined]
    with db.write() as conn:
        cursor = conn.execute("SELECT * FROM users")  # whole rows, every column
        user_columns = [d[0] for d in cursor.description]
        kept_users = [tuple(r) for r in cursor.fetchall()]
        conn.execute("DELETE FROM users")
        conn.execute("UPDATE meta SET value = 'open' WHERE key = 'setup_state'")
    try:
        status, body = call_asgi(
            app_client.app, unix_scope("/api/service/setup-code", server=("/x/api.sock", None))
        )
        assert status == 200 and re.search(rb'"code":"chs_[A-Za-z0-9_-]{43}"', body)
        assert "chs_" not in caplog.text, "the code is not in a log"
        tcp_status, tcp_body = call_asgi(
            app_client.app, unix_scope("/api/service/setup-code", server=("127.0.0.1", 8000))
        )
        assert tcp_status == 404 and b"chs_" not in tcp_body
    finally:
        with db.write() as conn:
            conn.executemany(  # every account the test removed comes back as it was, all columns
                f"INSERT OR REPLACE INTO users ({', '.join(user_columns)}) VALUES ({', '.join('?' * len(user_columns))})",  # noqa: S608 - the table's own column names
                kept_users,
            )
            conn.execute("UPDATE meta SET value = 'closed' WHERE key = 'setup_state'")


class FakeSharing:
    """Stands in for the real second listener: records what the route asked for (the real one has its own tests)."""

    port = 8001

    def __init__(self) -> None:
        self.calls: list[bool] = []
        self.listening = False

    async def reconcile(self, want) -> None:  # noqa: ANN001
        self.calls.append(bool(want()))
        self.listening = self.calls[-1]


def test_enabling_sharing_meets_the_ports_guard_before_anything_is_stored_or_bound(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Design note 2/6a: `PUT /api/desktop/sharing` runs the same guard as the install (the policy for BOTH ports, the Tailscale Serve mapping) and answers 409
    with the reason before the name is stored or the listener is touched; switching sharing OFF never asks the guard."""
    fake = FakeSharing()
    app_client.app.state.sharing = fake  # type: ignore[attr-defined]
    db = app_client.app.state.chl.db  # type: ignore[attr-defined]
    # CL-631: the owner's name is stored HERE, not left over from an earlier row (an earlier "off" PUT clears it)
    sharing_listener(app_client)
    as_caller(app_client, OWNER)
    other = "other.tail1234.ts.net"
    monkeypatch.setattr(
        sp,
        "sharing_problems",
        lambda _settings: ["port 8001 is used by an existing Tailscale Serve mapping"],
    )
    got = app_client.put("/api/desktop/sharing", json={"host": other}, headers=ORIGIN)
    assert got.status_code == 409 and "Tailscale Serve" in got.json()["error"]["message"]
    assert fake.calls == [], "nothing was bound or reconciled"
    stored = db.query_one("SELECT value FROM meta WHERE key = 'desktop_share_host'")
    assert stored is not None and stored["value"] == NAME, "nothing was stored"
    off = app_client.put("/api/desktop/sharing", json={"host": None}, headers=ORIGIN)
    assert off.status_code == 200 and fake.calls == [False], "off is never refused by the guard"
    monkeypatch.setattr(sp, "sharing_problems", lambda _settings: [])
    on = app_client.put("/api/desktop/sharing", json={"host": other}, headers=ORIGIN)
    assert on.status_code == 200 and fake.calls == [False, True]
    sharing_listener(app_client)  # the name of the other tests again


def test_the_real_guard_is_found_in_the_installed_release_not_from_the_servers_own_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The venv of a release holds the server NON-editable (site-packages), so the release's `clients/` is nowhere near this module's file. The folder comes from the setting the
    launcher fills with the release it proved; the guard refuses the forbidden ports from there, and a folder that is not named or a guard that others can write fails closed."""
    release = tmp_path / "xd" / "releases" / "v1"
    (release / "clients").mkdir(parents=True)
    guard = release / "clients" / "service_ports.py"
    guard.write_bytes(
        (Path(__file__).resolve().parents[3] / "clients" / "service_ports.py").read_bytes()
    )
    guard.chmod(0o644)
    site = tmp_path / "xd" / "releases" / "v1" / ".venv" / "lib" / "python3.13" / "site-packages"
    monkeypatch.setattr(
        sp, "__file__", str(site / "crewhub_loops" / "service_profile.py")
    )  # the non-editable layout
    assert not (Path(sp.__file__).resolve().parents[4] / "clients" / "service_ports.py").exists()
    forbidden = Settings(
        config_dir=GENERIC, service_profile=True, port=8090, service_release_dir=release
    )  # main + 1 is 8091: prod's port
    assert any("8091" in problem for problem in sp.sharing_problems(forbidden))
    unnamed = Settings(config_dir=GENERIC, service_profile=True, port=8090)
    assert sp.sharing_problems(unnamed) != [], "no release named: refused"
    guard.chmod(0o666)  # writable by others
    assert sp.sharing_problems(forbidden) != [] and not any(
        "8091" in p for p in sp.sharing_problems(forbidden)
    ), "refused as unreadable, not judged"
    guard.chmod(0o644)
    ok = Settings(config_dir=GENERIC, service_profile=True, port=8420, service_release_dir=release)
    assert sp.sharing_problems(ok, load=lambda _s: (_ for _ in ()).throw(OSError("gone"))) != [], (
        "a guard that cannot answer refuses"
    )


def test_the_assistant_answer_tells_the_page_whether_the_trust_button_exists(
    app_client: TestClient,
    service_platform: str,
) -> None:
    """Linux/WSL have no trust-terminal route (it opens macOS Terminal): the page shows the folder-trust step as a command to copy, and it learns that from this
    one boolean of the assistant's own answer."""
    as_caller(app_client, OWNER)
    got = app_client.get("/api/desktop/assistant")
    assert got.status_code == 200 and got.json()["trustTerminal"] is (service_platform == "darwin")
