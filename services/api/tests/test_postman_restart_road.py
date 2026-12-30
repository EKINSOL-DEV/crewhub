"""CL-268 piece 4, point 6: the postman's pane is gone but its lane row stays (the server writes a lane ONCE). `crewhub agent start postman` goes on WITHOUT the lane write, in the given pane,
when the refused write's row already says the asked session, program and model; any other refusal, or a row that differs, stops before anything is started.

The real app (a fresh generic seed, the lead's admin key) behind the CLI's own `agent_start`; the fake is only herdr and the doctor's checks."""

import argparse
import os
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import TEST_HOME
from conftest import TEST_HOME as HOME
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.agents import AgentKeys
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso

GENERIC = Path(__file__).resolve().parents[3] / "config" / "generic"
ADMIN_KEY = "chl_" + "A" * 43
POSTMAN_KEY = "chl_" + "P" * 43
ORIGIN = [""]  # the public url of the app under test


class World:
    def __init__(
        self, client: TestClient, db: Any, cli: Any, secrets: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.client, self.db, self.cli, self.calls = client, db, cli, []
        headers = {"authorization": f"Bearer {ADMIN_KEY}", "origin": ORIGIN[0]}

        class AdminApi:
            def __init__(
                self, caller: str, message: str | None = None, ticket: str | None = None
            ) -> None:
                self.caller = caller

            def request(
                self, method: str, path: str, body: Any = None, timeout: float = 30.0
            ) -> Any:
                got = client.request(method, path, json=body, headers=headers)
                if got.status_code >= 400:
                    raise cli.CliError(got.text[:200], 1, got.json().get("error"), got.status_code)
                return got.json() if got.content else None

        monkeypatch.setattr(cli, "AdminApi", AdminApi)
        for name in (
            "check_herdr",
            "check_program",
            "check_login",
            "check_api",
            "check_folder_trust",
        ):
            monkeypatch.setattr(cli, name, lambda *a, **k: "ok")
        monkeypatch.setattr(cli, "_look_command", lambda: cli.Check("command", "ok", ""))
        started = {"yes": False}

        def agents(_session: str) -> list[dict[str, str]]:
            """The lead runs; the postman's pane is gone until it is started (then herdr lists it, idle)."""
            found = [{"name": "atlas", "pane_id": "w1:p1", "agent_status": "idle"}]
            if started["yes"]:
                found.append({"name": "postman", "pane_id": "w1:p9", "agent_status": "idle"})
            return found

        self.started = started
        monkeypatch.setattr(cli, "herdr_agents", agents)
        monkeypatch.setattr(
            cli, "herdr_session_rows", lambda: []
        )  # CL-276: no real `herdr session list`
        monkeypatch.setattr(cli.time, "sleep", lambda s: None)
        monkeypatch.setattr(cli, "herdr_call", self.herdr)
        for variable in [*os.environ]:
            if variable.startswith(
                ("HERDR_", "CREWHUB_AGENT", "CREWHUB_HERDR", "CLAUDE_CONFIG", "CREWHUB_LOOPBACK")
            ):
                monkeypatch.delenv(
                    variable, raising=False
                )  # the caller's shell (every agent pane has CREWHUB_AGENT) never leaks into this test
        monkeypatch.setenv("CREWHUB_ADMIN", "atlas")
        monkeypatch.setenv(
            "CHL_HOST_CONFIG_DIR", str(secrets.parent / "conf")
        )  # claude's settings file, never the real home
        self.nonce = ""
        monkeypatch.setattr(
            cli, "pane_screen", self.screen
        )  # the marker of the typed chain (CL-355), then the reply the postman gives on its screen
        monkeypatch.setattr(
            cli, "box_wait_until", lambda now, *_a: now
        )  # F4: no time for the box wait: the start types exactly as main (this test is about the postman's road, not the box)
        monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(secrets))

    def screen(self, _session: str, _pane: str) -> str:
        said = "".join(
            f"{m.group(1)}-2\n"
            for call in self.calls
            for m in [re.search(r"echo (cdok-[0-9a-f]+)-\$\(\(1\+1\)\)", " ".join(call))]
            if "run" in call and m
        )
        return said + (
            f"> Run exactly this one command, on its own: `crewhub me --proof {self.nonce}`, then reply with the line it prints.\nproof-{self.nonce}-0-{self.nonce}"
            if self.nonce
            else ""
        )  # F3: the typed line's echo, then the token

    def herdr(self, session: str, args: list[str], timeout: float = 30.0) -> Any:
        self.calls.append(args)
        if args[:2] == ["agent", "start"]:
            self.started["yes"] = True
        if args[:2] == ["pane", "split"]:
            return {"result": {"pane": {"pane_id": "w1:p9"}}}
        if args[:2] == [
            "agent",
            "prompt",
        ]:  # the postman answers `crewhub me` with ITS OWN agent-scope key, and on its screen
            self.nonce = re.search(r"`crewhub me --proof ([0-9a-f]{8})`", args[-1]).group(1)
            with self.db.write() as conn:
                conn.execute(
                    "UPDATE agent_keys SET last_used_at = ? WHERE agent_id = 'postman' AND scope = 'agent'",
                    (now_iso(),),
                )
        return {}

    def start(self, model: str = "opus") -> tuple[str, str, dict[str, Any]]:
        args = argparse.Namespace(
            name="postman",
            kind="claude",
            model=model,
            effort="medium",
            session="s1",
            pane=None,
            cwd=f"{HOME}/work",
            worker=False,
            message=None,
            ticket=None,
            claude_config_dir=None,
        )
        try:
            return self.cli.agent_start(args)
        except self.cli.Answer as stopped:
            return stopped.word, stopped.detail, {}

    def lane_audit(self) -> int:
        return int(
            self.db.query_one(
                "SELECT count(*) AS n FROM audit_entries WHERE action LIKE 'lanes.%'"
            )["n"]
        )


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
    monkeypatch.setenv("CHL_AGENT_HOME", TEST_HOME)  # a generic install must say its home (CL-280)
    monkeypatch.setenv("CHL_LEAD_SESSION", "s1")
    monkeypatch.setenv("CHL_OWNER_USER_ID", "admin")
    settings = Settings(
        state_dir=tmp_path,
        db_path=Path(":memory:"),
        uploads_dir=tmp_path / "u",
        config_dir=GENERIC,
        watchdog_mode="off",
    )
    ORIGIN[0] = settings.public_url
    app = create_app(settings)
    secrets = tmp_path / "secrets"
    secrets.mkdir(mode=0o700)
    (secrets / "agent-postman.key").write_text(POSTMAN_KEY + "\n")
    os.chmod(secrets / "agent-postman.key", 0o400)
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
        AgentKeys(db).register("postman", POSTMAN_KEY, scope="agent")
        yield World(client, db, crewhub, secrets, monkeypatch)


def first_lane(world: World) -> None:
    lane = {
        "session": "s1",
        "pane": "w1:p1",
        "kind": "claude",
        "accountId": 1,
        "model": "opus",
        "effort": "medium",
        "cwd": f"{HOME}/work",
    }
    got = world.client.put(
        "/api/agents/postman/lane",
        json=lane,
        headers={"authorization": f"Bearer {ADMIN_KEY}", "origin": ORIGIN[0]},
    )
    assert got.status_code == 200, got.text


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_gone_postman_is_started_in_a_new_pane_without_a_lane_write(world: World) -> None:
    first_lane(world)
    before = world.lane_audit()
    word, detail, facts = world.start()
    assert word == "ok", (word, detail)  # the proof: the postman's OWN agent-scope key was used
    assert "lane row still names its old pane w1:p1, not w1:p9" in detail
    assert facts["pane"] == "w1:p9"
    assert any(call[:2] == ["agent", "start"] and "postman" in call for call in world.calls)
    assert world.lane_audit() == before  # no new lanes.* audit row: nothing was written
    row = world.db.query_one("SELECT pane FROM agent_lanes WHERE agent_id = 'postman'")
    assert row["pane"] == "w1:p1"  # the row keeps the old pane


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_row_that_differs_stops_before_anything_is_started(world: World) -> None:
    first_lane(world)
    before = world.lane_audit()
    word, detail, _ = world.start(model="sonnet")  # the row says opus
    assert word == "not_your_team", (word, detail)
    assert not any(call[:2] == ["agent", "start"] for call in world.calls)  # nothing was started
    assert not any(call[:2] == ["agent", "prompt"] for call in world.calls)
    assert world.lane_audit() == before
