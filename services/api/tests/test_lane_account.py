"""CL-330: the owner and an operator set the account of an operator or lead lane (nothing else of the lane); an agent of another team is refused with not_your_team; the change is recorded (who,
from which account to which); the checks of two folders signed in to the same organisation say so, only by a fingerprint; recording a check needs the right to READ the account inventory (an operator
agent that may not read it may not write). In memory."""

import json
import tempfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.main import create_app
from crewhub_loops.auth.deps import Principal, current_principal
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import account_checks, agents
from crewhub_loops.settings import Settings
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID

OWNER = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
OPERATOR = Principal(
    id="ops-lead",
    kind="agent",
    display_name="ops-lead",
    via="key",
    agent_role="probe",
    operator=True,
)
OTHER_TEAM = Principal(
    id="press-lead", kind="agent", display_name="press-lead", via="key", agent_role="lead"
)
STALE = Principal(  # says it is an operator, but its row no longer carries the flag
    id="boing", kind="agent", display_name="boing", via="key", agent_role="lead", operator=True
)


def world() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES"
            f" ('{OWNER_ID}', 'user', 'n', ?), ('ops-lead', 'agent', 'o', ?), ('loop-lead', 'agent', 'c', ?),"
            " ('press-lead', 'agent', 'r', ?), ('boing', 'agent', 'b', ?), ('watcher', 'agent', 'w', ?)",
            (now, now, now, now, now, now),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role, is_operator) VALUES"
            " ('ops-lead', 's', 'probe', 1), ('loop-lead', 's', 'lead', 1),"
            " ('press-lead', 's', 'lead', 0), ('boing', 's', 'lead', 0), ('watcher', 's', 'probe', 0)"
        )
        conn.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('lanes_authority', 'db', ?)", (now,)
        )
        conn.execute(
            "INSERT INTO agent_lanes (id, agent_id, session, name, kind, cwd, desired_account,"
            " placement, lifecycle, sort) VALUES ('ln_1', 'loop-lead', 's', 'loop-lead', 'claude',"
            " '/home/x', 1, 'split', 'fixed', 1), ('ln_2', 'press-lead', 's', 'press-lead', 'codex',"
            " '/home/x', NULL, 'split', 'fixed', 2)"
        )
    return db


def account(db: Database) -> object:
    return db.query_one("SELECT desired_account FROM agent_lanes WHERE agent_id = 'loop-lead'")[
        "desired_account"
    ]


def test_the_owner_and_an_operator_set_the_account_of_an_operator_lane_and_another_team_is_refused() -> (
    None
):
    db = world()
    done = agents.set_lane_account(db, None, actor=OWNER, name="loop-lead", account_id=2)
    assert done["outcome"] == "changed" and account(db) == 2
    entry = db.query_one("SELECT * FROM audit_entries WHERE action = 'lanes.account'")
    assert entry["actor_id"] == OWNER_ID and entry["ts"] and entry["target_id"] == "ln_1"
    assert entry["evidence"] == '{"from":1,"to":2,"revision":2}'
    back = agents.set_lane_account(db, None, actor=OPERATOR, name="loop-lead", account_id=1)
    assert back["outcome"] == "changed" and account(db) == 1  # an operator, from its own key
    again = agents.set_lane_account(db, None, actor=OPERATOR, name="loop-lead", account_id=1)
    assert again["outcome"] == "unchanged"  # nothing written for the account it already has
    audits = db.query("SELECT actor_id FROM audit_entries WHERE action = 'lanes.account'")
    assert [a["actor_id"] for a in audits] == [OWNER_ID, "ops-lead"]
    for who in (OTHER_TEAM, STALE):  # another team's agent; a stale claim of the flag
        with pytest.raises(ApiError) as refused:
            agents.set_lane_account(db, None, actor=who, name="loop-lead", account_id=2)
        assert refused.value.status == 403 and refused.value.code == "not_your_team", who.id
    assert account(db) == 1  # a refusal changed nothing
    with pytest.raises(
        ApiError
    ) as plain:  # a lane that is neither a lead's nor an operator's is not this road's
        agents.set_lane_account(db, None, actor=OPERATOR, name="watcher", account_id=2)
    assert plain.value.status == 403
    for name, number in (("loop-lead", 99), ("press-lead", 1)):  # an unknown account; a codex lane
        with pytest.raises(ApiError) as bad:
            agents.set_lane_account(db, None, actor=OWNER, name=name, account_id=number)
        assert bad.value.status in (403, 409)
    # the checks: two folders signed in to the same organisation say so; only a fingerprint is kept
    account_checks.record_check(
        db, None, actor=OWNER, account_id=1, state="signed_in", org_key="a1b2c3d4e5f6"
    )
    account_checks.record_check(
        db, None, actor=OWNER, account_id=2, state="signed_in", org_key="a1b2c3d4e5f6"
    )
    seen = account_checks.checks(db)
    assert seen[1]["sameAs"] == [2] and seen[2]["sameAs"] == [1]
    assert set(seen[1]) == {"state", "checkedAt", "sameAs"}  # no fingerprint, no name leaves
    with pytest.raises(ApiError):  # a fingerprint is 12 hex characters, nothing else
        account_checks.record_check(
            db, None, actor=OWNER, account_id=2, state="signed_in", org_key="Acme"
        )
    # the road: recording needs the right to READ the account inventory (a human admin, or the lead's admin key)
    tmp = Path(tempfile.mkdtemp())
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "u",
        config_dir=Path(__file__).resolve().parents[3] / "config",
        watchdog_mode="off",
    )
    with TestClient(
        create_app(settings), base_url="http://localhost", headers={"origin": settings.public_url}
    ) as client:
        assert isinstance(client.app, FastAPI)
        body = {"state": "signed_in", "orgKey": "a1b2c3d4e5f6"}
        client.app.dependency_overrides[current_principal] = lambda: OWNER
        assert client.put("/api/claude-accounts/1/check", json=body).status_code == 200
        shown = client.get("/api/claude-accounts").json()["accounts"][0]["check"]
        assert set(shown) == {"state", "checkedAt", "sameAs"}
        client.app.dependency_overrides[current_principal] = lambda: (
            OPERATOR
        )  # an operator that may not read the inventory
        assert client.get("/api/claude-accounts").status_code == 403
        assert client.put("/api/claude-accounts/1/check", json=body).status_code == 403


class FakeApi:
    """The accounts as one key sees them: a human admin sees every folder, the crewhub lead's key none (CL-362)."""

    def __init__(self, folders: bool) -> None:
        self.folders = folders
        self.puts: list[str] = []

    def request(self, method: str, path: str, body: object = None) -> dict:
        if method == "PUT":
            self.puts.append(path)
            return {}
        if path == "/api/lanes":
            return {"lanes": []}
        shown = {1: None, 2: "/home/x/.claude-acme", 3: "/home/x/.claude-other"}
        return {
            "accounts": [
                {"id": n, "label": f"Account {n}", "configDir": shown[n] if self.folders else None}
                for n in (1, 2, 3)
            ]
        }


def test_an_account_the_key_cannot_check_is_named_counted_and_the_exit_code_says_so(
    capsys, monkeypatch
) -> None:
    """CL-362: with the lead's key only account 1 has a folder to look at; the others are NOT CHECKED, never a plain ok."""
    from argparse import Namespace

    from test_start_proof import load_crewhub

    cli = load_crewhub()
    monkeypatch.setattr(
        cli, "claude_account_facts", lambda folder: {"state": "unknown", "orgKey": None}
    )
    lead_view = FakeApi(folders=False)
    code = cli.cmd_accounts_check(lead_view, Namespace(json=False))
    out = capsys.readouterr().out
    assert code != 0 and lead_view.puts == ["/api/claude-accounts/1/check"]
    assert "NOT CHECKED: account 2" in out and "NOT CHECKED: account 3" in out
    assert "2 of 3 accounts were NOT checked" in out and "a person must run" in out
    code = cli.cmd_accounts_check(FakeApi(folders=False), Namespace(json=True))
    shown = json.loads(capsys.readouterr().out)
    assert (
        code != 0
        and shown["answer"] == "partial"
        and [n["id"] for n in shown["notChecked"]] == [2, 3]
    )
    admin_view = FakeApi(
        folders=True
    )  # a human admin sees every folder: all three are checked, a plain ok
    assert cli.cmd_accounts_check(admin_view, Namespace(json=False)) == 0
    assert len(admin_view.puts) == 3 and "NOT CHECKED" not in capsys.readouterr().out


def test_accounts_check_takes_the_leads_admin_key_through_the_real_key_choice(
    capsys, monkeypatch, tmp_path
) -> None:
    """CL-363: the command went through `main()`: the crewhub lead (CREWHUB_ADMIN only, an admin key file) is answered 200 by the admin key, an agent without one gets the sentence.
    Only the connection is fake; the key choice, the key file reading and the headers are the CLI's own. (The CL-330/362 tests handed `cmd_accounts_check` a fake api and so skipped it.)"""
    import secrets

    from test_start_proof import load_crewhub

    cli = load_crewhub()
    admin_key = "chl_" + secrets.token_urlsafe(32)
    agent_key = "chl_" + secrets.token_urlsafe(32)
    for name, key in (("admin-lead.key", admin_key), ("agent-lead.key", agent_key)):
        (tmp_path / name).write_text(key + "\n")
        (tmp_path / name).chmod(0o400)
    seen: list[tuple[str, str]] = []

    class Answer:
        def __init__(self, status: int, body: dict) -> None:
            self.status, self.raw = status, json.dumps(body).encode()

        def read(self, _n: int = 0) -> bytes:
            return self.raw

    class Conn:
        def __init__(self) -> None:
            self.auth = ""

        def request(self, method: str, path: str, body=None, headers=None) -> None:
            self.auth = (headers or {})["Authorization"]
            seen.append((method, self.auth.removeprefix("Bearer ")))

        def getresponse(self) -> Answer:
            if self.auth != "Bearer " + admin_key:
                err = {"error": {"code": "forbidden", "message": "Admin only"}}
                return Answer(403, err)
            return Answer(200, {"accounts": [{"id": 1, "label": "Main", "configDir": None}]})

        def close(self) -> None:
            pass

    monkeypatch.setattr(cli, "api_connection", lambda timeout: Conn())
    monkeypatch.setattr(cli, "claude_account_facts", lambda f: {"state": "unknown", "orgKey": None})
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("CREWHUB_LOGIN", raising=False)

    monkeypatch.delenv("CREWHUB_AGENT", raising=False)
    monkeypatch.setenv("CREWHUB_ADMIN", "lead")  # the lead's owner shell: only the admin name
    assert cli.main(["accounts", "check"]) == 0
    assert {key for _m, key in seen} == {
        admin_key
    } and "account 1 (Main)" in capsys.readouterr().out

    seen.clear()
    monkeypatch.delenv("CREWHUB_ADMIN")
    monkeypatch.setenv(
        "CREWHUB_AGENT", "worker"
    )  # no admin key file: the agent key, today's sentence
    (tmp_path / "agent-worker.key").write_text(agent_key + "\n")
    (tmp_path / "agent-worker.key").chmod(0o400)
    assert cli.main(["accounts", "check"]) != 0
    assert {key for _m, key in seen} == {agent_key}
    assert "crewhub accounts check` is for a human admin" in capsys.readouterr().err


def test_an_inventory_read_without_a_home_is_judged_against_the_installs_own_home(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CL-446: `home=` defaulted to a built-in home folder. Called without it, the parse and the export read use `agent_home()`."""
    from crewhub_loops.domain import export, inventory

    text = "| Account | Directory |\n|---|---|\n| 2 (x) | `~/.claude-x` |\n"
    texts = {inventory.TSV: "", inventory.MODELS_MD: text, inventory.NAMEPLATES: ""}
    for home in ("/home/other", "/Users/someone"):
        monkeypatch.setenv("CHL_AGENT_HOME", home)
        assert [a.config_dir for a in inventory.parse_models_md(text)[1]] == [f"{home}/.claude-x"]
        read = export.read_texts(texts, [], "2026-01-01T00:00:00.000Z")
        assert [a["config_dir"] for a in read.inventory.accounts] == [f"{home}/.claude-x"]


def test_the_operators_emergency_brake_stops_every_lane_wake_while_the_owners_switch_stays_nudge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CL-467 brake #1: CHL_LANE_WAKES_FORCE_OFF=1 with the switch on `nudge`: a blocked worker opens no wake (the alert is recorded as in observe), nothing is claimed or typed, /api/health says so for
    everybody and the switch is untouched. The same input WITHOUT the brake opens a wake (the control), so the test shows the brake and not an empty scenario. In memory."""
    from datetime import UTC, datetime, timedelta

    from crewhub_loops.contracts.lanes import LaneObservations, ObservedLane, ObservedSession
    from crewhub_loops.domain import deliveries, features, lanes

    root = Path(__file__).resolve().parents[3]
    now0 = datetime.now(UTC)
    offsets = {
        1: -45,
        2: -43,
        3: -11,
        4: -9,
    }  # seconds: past the 30 s startup grace, within the 60 s freshness, a second apart

    def batch(step: int) -> LaneObservations:
        at = (now0 + timedelta(seconds=offsets[step])).strftime("%Y-%m-%dT%H:%M:%SZ")

        def sees(name: str, status: str) -> ObservedLane:
            pane = "w1:p1" if name == "loop-lead" else "w1:p2"
            return ObservedLane(
                session="acme", name=name, pane=pane, status=status, seq=step, observed_at=at
            )  # type: ignore[arg-type]

        return LaneObservations(host="h1", sweep_at=at, sweep_ms=10, full=True, sessions=[ObservedSession(session="acme", ok=True)], lanes=[sees("loop-lead", "idle"), sees("loop-dev-1", "blocked")])  # fmt: skip

    def run(tmp: Path, brake: bool) -> tuple[list[tuple[str, str | None]], int, str, bool, bool]:
        if brake:
            monkeypatch.setenv("CHL_LANE_WAKES_FORCE_OFF", "1")
        else:
            monkeypatch.delenv("CHL_LANE_WAKES_FORCE_OFF", raising=False)
        settings = Settings(state_dir=tmp, db_path=Path(":memory:"), uploads_dir=tmp / "u", config_dir=root / "config", watchdog_mode="off")  # fmt: skip
        with TestClient(create_app(settings), base_url="http://localhost") as client:
            db = client.app.state.chl.db  # type: ignore[attr-defined]
            for step in (1, 2, 3, 4):
                lanes.ingest(db, None, "wiki-lead", batch(step), owner_user_id=OWNER_ID)
            alerts = [
                (r["state"], r["suppressed_reason"])
                for r in db.query(
                    "SELECT state, suppressed_reason FROM lane_alerts WHERE name = 'loop-dev-1'"
                )
            ]
            wakes = db.query_one("SELECT count(*) AS n FROM deliveries WHERE reason = 'lane'")["n"]
            stored = str(features.get_global_feature(db, features.LANE_WAKES).value)
            allowed = deliveries._mode_is_nudge(db)
            health = client.get("/api/health").json()
            return alerts, wakes, stored, allowed, health["laneWakesForcedOff"]

    with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
        control = run(Path(one), brake=False)
        braked = run(Path(two), brake=True)
    assert control[3] is True and control[4] is False and control[2] == "nudge"
    assert control[1] >= 1 and any(
        state != "suppressed" for state, _ in control[0]
    )  # without the brake the blocked lane wakes its lead
    alerts, wakes, stored, allowed, forced = braked
    assert stored == "nudge"  # the owner's switch is kept as it was
    assert forced is True  # one boolean in /api/health, for everybody (no principal here)
    assert wakes == 0 and allowed is False  # nothing opened, nothing claimable or typable
    assert alerts and all(
        state == "suppressed" and reason == "mode_observe" for state, reason in alerts
    )  # recorded, nobody woken
