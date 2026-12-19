"""CL-268 piece 5 (the coordinator's condition for the web's 'Start the lead again'): a start request for a lead that IS running ends in the fixed word
`name_taken` and starts nothing: no pane, no process, no lane write, no key.

The REAL app (a fresh generic seed, a human admin, the machine's host key) and the host-watch side's own `watch_once` -> `start_lead` -> `agent_start`
of clients/crewhub.py. Only the world around it is fake: herdr (the lead is in its session, or another agent is, as the control), and the doctor's checks."""

import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import TEST_HOME as HOME
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.agents import AgentKeys
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.auth.hosts import HostKeys, host_key_digest
from crewhub_loops.domain.lead_starts import last_request
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso

GENERIC = Path(__file__).resolve().parents[3] / "config" / "generic"
ADMIN_KEY = "chl_" + "A" * 43
HOST_KEY = "chh_" + "H" * 43
ADMIN = Principal(id="admin", kind="user", display_name="Admin", via="session", role="admin")


class StartedError(Exception):
    """Raised by the fake herdr when the start goes on to touch it: the control proves the test would see a start."""


class World:
    def __init__(
        self,
        client: TestClient,
        db: Any,
        cli: Any,
        origin: str,
        host_id: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self.client, self.db, self.cli, self.origin, self.host_id = client, db, cli, origin, host_id
        self.herdr_calls: list[list[str]] = []
        self.host_requests: list[tuple[str, str]] = []
        self.agents: list[dict[str, str]] = []
        world = self

        class RoutedHostApi:
            host_id = world.host_id

            def request(
                self, method: str, path: str, body: Any = None, timeout: float = 30.0
            ) -> Any:
                world.host_requests.append((method, path))
                got = client.request(
                    method,
                    path,
                    json=body,
                    headers={"authorization": f"Bearer {HOST_KEY}", "origin": origin},
                )
                if got.status_code >= 400:
                    raise cli.CliError(got.text[:200], 1, got.json().get("error"), got.status_code)
                return got.json() if got.content else None

        self.api = RoutedHostApi()
        for name in (
            "check_herdr",
            "check_program",
            "check_login",
            "check_api",
            "check_folder_trust",
            "folder_exists",
        ):
            monkeypatch.setattr(cli, name, lambda *a, **k: "ok")
        monkeypatch.setattr(cli, "_look_command", lambda: cli.Check("command", "ok", ""))
        monkeypatch.setattr(cli, "herdr_agents", lambda session: world.agents)
        monkeypatch.setattr(
            cli, "herdr_session_rows", lambda: []
        )  # CL-276: no real `herdr session list`
        monkeypatch.setattr(cli, "herdr_call", self.herdr)
        monkeypatch.setattr(cli.time, "sleep", lambda s: None)

    def herdr(self, session: str, args: list[str], timeout: float = 30.0) -> Any:
        self.herdr_calls.append(args)
        raise StartedError(args)  # any call at all means a start went on

    def ask(self) -> None:
        self.client.app.dependency_overrides[current_principal] = lambda: ADMIN  # type: ignore[attr-defined]
        try:
            got = self.client.post(
                "/api/agents/atlas/start-request", headers={"origin": self.origin}
            )
        finally:
            self.client.app.dependency_overrides.pop(current_principal, None)  # type: ignore[attr-defined]
        assert got.status_code == 202, got.text

    def lane_state(self) -> tuple[Any, int, int]:
        lane = self.db.query_one("SELECT * FROM agent_lanes WHERE agent_id = 'atlas'")
        audits = self.db.query_one(
            "SELECT count(*) AS n FROM audit_entries WHERE action LIKE 'lanes.%'"
        )["n"]
        keys = self.db.query_one("SELECT count(*) AS n FROM agent_keys")["n"]
        return tuple(lane), audits, keys  # type: ignore[return-value]


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "clients"))
    try:
        import crewhub  # noqa: PLC0415
    except SystemExit:
        pytest.skip(
            "the CLI refuses to load from this checkout (a directory above it is writable by others)"
        )
    monkeypatch.setenv("CHL_LEAD_NAME", "atlas")
    monkeypatch.setenv("CHL_AGENT_HOME", HOME)  # a generic install must say its home (CL-280)
    monkeypatch.setenv("CHL_LEAD_SESSION", "s1")
    monkeypatch.setenv("CHL_OWNER_USER_ID", "admin")
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "u",
        config_dir=GENERIC,
        watchdog_mode="off",
    )
    app = create_app(settings)
    secrets = tmp_path / "secrets"
    secrets.mkdir(mode=0o700)
    (secrets / "agent-atlas.key").write_text("chl_" + "L" * 43 + "\n")
    os.chmod(secrets / "agent-atlas.key", 0o400)
    for variable in [*os.environ]:
        if variable.startswith(
            ("HERDR_", "CREWHUB_AGENT", "CREWHUB_HERDR", "CLAUDE_CONFIG", "CREWHUB_LOOPBACK")
        ):
            monkeypatch.delenv(
                variable, raising=False
            )  # the caller's shell (every agent pane has CREWHUB_AGENT) never leaks into this test
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(secrets))
    with TestClient(app, base_url="http://localhost") as client:
        db = app.state.chl.db
        with db.write() as conn:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('admin', 'user', 'Admin', ?)",
                (now_iso(),),
            )
            conn.execute(
                "INSERT INTO users (principal_id, role, updated_at) VALUES ('admin', 'admin', ?)",
                (now_iso(),),
            )
        AgentKeys(db).register("atlas", ADMIN_KEY, scope="admin")
        host_id, _, _ = HostKeys(db).enroll("mac", host_key_digest(HOST_KEY), local=True)
        lane = {
            "session": "s1",
            "pane": "w1:p1",
            "kind": "claude",
            "accountId": 1,
            "model": "opus",
            "effort": "medium",
            "cwd": f"{HOME}/work",
        }
        got = client.put(
            "/api/agents/atlas/lane",
            json=lane,
            headers={"authorization": f"Bearer {ADMIN_KEY}", "origin": settings.public_url},
        )
        assert got.status_code == 200, got.text
        yield World(client, db, crewhub, settings.public_url, host_id, monkeypatch)


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_start_request_for_a_lead_that_is_running_answers_name_taken_and_starts_nothing(
    world: World,
) -> None:
    world.agents = [{"name": "atlas", "pane_id": "w1:p1"}]  # the lead runs in its session
    before = world.lane_state()
    world.ask()
    assert world.cli.watch_once(world.api) == 1
    assert last_request(world.db, "atlas")["answer"] == "name_taken"  # one fixed word
    assert (
        world.herdr_calls == []
    )  # no pane split, no agent start, no prompt: herdr was not touched
    assert world.lane_state() == before  # no lane write, no audit row, no key made
    # the host asked only for its requests and sent only its answer
    assert [m for m, _ in world.host_requests] == ["GET", "POST"]
    assert world.host_requests[1][1].endswith("/answer")


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_the_control_a_lead_that_is_gone_does_go_on_to_start(world: World) -> None:
    world.agents = [{"name": "somebody-else", "pane_id": "w1:p2"}]  # the lead is not there
    world.ask()
    with pytest.raises(StartedError):
        world.cli.watch_once(world.api)
    assert world.herdr_calls and world.herdr_calls[0][:2] == [
        "pane",
        "split",
    ]  # the first thing a start does


def test_host_watch_makes_the_first_key_of_a_wizard_lead_registers_only_its_digest_and_cleans_up_on_a_refusal(
    world: World, tmp_path: Path
) -> None:
    """CL-421: a request the wizard made carries `firstKey`; the machine writes `agent-<name>.key` (0400, in the lead's own secrets folder), sends ONLY the sha256, and a refusal leaves no file."""
    import hashlib
    import stat

    from crewhub_loops.domain import lead_starts

    secrets = Path(os.environ["CREWHUB_SECRETS_DIR"])
    db = world.db
    with db.write() as conn:
        for name in ("chime", "owl", "finch"):
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'agent', ?, ?)",
                (name, name, now_iso()),
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES (?, 's1', 'lead')",
                (name,),
            )
        conn.execute(  # owl had a key once (revoked): only its owner gives it a new one
            "INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at, scope, revoked_at)"
            " VALUES ('fp-owl', 'owl', ?, '2026-01-01T00:00:00Z', 'agent', '2026-01-02T00:00:00Z')",
            ("d" * 64,),
        )
    (secrets / "agent-finch.key").write_text(
        "chl_" + "F" * 43 + "\n"
    )  # a file with no key registered
    os.chmod(secrets / "agent-finch.key", 0o400)
    before = (secrets / "agent-finch.key").read_text()
    with db.write() as conn:
        for name in ("chime", "owl", "finch"):
            lead_starts.open_request(conn, name, "admin", first_key=True)
    world.host_requests.clear()
    answered = world.cli.watch_once(world.api, start=lambda agent, lane, moved: ("ok", None))
    assert answered == 3
    # chime: the key is made here (0400), only its digest was sent, the lead was started
    made = secrets / "agent-chime.key"
    assert stat.S_IMODE(made.stat().st_mode) == 0o400
    stored = db.query_one("SELECT digest, scope FROM agent_keys WHERE agent_id = 'chime'")
    assert stored["digest"] == hashlib.sha256(made.read_text().strip().encode()).hexdigest()
    assert stored["scope"] == "agent" and last_request(db, "chime")["answer"] == "ok"
    assert (
        "POST",
        f"/api/hosts/{world.host_id}/lead-starts/"
        + db.query_one("SELECT id FROM lead_start_requests WHERE agent_id = 'chime'")["id"]
        + "/first-key",
    ) in world.host_requests
    # owl: the server refused (it had a key): no file is left, the word is no_key
    assert (
        not (secrets / "agent-owl.key").exists() and last_request(db, "owl")["answer"] == "no_key"
    )
    # finch: a file was there with no key registered: never overwritten, no call, no_key
    assert (secrets / "agent-finch.key").read_text() == before and last_request(db, "finch")[
        "answer"
    ] == "no_key"
    assert db.query_one("SELECT COUNT(*) AS n FROM agent_keys WHERE agent_id = 'finch'")["n"] == 0
