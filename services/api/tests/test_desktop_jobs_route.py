"""CL-297 S8: GET /api/desktop/jobs answers fixed words only, from the supervisor's jobs-status.json, and refuses what is not that file."""

import json
import os
import stat
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import record_in_memory_for_module_app
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.domain import desktop_jobs
from owner_id import OWNER_ID

ADMIN = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
LEAD = Principal(
    id="loop-lead",
    kind="agent",
    display_name="loop-lead",
    via="key",
    agent_role="lead",
    operator=True,
)
SECRET = "chl_" + "A" * 43


def status(**over: dict) -> dict:
    base = {
        "host-watch": {
            "state": "running",
            "word": "",
            "pid": 4242,
            "since": 1_760_000_000,
            "restarts": 2,
            "last_exit": 1,
        },
        "postman-watch": {
            "state": "waiting",
            "word": "its key or the lead is not there yet",
            "pid": None,
            "since": None,
            "restarts": 0,
            "last_exit": None,
        },
        "team-probe": {
            "state": "stopped",
            "word": "5 failures in 5 minutes: see the log (is herdr running?)",
            "pid": None,
            "since": None,
            "restarts": 4,
            "last_exit": 1,
        },
    }
    base.update(over)
    return base


def write(tmp: Path, content: dict | str, mode: int = 0o600) -> Path:
    path = tmp / "jobs-status.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    path.chmod(mode)
    return path


def test_the_file_becomes_fixed_words_and_nothing_else(tmp_path) -> None:
    data = status(
        **{
            "team-probe": {
                "state": "backoff",
                "word": f"failed: restart in 4 s {SECRET} /Users/x/.ssh",
                "pid": 7,
                "since": 1_760_000_100,
                "restarts": 1,
                "last_exit": 1,
            }
        }
    )
    data["extra-job"] = {"state": "running"}
    out = desktop_jobs.jobs_view(write(tmp_path, data))
    assert out.file == "ok" and [j.name for j in out.jobs] == [
        "host-watch",
        "postman-watch",
        "team-probe",
    ]
    host, postman, probe = out.jobs
    assert (host.state, host.reason, host.restarts, host.last_exit) == ("running", None, 2, 1)
    assert host.since == 1_760_000_000  # the epoch integer, not a formatted date
    assert (postman.state, postman.reason, postman.since) == (
        "waiting",
        "waiting_for_key_or_lead",
        None,
    )
    assert (
        probe.reason == "unknown"
    )  # a sentence with anything extra in it is never passed on, not even its parts
    text = out.model_dump_json(by_alias=True)
    assert (
        SECRET not in text
        and "4242" not in text
        and "/Users" not in text
        and "pid" not in text
        and "extra-job" not in text
    )


def test_every_sentence_the_supervisor_writes_has_a_code(tmp_path) -> None:
    words = {
        ("backoff", "failed to start: restart in 1 s"): "restarting",
        ("backoff", "ended by itself: restart in 60 s"): "restarting",
        ("stopped", "5 failures in 5 minutes: see the log"): "too_many_failures",
        (
            "stopped",
            "5 failures in 5 minutes: see the log (is herdr running?)",
        ): "too_many_failures_herdr",
        ("stopped", "app is quitting"): "app_quitting",
        ("needs attention", "its key is not accepted"): "key_not_accepted",
        (
            "needs attention",
            "could not tell safely whether an old launchd agent exists",
        ): "old_agent_unclear",
        ("old agent present", "remove the old launchd agent, then start again"): "old_agent",
    }
    for (state, word), code in words.items():
        out = desktop_jobs.jobs_view(
            write(tmp_path, status(**{"host-watch": {"state": state, "word": word}}))
        )
        assert out.jobs[0].reason == code, (state, word)
    out = desktop_jobs.jobs_view(
        write(tmp_path, status(**{"host-watch": {"state": "exploding", "word": "x"}}))
    )
    assert out.jobs[0].state == "unknown" and out.jobs[0].reason == "unknown"
    for state in (
        "finished",
        "waiting",
        "stopped",
        "backoff",
    ):  # a non-running state with a sentence nobody knows: still a line of text
        out = desktop_jobs.jobs_view(
            write(tmp_path, status(**{"host-watch": {"state": state, "word": "a new sentence"}}))
        )
        assert out.jobs[0].reason == "unknown", state
    out = desktop_jobs.jobs_view(
        write(tmp_path, status(**{"host-watch": {"state": "running", "word": "x"}}))
    )
    assert out.jobs[0].reason is None  # a running job has nothing to explain


def test_a_missing_odd_linked_or_oversized_file_is_never_an_error_or_an_echo(tmp_path) -> None:
    assert desktop_jobs.jobs_view(Path()).file == "not_desktop"
    assert desktop_jobs.jobs_view(tmp_path / "jobs-status.json").file == "missing"
    deep = (
        "[" * 2000 + "]" * 2000
    )  # valid JSON, under 64 KiB, nested past the parser's recursion limit
    for content in (
        deep,
        '{"a":' * 2000 + "1" + "}" * 2000,
        "not json",
        "[1,2]",
        "{}",
        json.dumps({"host-watch": "running"}),
        "x" * 70000,
    ):
        assert desktop_jobs.jobs_view(write(tmp_path, content)).file == "unreadable"
    real = write(tmp_path, status())
    link = tmp_path / "link.json"
    link.symlink_to(real)
    assert desktop_jobs.jobs_view(link).file == "unreadable"  # a link is not followed
    twin = tmp_path / "twin.json"
    os.link(real, twin)
    assert (
        desktop_jobs.jobs_view(twin).file == "unreadable"
    )  # a file with another name elsewhere is not the supervisor's
    os.unlink(twin)
    fifo = tmp_path / "fifo.json"
    os.mkfifo(fifo)
    assert desktop_jobs.jobs_view(fifo).file == "unreadable"  # and a FIFO cannot hang the route


def test_the_route_is_for_the_admin_and_names_no_file(tmp_path) -> None:
    """Only this router on a bare app (no database, no seed: the full app's own guards are walked by test_every_get_route)."""
    from types import SimpleNamespace

    from fastapi import FastAPI

    from crewhub_loops.api.errors import install_error_handlers
    from crewhub_loops.api.routers.desktop import router
    from crewhub_loops.api.state import get_state

    path = write(tmp_path, status())
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(router)
    app.dependency_overrides[get_state] = lambda: SimpleNamespace(
        settings=SimpleNamespace(
            jobs_status_file=path, desktop_updater="unknown", service_profile=False
        )
    )
    client = TestClient(app, base_url="http://localhost")
    app.dependency_overrides[current_principal] = lambda: LEAD
    assert client.get("/api/desktop/jobs").status_code == 403
    app.dependency_overrides[current_principal] = lambda: ADMIN
    reply = client.get("/api/desktop/jobs")
    assert reply.status_code == 200
    body = reply.json()
    assert body["file"] == "ok" and body["v"] == 1
    assert set(body["jobs"][0]) == {"name", "state", "reason", "since", "restarts", "lastExit"}
    assert str(tmp_path) not in reply.text and "4242" not in reply.text


def test_only_the_desktop_apis_me_says_so(tmp_path, monkeypatch) -> None:
    """The web shows the menu entry from this field, so there is no poll: GET /api/auth/me carries `desktop: true` only where the setting is
    set, and the key is absent everywhere else (nothing changes on any other install)."""
    from types import SimpleNamespace

    from crewhub_loops.api.routers import auth as auth_router

    monkeypatch.setattr(auth_router.activity_seen, "get_seen", lambda _db, _id: 0)
    monkeypatch.setattr(auth_router, "_owner", lambda _state, _id: True)

    def me(setting: Path) -> dict:
        state = SimpleNamespace(
            db=None, settings=SimpleNamespace(default_theme="system", jobs_status_file=setting)
        )
        return auth_router.me(ADMIN, state)  # type: ignore[arg-type]

    assert "desktop" not in me(Path())
    assert me(tmp_path / "jobs-status.json")["desktop"] is True


def test_the_route_carries_the_shells_fact_about_an_update_key_as_one_fixed_word(tmp_path) -> None:
    """CL-297 S9c: `updater` is "on", "off" or "unknown" (the sidecar's --updater, via Settings.desktop_updater); nothing else is added to the answer, and an API that
    is not the desktop app's says "unknown" next to `not_desktop`."""
    from types import SimpleNamespace

    from fastapi import FastAPI

    from crewhub_loops.api.errors import install_error_handlers
    from crewhub_loops.api.routers.desktop import router
    from crewhub_loops.api.state import get_state

    def ask(jobs_file: Path, updater: str) -> dict:
        app = FastAPI()
        install_error_handlers(app)
        app.include_router(router)
        app.dependency_overrides[get_state] = lambda: SimpleNamespace(
            settings=SimpleNamespace(
                jobs_status_file=jobs_file, desktop_updater=updater, service_profile=False
            )
        )
        app.dependency_overrides[current_principal] = lambda: ADMIN
        reply = TestClient(app, base_url="http://localhost").get("/api/desktop/jobs")
        assert reply.status_code == 200
        return reply.json()

    path = write(tmp_path, status())
    for word in ("on", "off", "unknown"):
        body = ask(path, word)
        assert body["updater"] == word and body["file"] == "ok"
        assert set(body) == {"v", "file", "jobs", "updater"}
    body = ask(Path(), "unknown")  # not the desktop app's API
    assert body["file"] == "not_desktop" and body["updater"] == "unknown" and body["jobs"] == []
    missing = ask(
        tmp_path / "jobs-status.json.absent", "off"
    )  # the supervisor has not written yet: the word is still said
    assert missing["file"] == "missing" and missing["updater"] == "off"


def test_the_updater_setting_is_one_of_three_words_and_unknown_when_not_told(monkeypatch) -> None:
    import pytest
    from pydantic import ValidationError

    from crewhub_loops.settings import Settings

    monkeypatch.delenv("CHL_DESKTOP_UPDATER", raising=False)
    assert Settings().desktop_updater == "unknown"
    monkeypatch.setenv("CHL_DESKTOP_UPDATER", "off")
    assert Settings().desktop_updater == "off"
    monkeypatch.setenv("CHL_DESKTOP_UPDATER", "maybe")
    with pytest.raises(ValidationError):
        Settings()


# -- CL-350 S1 (CL-398): 'Start my assistant' ------------------------------------------------------------------------------------------------------------------------------------------

GENERIC = Path(__file__).resolve().parents[3] / "config" / "generic"
MEMBER = Principal(
    id="member-a", kind="user", display_name="Member A", via="session", role="member"
)
ADMIN_KEY = Principal(
    id="loop-lead",
    kind="agent",
    display_name="loop-lead",
    via="key",
    agent_role="lead",
    key_scope="admin",
)
ORIGIN = {"origin": "http://127.0.0.1:8000"}
TEXT = (
    "/Users/x/.ssh " + SECRET
)  # what the program may say in its free text: it must never come out


def make_app(tmp: Path, desktop: bool):  # noqa: ANN202
    from crewhub_loops.api.main import create_app
    from crewhub_loops.settings import Settings

    tool = tmp / "bin" / "crewhub-sidecar"
    settings = Settings(
        state_dir=tmp, db_path=Path(":memory:"), uploads_dir=tmp / "uploads", config_dir=GENERIC, watchdog_mode="off", owner_user_id=OWNER_ID,
        allowed_hosts=["127.0.0.1"], allowed_origins=["http://127.0.0.1:8000"], command_tool=tool if desktop else Path(),
    )  # fmt: skip
    return TestClient(create_app(settings), base_url="http://127.0.0.1:8000")


def _this_computer(c: TestClient) -> None:
    """CL-768 (one device): the install's own computer, as the desktop sidecar and the service enrol it (a local host with a
    live key): a wizard's lead start is claimed by it, and without one the click is refused (`no_local_host`)."""
    from crewhub_loops.auth.hosts import HostKeys

    HostKeys(c.app.state.chl.db).enroll("this-pc", "cd" * 32, local=True)  # type: ignore[attr-defined]


@pytest.fixture
def desktop(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """A desktop app of its own for each test (own database and data folder): no test leaves a row or a file for the next."""
    tmp = tmp_path_factory.mktemp("assistant")
    with pytest.MonkeyPatch.context() as mp:  # put back too when the app does not start
        mp.setenv("CHL_AGENT_HOME", str(tmp))
        with make_app(tmp, True) as c:
            c.tmp = tmp  # type: ignore[attr-defined]
            _this_computer(c)
            yield c


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    tmp = tmp_path_factory.mktemp("server")
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("CHL_AGENT_HOME", str(tmp))
        with record_in_memory_for_module_app(), make_app(tmp, False) as c:
            assert not list(tmp.rglob("write-boundary.db*"))
            _this_computer(c)
            yield c


def as_(c: TestClient, who: Principal) -> None:
    c.app.dependency_overrides[current_principal] = lambda: who  # type: ignore[attr-defined]


class SetupProgram:
    """Keep the real setup lock until the test runs the queued job. No thread or child to poll."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, answer: str, steps: list[dict]) -> None:
        import subprocess
        from types import SimpleNamespace

        from crewhub_loops import shutdown
        from crewhub_loops.domain import desktop_assistant as da

        self.pending: list[Callable[[], None]] = []
        self.command: list[str] = []

        def thread(*, target: Callable, **kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(start=lambda: self.pending.append(target))

        def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            self.command.extend(command)
            stdout = json.dumps({"answer": answer, "steps": steps}).encode()
            return subprocess.CompletedProcess(command, 0, stdout, b"")

        # Replace only the job launcher's reference. The HTTP client uses threading too.
        monkeypatch.setattr(
            shutdown, "threading", SimpleNamespace(Thread=thread, Lock=shutdown.threading.Lock)
        )
        monkeypatch.setattr(
            da,
            "subprocess",
            SimpleNamespace(
                run=run, DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired
            ),
        )

    def finish(self, c: TestClient) -> dict:
        assert len(self.pending) == 1
        self.pending.pop()()
        return c.get("/api/desktop/assistant").json()["run"]


def the_owner_and_boing_exist(c: TestClient) -> None:
    """The owner and the assistant `boing` (the lead of the crewhub, session `work`) in this test's own app."""
    from crewhub_loops.timeutil import now_iso

    with c.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute(
            f"INSERT OR IGNORE INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'Owner', ?), ('boing', 'agent', 'Boing', ?)",
            (now_iso(), now_iso()),
        )
        conn.execute(
            f"INSERT OR IGNORE INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (now_iso(),),
        )
        conn.execute(
            "INSERT OR IGNORE INTO agents (principal_id, herdr_session, role, is_crewhub_lead) VALUES ('boing', 'work', 'lead', 1)"
        )


def test_the_owner_starts_the_assistant_and_the_page_gets_fixed_words_only(
    desktop: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from crewhub_loops.timeutil import now_iso

    c = desktop
    program = SetupProgram(
        monkeypatch,
        "ok",
        [
            {"step": "doctor", "answer": "ok", "detail": TEXT},
            {"step": "crewhub lead boing", "answer": "ok", "detail": TEXT, "again": TEXT},
            {"step": "postman (claude haiku)", "answer": "weird", "detail": TEXT},
        ],
    )
    as_(c, ADMIN)
    with c.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'Owner', ?)",
            (now_iso(),),
        )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (now_iso(),),
        )
    assert c.get("/api/desktop/assistant").json()["plan"] is None  # nothing is named yet
    body = {"kind": "claude", "model": "opus", "effort": "medium", "planDigest": "0" * 64}
    assert (
        c.post("/api/desktop/assistant/setup", json=body, headers=ORIGIN).json()["error"]["code"]
        == "no_lead"
    )
    with c.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('boing', 'agent', 'Boing', ?)",
            (now_iso(),),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, is_crewhub_lead) VALUES ('boing', 'work', 'lead', 1)"
        )
    plan = c.get("/api/desktop/assistant").json()["plan"]
    assert (plan["name"], plan["session"], plan["folder"]) == (
        "boing",
        "work",
        "~/crewhub-assistant",
    )
    stale = c.post("/api/desktop/assistant/setup", json=body, headers=ORIGIN)
    assert (stale.status_code, stale.json()["error"]["code"]) == (
        409,
        "stale",
    )  # a plan that moved runs nothing
    assert not (c.tmp / "runtime").exists()  # type: ignore[attr-defined]
    body["planDigest"] = plan["digest"]
    for bad in (
        {"model": "--evil"},
        {"kind": "rm"},
        {"effort": "x"},
    ):  # no flag can be built from a value
        assert c.post(
            "/api/desktop/assistant/setup", json={**body, **bad}, headers=ORIGIN
        ).status_code in (400, 422), bad
    started = c.post("/api/desktop/assistant/setup", json=body, headers=ORIGIN)
    assert started.status_code == 202 and started.json()["run"]["state"] == "running"
    run = program.finish(c)
    assert program.command == [
        str(c.tmp / "bin" / "crewhub-sidecar"),  # type: ignore[attr-defined]
        *["cli", "setup", "--json", "--kind", "claude", "--model", "opus", "--effort", "medium"],
        *["--expect-lead", "boing", "--expect-session", "work"],
        *[
            "--cwd",
            str(Path.home() / "crewhub-assistant"),
        ],  # the approved snapshot, as fixed arguments
        *["--deadline-s", "230"],  # CL-409: the child's own deadline (the API's is 240)
    ]
    assert run["state"] == "finished" and run["answer"] == "ok"
    assert run["steps"] == [
        {"step": "doctor", "answer": "ok"},
        {"step": "assistant", "answer": "ok"},
        {"step": "postman", "answer": "unknown"},
    ]
    file = c.tmp / "runtime" / "setup-run.json"  # type: ignore[attr-defined]
    # Only the private status file keeps the approved absolute path for the trust check.
    saved = json.loads(file.read_text())
    folder = str(Path.home() / "crewhub-assistant")
    assert saved.pop("folder") == folder
    shown = json.dumps(c.get("/api/desktop/assistant").json()) + json.dumps(saved)
    assert folder not in shown and "/Users" not in shown and SECRET not in shown
    assert oct(file.stat().st_mode & 0o777) == "0o600"
    audited = c.app.state.chl.db.query(
        "SELECT outcome, evidence FROM audit_entries WHERE action = 'desktop.assistant_setup'"
    )  # type: ignore[attr-defined]
    assert [a["outcome"] for a in audited] == [
        "started",
        "finished",
    ] and "/Users" not in json.dumps([dict(a) for a in audited])


def test_one_run_at_a_time_across_processes_and_time_alone_frees_nothing(
    desktop: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl
    import os

    from crewhub_loops.domain import desktop_assistant as da

    c = desktop
    the_owner_and_boing_exist(c)  # this test's own plan to run: an owner and a named assistant
    program = SetupProgram(monkeypatch, "no_herdr", [])
    as_(c, ADMIN)
    body = {
        "kind": "claude",
        "model": "opus",
        "planDigest": c.get("/api/desktop/assistant").json()["plan"]["digest"],
    }
    assert c.post("/api/desktop/assistant/setup", json=body, headers=ORIGIN).status_code == 202
    again = c.post("/api/desktop/assistant/setup", json=body, headers=ORIGIN)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "running")
    assert program.finish(c)["answer"] == "no_herdr"
    # a detached child that outlived the API: another process holds the lock (a `flock` on the file), the
    # status file is old and says `running`; a retry is refused however old the file is, and the page says running
    file = c.tmp / "runtime" / "setup-run.json"  # type: ignore[attr-defined]
    da.write_state(file, "running", 1_760_000_000)
    holder = os.open(c.tmp / "runtime" / da.LOCK_NAME, os.O_RDWR)  # type: ignore[attr-defined]
    fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert c.get("/api/desktop/assistant").json()["run"]["state"] == "running"
        held = c.post("/api/desktop/assistant/setup", json=body, headers=ORIGIN)
        assert (held.status_code, held.json()["error"]["code"]) == (409, "running")
    finally:
        os.close(holder)
    # nobody holds it and the file says `running`: the run died, never "running" for ever
    assert c.get("/api/desktop/assistant").json()["run"]["state"] == "unknown"
    path = tmp_path / "runtime" / "setup-run.json"
    da.write_state(path, "running", 1_760_000_000)
    path.write_text(path.read_text() + " " * (da.STATUS_MAX_BYTES + 1))
    assert da.read_state(path, False)["state"] == "idle"  # too big: nothing is known


def test_only_the_owners_session_reaches_the_assistant_routes_and_a_server_has_none(
    desktop: TestClient, server: TestClient
) -> None:
    from crewhub_loops.domain.delegations import NEVER_ACTIONS

    assert "desktop.assistant_setup" in NEVER_ACTIONS  # never delegated
    body = {"kind": "claude", "model": "opus", "planDigest": "0" * 64}
    from crewhub_loops.domain import desktop_assistant as da

    status_file = desktop.tmp / "runtime" / "setup-run.json"  # type: ignore[attr-defined]
    da.write_state(
        status_file, "finished", 1_760_000_000, "ok"
    )  # a finished run of its own, to prove nothing runs
    before = status_file.read_bytes()
    for who in (LEAD, ADMIN_KEY, MEMBER):  # an agent, an admin-scope key, a member
        as_(desktop, who)
        assert (
            desktop.post("/api/desktop/assistant/setup", json=body, headers=ORIGIN).status_code
            == 403
        ), who.id
        assert desktop.get("/api/desktop/assistant").status_code == 403, who.id
    as_(desktop, ADMIN)
    assert desktop.post("/api/desktop/assistant/setup", json=body).status_code == 403  # no Origin
    assert (desktop.tmp / "runtime" / "setup-run.json").read_bytes() == before  # type: ignore[attr-defined]  # nothing ran
    as_(server, ADMIN)
    for got in (
        server.get("/api/desktop/assistant"),
        server.post("/api/desktop/assistant/setup", json=body, headers=ORIGIN),
    ):
        assert (got.status_code, got.json()["error"]["code"]) == (404, "not_desktop")


# -- CL-350 S3 (CL-400): 'Open in Terminal' for the trust step ----------------------------------------------------------------------------------------------------------------------------


def lead_with_a_lane(c: TestClient, folder: Path, kind: str = "claude") -> None:
    """The owner and the assistant `boing` exist (made here, in this test's own app) and boing has a lane in `folder`."""
    the_owner_and_boing_exist(c)
    with c.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute("DELETE FROM agent_lanes WHERE agent_id = 'boing'")
        conn.execute(
            "INSERT INTO agent_lanes (id, agent_id, session, name, kind, cwd) VALUES ('la_boing', 'boing', 'work', 'boing', ?, ?)",
            (kind, str(folder)),
        )


def test_the_owner_opens_terminal_in_the_folder_and_nothing_of_the_programs_trust_is_written(
    desktop: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from crewhub_loops.domain import desktop_assistant as da
    from crewhub_loops.domain import desktop_trust as dt

    c = desktop
    seen: list[tuple[list[str], dict[str, str]]] = []
    monkeypatch.setattr(dt, "PLATFORM", "darwin")
    monkeypatch.setattr(
        dt,
        "_RUN",
        lambda argv, **kw: (
            seen.append((argv, kw["env"])),
            subprocess.CompletedProcess(argv, 0, b"", b""),
        )[1],
    )
    home = tmp_path / "home"
    home.mkdir()
    (home / ".claude.json").write_text('{"projects": {}}')
    (home / ".codex").mkdir()
    (home / ".codex" / "config.toml").write_text("# codex\n")
    monkeypatch.setenv("HOME", str(home))
    guarded = [home / ".claude.json", home / ".codex" / "config.toml"]
    before = [(f.read_bytes(), f.stat().st_mtime_ns) for f in guarded]
    folder = home / "assistant"
    folder.mkdir()
    lead_with_a_lane(c, folder)
    dt._clicks.clear()
    url = "/api/desktop/trust-terminal"
    state_file = c.tmp / "runtime" / "setup-run.json"  # type: ignore[attr-defined]
    untrusted = [{"step": "assistant", "answer": "folder_untrusted"}]

    def said(judged: Path | None) -> None:
        da.write_state(
            state_file,
            "finished",
            1_760_000_000,
            "folder_untrusted",
            untrusted,
            None if judged is None else str(judged),
        )

    def click(digest: str = "0" * 64, agent: str = "boing") -> dict:
        got = c.post(url, json={"agent": agent, "digest": digest}, headers=ORIGIN)
        return {
            "status": got.status_code,
            "code": (got.json().get("error") or {}).get("code"),
            "body": got.json(),
        }

    def card_code() -> str | None:
        return (c.get(url, params={"agent": "boing"}).json().get("error") or {}).get("code")

    for who in (LEAD, ADMIN_KEY, MEMBER):
        as_(c, who)
        assert (
            click()["status"] == 403 and c.get(url, params={"agent": "boing"}).status_code == 403
        ), who.id
    as_(c, ADMIN)
    assert c.post(url, json={"agent": "boing", "digest": "0" * 64}).status_code == 403  # no Origin
    assert c.post(url, json={"agent": "--x", "digest": "0" * 64}, headers=ORIGIN).status_code in (
        400,
        422,
    )  # a name, nothing else
    assert c.post(url, json={"agent": "boing"}, headers=ORIGIN).status_code in (
        400,
        422,
    )  # the digest is needed
    assert click(agent="nobody")["status"] == 404  # no lane
    da.write_state(
        state_file, "finished", 1_760_000_000, "ok", [{"step": "assistant", "answer": "ok"}]
    )
    assert card_code() == "not_untrusted"  # the last start did not say so
    said(tmp_path)  # the evidence judged ANOTHER folder than the lane's
    assert card_code() == "not_untrusted"
    said(folder)
    # a folder is judged before it goes into the copy line: under HOME, a real directory, nobody else's write rights
    for cwd, code in (
        (tmp_path / "elsewhere", "folder_outside_home"),
        (home / "missing", "folder_missing"),
    ):
        lead_with_a_lane(c, cwd)
        said(cwd)
        assert card_code() == code, (cwd, code)
    dotted = (
        home / "work.command"
    )  # a dot in the name is fine now: nothing is opened by path, the folder is only text in a line
    dotted.mkdir()
    lead_with_a_lane(c, dotted)
    said(dotted)
    assert c.get(url, params={"agent": "boing"}).json()["line"] == f"cd '{dotted}' && claude"
    quoted = home / "it's"
    quoted.mkdir()
    with (
        pytest.raises(ApiError) as bad
    ):  # a quote or a control character in the folder is refused (the lane's own CHECK would stop it earlier)
        dt.real_folder(str(quoted))
    assert bad.value.code == "folder_invalid"
    link = home / "linked"
    link.symlink_to(tmp_path)
    lead_with_a_lane(c, link)
    said(link)
    assert card_code() == "folder_link"
    link.unlink()
    lead_with_a_lane(c, folder)
    said(folder)
    folder.chmod(0o775)
    assert card_code() == "folder_unsafe"
    folder.chmod(0o700)
    lead_with_a_lane(c, folder, "opencode")
    assert card_code() == "no_trust_needed"
    lead_with_a_lane(c, folder)
    monkeypatch.setattr(dt, "PLATFORM", "linux")
    assert click()["code"] == "not_mac"
    monkeypatch.setattr(dt, "PLATFORM", "darwin")
    assert not seen  # every refusal above ran nothing
    shown = c.get(url, params={"agent": "boing"})
    assert (
        shown.status_code == 200
        and "folder" not in shown.json()
        and shown.json()["program"] == "claude"
    )  # the path is never sent
    digest = shown.json()["digest"]
    assert click("f" * 64)["code"] == "stale"  # not the card that was shown
    other = home / "other"
    other.mkdir()
    lead_with_a_lane(
        c, other
    )  # the lane's folder changed after the card: the same card opens nothing
    said(other)
    assert click(digest)["code"] == "stale"
    lead_with_a_lane(c, folder)
    said(folder)
    done = click(digest)
    assert (done["status"], done["body"]) == (
        202,
        {"v": 1, "opened": True, "program": "claude", "mode": "running"},
    )
    import re as _re

    command = _re.fullmatch(
        _re.escape(str(c.tmp / "runtime" / "trust")) + r"/([0-9a-f]{16}\.command)",  # type: ignore[attr-defined]
        seen[0][0][3],
    )
    assert seen[0][0][:3] == ["/usr/bin/open", "-a", "Terminal"] and len(seen[0][0]) == 4
    assert command is not None  # CL-401: the ONE argument is our own random file in our own folder
    made = c.tmp / "runtime" / "trust" / command.group(1)  # type: ignore[attr-defined]
    assert made.read_text() == f"#!/bin/zsh -l\ncd -- '{folder}' && exec claude\n"
    assert (
        stat.S_IMODE(made.stat().st_mode) == 0o700
        and stat.S_IMODE(made.parent.stat().st_mode) == 0o700
    )
    assert (
        set(seen[0][1]) <= {"HOME", "USER", "LOGNAME", "LANG", "TMPDIR", "PATH"} and len(seen) == 1
    )
    assert [
        (f.read_bytes(), f.stat().st_mtime_ns) for f in guarded
    ] == before  # the programs' trust files are untouched
    audited = c.app.state.chl.db.query(
        "SELECT evidence FROM audit_entries WHERE action = 'desktop.trust_terminal'"
    )  # type: ignore[attr-defined]
    assert [json.loads(a["evidence"]) for a in audited] == [{"agent": "boing", "mode": "running"}]
    for _ in range(dt.PER_MINUTE):  # the click is limited
        last = click(digest)
    assert (last["status"], last["code"]) == (429, "too_many_requests")


def test_the_spawn_inventory_of_the_domain_is_pinned_and_the_trust_module_never_names_the_programs_files() -> (
    None
):
    import ast

    root = Path(__file__).resolve().parents[1] / "src" / "crewhub_loops" / "domain"
    seen: dict[str, int] = {}
    for path in sorted(root.glob("*.py")):
        text = path.read_text()
        if (
            "subprocess" not in text
            and "os.exec" not in text
            and "os.spawn" not in text
            and "os.system" not in text
            and "os.popen" not in text
        ):
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                base = getattr(node.func.value, "id", "")
                if (
                    base == "subprocess"
                    and node.func.attr in ("run", "Popen", "call", "check_call", "check_output")
                ) or (
                    base == "os" and node.func.attr.startswith(("exec", "spawn", "system", "popen"))
                ):
                    seen[path.name] = seen.get(path.name, 0) + 1
            if (
                isinstance(node, ast.Attribute)
                and node.attr in ("run", "Popen")
                and getattr(node.value, "id", "") == "subprocess"
                and not isinstance(node.ctx, ast.Load)
            ):
                seen[path.name] = seen.get(path.name, 0) + 1
    # the spawns of the domain: the CL-332 replace, the assistant's run (CL-398) and Terminal (CL-400, through the `_RUN` seam, which is the one named call). A third place fails here.
    # CL-248 Q2: the install of Claude Code runs the downloaded program and codesign/--version in ONE place (domain/claude_install.py `default_run`).
    allowed = {"desktop_command.py": 1, "desktop_assistant.py": 1, "claude_install.py": 1}
    trust = (root / "desktop_trust.py").read_text()
    assert seen == allowed and trust.count("_RUN(") == 1 and trust.count("subprocess.run") == 1, (
        seen
    )
    for word in (
        ".claude.json",
        "config.toml",
        "trust_level",
        "hasTrustDialogAccepted",
        "write_text",
        "write_bytes",
    ):
        assert word not in trust.split('"""', 2)[2], (
            word
        )  # code only (the docstring says what is NOT done): no program's trust file is named, nothing is written


# -- CL-421 (CL-413 B1): the first project lead from the wizard's own click -----------------------------------------------------------------------------------------------------------


def lead_fields(c: TestClient, **over: object) -> dict:
    base = {
        "projectName": "Chimes", "projectKey": "CHIME", "projectSlug": "chimes", "leadName": "chime-lead",
        "kind": "claude", "model": "opus", "effort": "medium", "folder": os.environ["CHL_AGENT_HOME"] + "/chimes",  # the agents' home of this run
        "session": "work", "where": "split",
    }  # fmt: skip
    return {**base, **over}


def the_owner_exists(c: TestClient) -> None:
    from crewhub_loops.timeutil import now_iso

    with c.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute(
            f"INSERT OR IGNORE INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'Owner', ?)",
            (now_iso(),),
        )
        conn.execute(
            f"INSERT OR IGNORE INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (now_iso(),),
        )
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?) ON CONFLICT(key) DO UPDATE SET value = 'db'",
            (now_iso(),),
        )


def counts(c: TestClient) -> tuple[int, ...]:
    db = c.app.state.chl.db  # type: ignore[attr-defined]
    return tuple(
        int(db.query_one(f"SELECT COUNT(*) AS n FROM {table}")["n"])  # noqa: S608 - fixed names
        for table in ("projects", "agents", "agent_lanes", "lead_start_requests", "agent_keys")
    )


def test_the_first_lead_from_the_wizard_is_one_transaction_with_no_key_and_only_the_owner_may_click(
    desktop: TestClient, server: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from crewhub_loops.api.errors import ApiError
    from crewhub_loops.domain import desktop_lead
    from crewhub_loops.domain.delegations import NEVER_ACTIONS

    c = desktop
    the_owner_exists(c)
    assert "desktop.lead_create" in NEVER_ACTIONS  # never delegated
    fields = lead_fields(c)
    # the gate: an agent, an admin-scope key, a member, no Origin; a server has no such route
    for who in (LEAD, ADMIN_KEY, MEMBER):
        as_(c, who)
        for path in ("/api/desktop/lead/plan", "/api/desktop/lead"):
            body = {**fields, "planDigest": "0" * 64} if path.endswith("lead") else fields
            assert c.post(path, json=body, headers=ORIGIN).status_code == 403, (who.id, path)
    as_(c, ADMIN)
    assert c.post("/api/desktop/lead/plan", json=fields).status_code == 403  # no Origin
    as_(server, ADMIN)
    for path in ("/api/desktop/lead/plan", "/api/desktop/lead"):
        sent = {**fields, "planDigest": "0" * 64} if path.endswith("lead") else fields
        got = server.post(path, json=sent, headers=ORIGIN)
        assert (got.status_code, got.json()["error"]["code"]) == (404, "not_desktop"), path
    before = counts(c)
    # the card: the fields as they will be written, no problem, a digest
    card = c.post("/api/desktop/lead/plan", json=fields, headers=ORIGIN)
    assert card.status_code == 200 and card.json()["problems"] == []
    assert (
        card.json()["fields"]["accountId"] == 1
    )  # a claude lane gets the standard account (CL-388)
    digest = card.json()["digest"]
    assert counts(c) == before  # the plan writes nothing
    # a plan that moved: the name is taken meanwhile -> stale, nothing written
    with c.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('chime-lead', 'agent', 'x', '2026-01-01T00:00:00Z')"
        )
    moved = c.post("/api/desktop/lead", json={**fields, "planDigest": digest}, headers=ORIGIN)
    assert (moved.status_code, moved.json()["error"]["code"]) == (409, "stale")
    with c.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute("DELETE FROM principals WHERE id = 'chime-lead'")
    assert counts(c) == before
    # the digest covers the account's RESOLVED folder: an account re-pointed after the card is stale
    with c.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute(  # CL-444: a fresh install has no seeded account 2 on a machine without its folder: this test makes its own
            "INSERT OR IGNORE INTO claude_accounts (id, label, config_dir) VALUES (2, 'Two', '/home/x/.two')"
        )
        conn.execute("UPDATE claude_accounts SET config_dir = '/home/x/.moved' WHERE id = 2")
    card2 = c.post("/api/desktop/lead/plan", json={**fields, "accountId": 2}, headers=ORIGIN)
    with c.app.state.chl.db.write() as conn:  # type: ignore[attr-defined]
        conn.execute("UPDATE claude_accounts SET config_dir = '/home/x/.moved-again' WHERE id = 2")
    repointed = c.post(
        "/api/desktop/lead",
        json={**fields, "accountId": 2, "planDigest": card2.json()["digest"]},
        headers=ORIGIN,
    )
    assert (repointed.status_code, repointed.json()["error"]["code"]) == (409, "stale")
    assert counts(c) == before
    unknown = c.post("/api/desktop/lead/plan", json={**fields, "accountId": 99}, headers=ORIGIN)
    assert unknown.status_code == 409  # no account with that number
    # all or nothing: a failure after the lane (the request) rolls back the project, the agent and the lane
    real = desktop_lead.lead_starts.open_request

    def broken(*args: object, **kwargs: object) -> dict:
        raise ApiError("conflict", "forced", status=409)

    monkeypatch.setattr(desktop_lead.lead_starts, "open_request", broken)
    failed = c.post("/api/desktop/lead", json={**fields, "planDigest": digest}, headers=ORIGIN)
    assert failed.status_code == 409 and counts(c) == before
    monkeypatch.setattr(desktop_lead.lead_starts, "open_request", real)
    # the click: 201, and exactly one project, one agent, one lane, one open request, NO key
    made = c.post("/api/desktop/lead", json={**fields, "planDigest": digest}, headers=ORIGIN)
    assert made.status_code == 201, made.text
    out = made.json()
    assert (out["projectSlug"], out["projectKey"], out["lead"]) == ("chimes", "CHIME", "chime-lead")
    assert out["request"]["state"] == "open" and out["request"]["answer"] is None
    after = counts(c)
    assert after == tuple(b + n for b, n in zip(before, (1, 1, 1, 1, 0), strict=True))
    db = c.app.state.chl.db  # type: ignore[attr-defined]
    agent = db.query_one("SELECT * FROM agents WHERE principal_id = 'chime-lead'")
    assert agent["role"] == "lead" and not any(
        agent[f]
        for f in (
            "is_coordinator",
            "is_operator",
            "is_launcher",
            "is_crewhub_lead",
            "external",
            "reader",
            "disabled",
        )
    )  # a PLAIN lead
    lane = db.query_one("SELECT * FROM agent_lanes WHERE agent_id = 'chime-lead'")
    assert (lane["pane"], lane["kind"], lane["desired_account"], lane["session"]) == (
        None,
        "claude",
        1,
        "work",
    )
    project = db.query_one("SELECT lead_id FROM projects WHERE slug = 'chimes'")
    request = db.query_one("SELECT * FROM lead_start_requests WHERE agent_id = 'chime-lead'")
    assert (
        project["lead_id"] == "chime-lead"
        and request["requested_by"] == OWNER_ID
        and request["answered_at"] is None
    )
    assert (
        request["first_key_until"] is not None and request["first_key_used_at"] is None
    )  # the door: wizard only
    entry = db.query_one("SELECT evidence FROM audit_entries WHERE action = 'desktop.lead_create'")
    assert entry is not None and "/" not in entry["evidence"] and SECRET not in made.text
    # nothing is made twice: the same click again is stale (the name is taken now)
    again = c.post("/api/desktop/lead", json={**fields, "planDigest": digest}, headers=ORIGIN)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "stale") and counts(
        c
    ) == after
    # the page reads the start's fixed answer words from the existing route
    read = c.get("/api/agents/chime-lead/start-request")
    assert read.json()["request"]["state"] == "open"


def test_the_wizard_click_installs_the_types_drafts_only_when_chosen_in_the_same_transaction(
    desktop: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-437b: the owner's choice of the type's rule template is part of the card and of its digest (a changed choice is
    409 stale); yes installs the drafts through the Automations tab's install function inside the click's one transaction
    (drafts, the switch OFF, a refused draft named); no installs nothing; the choice needs a type."""
    import json as _json

    from crewhub_loops.domain import automation_drafts

    shipped = _json.loads(
        (Path(__file__).resolve().parents[3] / "config" / "automation-drafts.json").read_text()
    )
    monkeypatch.setattr(
        automation_drafts, "read", lambda _config: shipped["types"]
    )  # the generic test config has none
    c = desktop
    the_owner_exists(c)
    as_(c, ADMIN)
    base = lead_fields(
        c, projectName="Gongs", projectKey="GONG", projectSlug="gongs", leadName="gong-lead",
        projectType="development",
    )  # fmt: skip
    wanted = {**base, "installDrafts": True}
    no_type = c.post("/api/desktop/lead/plan", json={**wanted, "projectType": None}, headers=ORIGIN)
    assert no_type.status_code == 400  # the drafts belong to a type
    card_no = c.post("/api/desktop/lead/plan", json=base, headers=ORIGIN).json()
    card_yes = c.post("/api/desktop/lead/plan", json=wanted, headers=ORIGIN).json()
    assert card_no["drafts"] == [] and len(card_yes["drafts"]) == 5
    assert (
        card_no["digest"] != card_yes["digest"]
    )  # the digest covers the choice and the drafts' names
    before = counts(c)
    stale = c.post(
        "/api/desktop/lead", json={**wanted, "planDigest": card_no["digest"]}, headers=ORIGIN
    )
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "stale") and counts(
        c
    ) == before
    made = c.post(
        "/api/desktop/lead", json={**wanted, "planDigest": card_yes["digest"]}, headers=ORIGIN
    )
    assert made.status_code == 201, made.text
    result = made.json()["drafts"]
    assert len(result["created"]) + len(result["skipped"]) == 5 and result["created"]
    assert all(
        "label" in s["reason"] for s in result["skipped"]
    )  # a refused draft is named with its sentence
    db = c.app.state.chl.db  # type: ignore[attr-defined]
    project = db.query_one("SELECT id FROM projects WHERE slug = 'gongs'")
    states = {
        r["state"]
        for r in db.query("SELECT state FROM automations WHERE project_id = ?", (project["id"],))
    }
    assert states == {"draft"}
    enabled = db.query_one(
        "SELECT enabled FROM automation_settings WHERE project_id = ?", (project["id"],)
    )
    assert enabled is None or not enabled["enabled"]  # the project's automations switch stays OFF
    # no: nothing installed
    other = lead_fields(
        c, projectName="Bells", projectKey="BELL", projectSlug="bells", leadName="bell-lead",
        projectType="development",
    )  # fmt: skip
    card = c.post("/api/desktop/lead/plan", json=other, headers=ORIGIN).json()
    done = c.post("/api/desktop/lead", json={**other, "planDigest": card["digest"]}, headers=ORIGIN)
    assert done.status_code == 201 and done.json()["drafts"] is None
    count = db.query_one(
        "SELECT COUNT(*) AS n FROM automations a JOIN projects p ON p.id = a.project_id WHERE p.slug = 'bells'"
    )
    assert count["n"] == 0


def test_the_digest_covers_each_drafts_full_content_and_the_click_installs_exactly_that_snapshot(
    desktop: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-437b (the outside review): a draft EDITED between the card and the click (not just its name) is 409 stale; and what the click
    installs is the snapshot its digest covered: a change of the file after the digest check is never installed."""
    import copy
    import json as _json

    from crewhub_loops.domain import automation_drafts

    shipped = _json.loads(
        (Path(__file__).resolve().parents[3] / "config" / "automation-drafts.json").read_text()
    )["types"]
    box = {"file": copy.deepcopy(shipped)}
    monkeypatch.setattr(automation_drafts, "read", lambda _config: box["file"])
    c = desktop
    the_owner_exists(c)
    as_(c, ADMIN)
    fields = {
        **lead_fields(
            c, projectName="Drums", projectKey="DRUM", projectSlug="drums", leadName="drum-lead",
            projectType="development",
        ),
        "installDrafts": True,
    }  # fmt: skip
    card = c.post("/api/desktop/lead/plan", json=fields, headers=ORIGIN).json()
    before = counts(c)
    edited = copy.deepcopy(shipped)  # the same names, one draft's ACTION text changed
    first = edited["development"]["drafts"][0]
    first["why"] = first.get("why", "") + " (edited)"
    box["file"] = edited
    stale = c.post(
        "/api/desktop/lead", json={**fields, "planDigest": card["digest"]}, headers=ORIGIN
    )
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "stale") and counts(
        c
    ) == before
    # the file as the card saw it again: the click goes through, and a change AFTER the digest check is not installed
    box["file"] = copy.deepcopy(shipped)
    real = automation_drafts.install_in_tx

    renamed = copy.deepcopy(shipped)
    renamed["development"]["drafts"][0]["name"] = "Renamed after the check"

    def swapped(*args: object, **kwargs: object) -> dict:
        box["file"] = renamed  # the file changes right after the digest was checked
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(automation_drafts, "install_in_tx", swapped)
    made = c.post(
        "/api/desktop/lead", json={**fields, "planDigest": card["digest"]}, headers=ORIGIN
    )
    assert made.status_code == 201, made.text
    db = c.app.state.chl.db  # type: ignore[attr-defined]
    project = db.query_one("SELECT id FROM projects WHERE slug = 'drums'")
    assert made.json()["drafts"][
        "created"
    ]  # installed from the snapshot, whatever the file says now
    names = {
        r["name"]
        for r in db.query("SELECT name FROM automations WHERE project_id = ?", (project["id"],))
    }
    assert names == set(made.json()["drafts"]["created"])


def test_the_wizard_lead_refuses_what_the_lane_write_refuses_and_names_problems_in_fixed_words(
    desktop: TestClient,
) -> None:
    c = desktop
    the_owner_exists(c)
    as_(c, ADMIN)
    before = counts(c)
    for bad in (
        {"leadName": "omarchy"},  # a protected name
        {"model": "--dangerously-skip-permissions"},  # can never be a flag
        {"folder": "/etc"},  # outside the agents' home
        {"kind": "codex", "accountId": 1},  # only a claude lane has an account
    ):
        got = c.post("/api/desktop/lead/plan", json=lead_fields(c, **bad), headers=ORIGIN)
        assert got.status_code in (400, 403, 409, 422), bad
    assert counts(c) == before  # a refused plan writes nothing
    # an occupied project and lead, made here through the product's own two routes (the card, then the click)
    fields = lead_fields(c, projectSlug="chimes", projectKey="CHIME", leadName="chime-lead")
    card = c.post("/api/desktop/lead/plan", json=fields, headers=ORIGIN)
    assert card.status_code == 200 and card.json()["problems"] == []
    made = c.post(
        "/api/desktop/lead", json={**fields, "planDigest": card.json()["digest"]}, headers=ORIGIN
    )
    assert made.status_code == 201, made.text
    before = counts(c)
    taken = c.post("/api/desktop/lead/plan", json=fields, headers=ORIGIN)
    assert taken.status_code == 200
    assert set(taken.json()["problems"]) == {"name_taken", "slug_taken", "key_taken"}
    assert counts(c) == before


# -- CL-401: Terminal opens WITH the program already running (a .command file the app writes) --------------------------------------------------------------------------------------------


def trust_world(c: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN202
    """A Mac-like world around the owner's click: `open` is faked (it records its argument lists and its answers come from `answers`), the owner and the assistant exist, HOME is a temp folder."""
    import subprocess
    from types import SimpleNamespace

    from crewhub_loops.domain import desktop_assistant as da
    from crewhub_loops.domain import desktop_trust as dt

    seen: list[list[str]] = []
    answers: list[int] = []
    monkeypatch.setattr(dt, "PLATFORM", "darwin")
    monkeypatch.setattr(
        dt,
        "_RUN",
        lambda argv, **kw: (
            seen.append(argv),
            subprocess.CompletedProcess(argv, answers.pop(0) if answers else 0, b"", b""),
        )[1],
    )
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    as_(c, ADMIN)

    def click(folder: Path) -> tuple[int, dict]:
        lead_with_a_lane(c, folder)
        da.write_state(
            c.tmp / "runtime" / "setup-run.json",  # type: ignore[attr-defined]
            "finished",
            1_760_000_000,
            "folder_untrusted",
            [{"step": "assistant", "answer": "folder_untrusted"}],
            str(folder),
        )
        dt._clicks.clear()
        card = c.get("/api/desktop/trust-terminal", params={"agent": "boing"})
        if card.status_code != 200:
            return card.status_code, card.json()
        got = c.post(
            "/api/desktop/trust-terminal",
            json={"agent": "boing", "digest": card.json()["digest"]},
            headers=ORIGIN,
        )
        return got.status_code, got.json()

    trust = c.tmp / "runtime" / "trust"  # type: ignore[attr-defined]
    return SimpleNamespace(dt=dt, home=home, seen=seen, answers=answers, click=click, trust=trust)


def test_hostile_folder_names_stay_inert_text_in_the_command_file_and_a_bad_folder_makes_no_file(
    desktop: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lane table's own CHECK keeps a cwd to `A-Za-z0-9._/@+-`; this is the second wall, tested on the module's functions with names the database would never hold."""
    import shlex

    w = trust_world(desktop, tmp_path, monkeypatch)
    settings = desktop.app.state.chl.settings  # type: ignore[attr-defined]
    # names the shell treats as syntax OUTSIDE single quotes: they must come out as ONE inert word
    for name in (
        "a b",
        "x$(touch pwned)",
        "semi;colon",
        "back`tick`",
        "amp&and",
        'dq"uote',
        "hash#tag",
        "bang!",
        "a|b",
        "x>y",
        "unic\u00f6de",
    ):
        folder = w.home / name
        folder.mkdir()
        assert w.dt.real_folder(str(folder)) == str(folder), name
        file = Path(w.dt._write_command(settings, str(folder), "claude").path)
        lines = file.read_text().split("\n")
        assert lines[0] == "#!/bin/zsh -l" and lines[2:] == [""], name
        assert shlex.split(lines[1]) == ["cd", "--", str(folder), "&&", "exec", "claude"], (
            name
        )  # one word
        assert stat.S_IMODE(file.stat().st_mode) == 0o700, name
    assert not (w.home / "pwned").exists()
    before = sorted(p.name for p in w.trust.iterdir())
    # the refusal list: a 409 `folder_invalid` from the card's judge, and the writer itself refuses too: no file
    for name in (
        "it's",
        "back\\slash",
        "new\nline",
        "-dash",
        "~tilde",
        "tab\there",
        "bell\x07",
        "ctl\x7f",
    ):
        folder = w.home / name
        folder.mkdir()
        with pytest.raises(ApiError) as refused:
            w.dt.real_folder(str(folder))
        assert (refused.value.status, refused.value.code) == (409, "folder_invalid"), repr(name)
    for odd in (
        str(w.home) + "/x\udcff",
        str(w.home) + "/nul\x00byte",
        "relative",
        "~/x",
        "-x",
        str(w.home) + "/it's",
    ):
        with pytest.raises(ApiError) as refused:
            w.dt.real_folder(odd)
        assert refused.value.code in ("folder_invalid", "folder_outside_home"), repr(
            odd
        )  # not UTF-8, NUL, a tilde, a dash, a quote
        with pytest.raises(ApiError):
            w.dt._write_command(settings, odd, "claude")
    with pytest.raises(ApiError):  # and the program is only ever a word of the closed list
        w.dt._write_command(settings, str(w.home), "claude; touch pwned")
    assert (
        sorted(p.name for p in w.trust.iterdir()) == before
        and not w.seen
        and not (w.home / "pwned").exists()
    )


def test_the_trust_folder_is_ours_and_0700_a_link_on_the_way_falls_back_to_the_plain_window_and_the_sweep_touches_only_its_own_names(
    desktop: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os as _os
    import time as _time

    w = trust_world(desktop, tmp_path, monkeypatch)
    folder = w.home / "proj"
    folder.mkdir()
    # two clicks, two different random names (O_EXCL), both 0700
    assert w.click(folder)[0] == 202 and w.click(folder)[0] == 202
    names = {Path(a[3]).name for a in w.seen if len(a) == 4}
    assert len(names) == 2 and all(
        stat.S_IMODE((w.trust / n).stat().st_mode) == 0o700 for n in names
    )
    # Terminal would not take the file: nothing is left behind, the plain window follows (mode plain)
    w.seen.clear()
    before = sorted(p.name for p in w.trust.iterdir())
    w.answers[:] = [1, 0]
    status, body = w.click(folder)
    assert (status, body["mode"]) == (202, "plain")
    assert [len(a) for a in w.seen] == [4, 3] and sorted(
        p.name for p in w.trust.iterdir()
    ) == before
    # the sweep: only a regular file of ours named ^[0-9a-f]{16}\.command$ and older than 10 minutes
    old = _time.time() - 3600
    # The uppercase example must have distinct digits even on a case-insensitive volume.
    planted = {
        "0123456789abcdef.command": "old file",
        "fedcba9876543210.command": "young file",
        "1123456789ABCDEF.command": "uppercase",
        "notes.command": "other name",
        "0123456789abcde.command": "short",
        "0123456789abcdef.command.bak": "a longer name",
        "x0123456789abcdef.command": "a prefix",
    }
    for name, text in planted.items():
        (w.trust / name).write_text(text)
    for name in (
        "0123456789abcdef.command",
        "1123456789ABCDEF.command",
        "notes.command",
        "0123456789abcde.command",
        "0123456789abcdef.command.bak",
        "x0123456789abcdef.command",
    ):
        _os.utime(w.trust / name, (old, old))
    outside = tmp_path / "outside.txt"
    outside.write_text("keep")
    _os.utime(outside, (old, old))
    (w.trust / "aaaaaaaaaaaaaaaa.command").symlink_to(
        outside
    )  # a link with a matching name: never followed
    (w.trust / "bbbbbbbbbbbbbbbb.command").mkdir()  # a folder with a matching name
    _os.utime(w.trust / "bbbbbbbbbbbbbbbb.command", (old, old))
    removed = w.dt.sweep(desktop.app.state.chl.settings)  # type: ignore[attr-defined]
    left = {p.name for p in w.trust.iterdir()}
    assert (
        removed >= 1 and "0123456789abcdef.command" not in left
    )  # the one old regular file of ours went
    assert {
        "fedcba9876543210.command",
        "1123456789ABCDEF.command",
        "notes.command",
        "0123456789abcde.command",
        "0123456789abcdef.command.bak",
        "x0123456789abcdef.command",
        "aaaaaaaaaaaaaaaa.command",
        "bbbbbbbbbbbbbbbb.command",
    } <= left
    assert outside.read_text() == "keep" and outside.exists()
    # a link instead of the trust folder: nothing is written through it, the plain window opens
    for p in list(w.trust.iterdir()):
        if p.is_dir() and not p.is_symlink():
            p.rmdir()
        else:
            p.unlink()
    w.trust.rmdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    w.trust.symlink_to(elsewhere)
    w.seen.clear()
    status, body = w.click(folder)
    assert (status, body["mode"]) == (202, "plain") and list(elsewhere.iterdir()) == []
    assert [len(a) for a in w.seen] == [3]  # only the plain call
    w.trust.unlink()


def test_every_folder_from_root_to_the_file_is_judged_on_its_descriptor_and_again_right_before_the_open(
    desktop: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The outside review on #819 (P1): the data folder's chain is judged with the rule of clients/crewhub_skill.py (owned by root or the person, not writable by group/others, a root-owned sticky folder and, on a Mac,
    /Applications as an ancestor excepted); a doubt = the plain window and NO file; and the chain is judged once more right before `open`."""
    from types import SimpleNamespace

    w = trust_world(desktop, tmp_path, monkeypatch)
    dt = w.dt
    me, other = os.getuid(), os.getuid() + 4242

    def info(uid: int, mode: int, gid: int = 0) -> SimpleNamespace:
        return SimpleNamespace(st_uid=uid, st_mode=0o40000 | mode, st_gid=gid)

    # the rule, on faked stats (the pure function copied from crewhub_skill.py)
    assert dt.dir_problem(info(me, 0o755), me, False, "/a") is None
    assert dt.dir_problem(info(me, 0o775), me, False, "/a") is not None  # group-writable ancestor
    assert dt.dir_problem(info(me, 0o757), me, False, "/a") is not None  # other-writable ancestor
    assert dt.dir_problem(info(other, 0o755), me, False, "/a") is not None  # another user's folder
    assert dt.dir_problem(info(0, 0o755), me, False, "/") is None  # root's
    assert dt.dir_problem(info(0, 0o1777), me, False, "/tmp") is None  # root-owned and sticky
    assert dt.dir_problem(info(me, 0o1777), me, False, "/x") is not None  # sticky but not root's
    assert (
        dt.dir_problem(info(0, 0o755), me, True, "/x") is not None
    )  # the last folder is the person's own
    monkeypatch.setattr(dt.sys, "platform", "darwin")
    assert (
        dt.dir_problem(info(0, 0o775, 80), me, False, "/Applications") is None
    )  # the one Mac exception
    assert dt.dir_problem(info(0, 0o775, 80), me, False, "/Applications/x") is not None
    monkeypatch.undo()
    trust_world(
        desktop, tmp_path, monkeypatch
    )  # (undo took the world's fakes too: build them again)
    w = trust_world(desktop, tmp_path, monkeypatch)
    folder = w.home / "proj"
    folder.mkdir(exist_ok=True)
    data_parent = desktop.tmp.parent  # type: ignore[attr-defined]
    # a group-writable folder ABOVE the data folder: no file, the plain window
    data_parent.chmod(0o775)
    try:
        status, body = w.click(folder)
        assert (status, body["mode"]) == (202, "plain")
        assert [len(a) for a in w.seen] == [3]
        assert (
            not any(p.name.endswith(".command") for p in w.trust.iterdir())
            if w.trust.exists()
            else True
        )
    finally:
        data_parent.chmod(0o755)
    # the window between the write and the open: the chain turns writable right after the file was made
    w.seen.clear()
    real_write = w.dt._write_command

    def made_then_swapped(*args: object) -> object:
        made = real_write(*args)
        data_parent.chmod(0o775)  # another user could now swap a link in this folder
        return made

    monkeypatch.setattr(w.dt, "_write_command", made_then_swapped)
    try:
        status, body = w.click(folder)
    finally:
        data_parent.chmod(0o755)
    assert (status, body["mode"]) == (202, "plain") and [len(a) for a in w.seen] == [3]
    assert not [
        p for p in w.trust.iterdir() if p.name.endswith(".command")
    ]  # the file was taken back
    # a file replaced between the write and the open (same name, other bytes) is refused too
    monkeypatch.undo()
    w = trust_world(desktop, tmp_path, monkeypatch)
    real_write = w.dt._write_command

    def made_then_rewritten(*args: object) -> object:
        made = real_write(*args)
        (w.trust / made.name).unlink()
        (w.trust / made.name).write_text("#!/bin/sh\ntouch pwned\n")
        (w.trust / made.name).chmod(0o700)
        return made

    monkeypatch.setattr(w.dt, "_write_command", made_then_rewritten)
    w.seen.clear()
    status, body = w.click(folder)
    assert (status, body["mode"]) == (202, "plain") and [len(a) for a in w.seen] == [3]
    assert not [p for p in w.trust.iterdir() if p.name.endswith(".command")]
    assert not (w.home / "pwned").exists()


def test_a_lab_stub_program_is_run_by_its_quoted_path_and_a_release_runs_claude_by_name(
    desktop: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-401 lab: only the lab module's in-process word changes the file (no setting, no environment value); a plain path is quoted, anything else is refused with no file."""
    w = trust_world(desktop, tmp_path, monkeypatch)
    folder = w.home / "proj"
    folder.mkdir()
    monkeypatch.setenv(
        "CHL_TRUST_PROGRAM_CLAUDE", "/etc/evil"
    )  # no environment value changes the word
    assert w.click(folder)[0] == 202
    assert (w.trust / Path(w.seen[0][3]).name).read_bytes().endswith(b"&& exec claude\n")
    stub = str(w.home / "lab" / "stub-claude")
    monkeypatch.setitem(w.dt.WORD_OVERRIDES, "claude", stub)
    w.seen.clear()
    assert w.click(folder)[0] == 202
    body = (w.trust / Path(w.seen[0][3]).name).read_bytes()
    assert body.endswith(f"&& exec '{stub}'\n".encode())
    for bad in ("relative", "/a/../b", "/a b", "/a'b", "/a;b", "/a\nb"):
        monkeypatch.setitem(w.dt.WORD_OVERRIDES, "claude", bad)
        before = sorted(p.name for p in w.trust.iterdir())
        w.seen.clear()
        status, got = w.click(folder)
        assert (status, sorted(p.name for p in w.trust.iterdir())) == (status, before)
        assert got.get("mode") != "running", bad
