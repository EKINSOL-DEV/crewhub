"""CL-853: with the project roles on, the first key of an agent that leads a project asks the owner's click. The real door, and the real `crewhub` commands talking to it
(only herdr, the screen and the doctor are the fakes of the start tests)."""

import argparse
import hashlib
import re
import secrets
from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.domain import owner_requests
from crewhub_loops.domain.agent_validation import agent_home
from owner_id import OWNER_ID
from test_real_door_roles_off import _switch
from test_real_door_roles_roads import on, owner  # noqa: F401  (fixtures)
from test_start_proof import Harness

HERE = "crewhub-loops"


def sentence(name: str) -> str:
    return (
        f"{name} leads a project, so its first key needs the owner's click. The owner opens a terminal of"
        ' their own and runs eval "$(crewhub login)" with a code from Settings > Terminals, then crewhub agent'
        f" start {name} --where space with the program, model, effort, session, folder and claude account the"
        " lead has now. In the web the owner approves the key, then a card that shows each value that would"
        " change, now and new; declining that card starts nothing."
    )


def digest() -> str:
    return hashlib.sha256(secrets.token_bytes(32)).hexdigest()


def keys(db: Any, name: str) -> list[str]:
    return [
        str(r["digest"])
        for r in db.query("SELECT digest FROM agent_keys WHERE agent_id=?", (name,))
    ]


def lead_is(db: Any, name: str) -> None:
    with db.write() as conn:
        conn.execute("UPDATE projects SET lead_id=? WHERE slug=?", (name, HERE))


@pytest.mark.parametrize(("position", "status"), [("true", 403), ('"log"', 201), ("false", 201)])
def test_the_first_key_of_a_lead_asks_the_click_only_with_the_roles_on(
    on: Any,  # noqa: F811
    position: str,
    status: int,
) -> None:
    db, admin = on.db, on.key("any", scope="admin")
    on.make_agent("shop-lead")
    lead_is(db, "shop-lead")
    _switch(db, position)
    before = db.query_one("SELECT count(*) AS n FROM audit_entries")["n"]
    answer = admin.post("/api/agents/shop-lead/keys", json={"digest": digest()})
    assert answer.status_code == status, answer.text
    assert len(keys(db, "shop-lead")) == (0 if status == 403 else 1)
    if status == 403:
        error = answer.json()["error"]
        assert (error["code"], error["message"]) == ("forbidden", sentence("shop-lead"))
        assert error["detail"] == {"reason": "owner_click"}
        assert db.query_one("SELECT count(*) AS n FROM audit_entries")["n"] == before


def test_every_other_key_stays_as_it_is(on: Any, owner: Any) -> None:  # noqa: F811
    db, admin = on.db, on.key("any", scope="admin")
    register = lambda who, name: who.post(f"/api/agents/{name}/keys", json={"digest": digest()})  # noqa: E731
    on.make_agent("fresh")
    assert register(admin, "fresh").status_code == 201  # it leads nothing
    lead_is(db, "fresh")
    assert register(admin, "fresh").status_code == 409  # not its first: the word of before
    on.make_agent("shop-lead")
    lead_is(db, "shop-lead")
    assert register(owner, "shop-lead").status_code == 201  # the owner's own session
    on.make_agent("old-lead")
    lead_is(db, "old-lead")
    with db.write() as conn:
        conn.execute("UPDATE projects SET archived_at='2026-01-01T00:00:00Z' WHERE slug=?", (HERE,))
    assert register(admin, "old-lead").status_code == 201  # only an archived project


class Terminal(Harness):
    """The start harness, with the server's answers from the real door instead of its own."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch, door: Any, name: str) -> None:
        super().__init__(tmp, monkeypatch, name)
        self.door, self.key_file = door, tmp / "secrets" / f"agent-{name}.key"
        self.key_file.unlink()  # it has none yet
        self.said: list[str] = []
        monkeypatch.setattr(self.cli, "err_line", self.said.append)

    def speaks_as(self, monkeypatch: pytest.MonkeyPatch, client: Any, login: bool = False) -> None:
        cli = self.cli

        def request(method: str, path: str, body: Any = None, *_a: Any, **_k: Any) -> Any:
            got = client.request(method, path, json=body)
            if got.status_code >= 400:
                raise cli.Api._raise(got.status_code, got.content)
            return got.json() if got.content else None

        self.client = argparse.Namespace(request=request, _auth_headers=lambda: {}, agent="any")
        monkeypatch.setattr(cli, "AdminApi", lambda *_a, **_k: self.client)
        monkeypatch.setattr(cli, "login_active", lambda: login)
        monkeypatch.setattr(cli, "login_api", lambda: (self.client, {}))

    def herdr(self, session: str, args: list[str], timeout: float = 30.0) -> Any:
        if args[:2] == ["agent", "prompt"]:  # the started lead runs `crewhub me` with its own key
            me = self.door.anonymous()
            me.headers["authorization"] = "Bearer " + self.key_file.read_text().strip()
            assert me.get("/api/auth/me").json()["principal"]["id"] == self.name
            self.reply = True
        return super().herdr(session, args, timeout)


@pytest.fixture
def terminal(on: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    monkeypatch.setenv("HOME", str(agent_home()))  # one computer: the server's home is the lead's

    def make(name: str) -> Terminal:
        from test_start_proof import load_crewhub

        made = Terminal(tmp_path, monkeypatch, on, name)
        monkeypatch.setattr(made.cli, "admin_request", _real_admin_request(load_crewhub, made.cli))
        return made

    return make


def _real_admin_request(load: Any, cli: Any) -> Any:
    """The product's own function, which the harness replaced, on the harness's module."""
    import sys
    import types

    real = load().admin_request
    sys.modules["crewhub"] = cli
    return types.FunctionType(real.__code__, cli.__dict__, "admin_request", real.__defaults__)


def arguments(name: str, where: str | None = "space") -> argparse.Namespace:
    return argparse.Namespace(
        name=name, kind="claude", model="opus", effort="medium", session="s1", pane=None, where=where,
        cwd=str(Path.home()), worker=False, message=None, ticket=None, allow_bare_folder=True,
        claude_config_dir=None, json=False, role=None, project=None, program_dir=None,
    )  # fmt: skip


@pytest.mark.parametrize("command", ["cmd_agent_start", "cmd_lead_new"])
def test_the_terminal_shows_the_whole_sentence_and_nothing_that_does_not_help(
    command: str,
    on: Any,  # noqa: F811
    terminal: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`agent start`, and a second try of `lead new` after a first one that made the agent and stopped before its key."""
    on.make_agent("shop-lead")
    lead_is(on.db, "shop-lead")
    with on.db.write() as conn:
        conn.execute("UPDATE agents SET herdr_session='s1' WHERE principal_id='shop-lead'")
    shell = terminal("shop-lead")
    shell.speaks_as(monkeypatch, on.key("any", scope="admin"))
    assert getattr(shell.cli, command)(None, arguments("shop-lead")) != 0
    assert capsys.readouterr().out == "not_your_team\n"
    assert shell.said[-1] == f"crewhub: {sentence('shop-lead')}"
    assert "--message" not in " ".join(shell.said)
    assert not shell.key_file.exists() and keys(on.db, "shop-lead") == [] and shell.calls == []


ACCOUNT = "/.claude-two"


def lane(db: Any) -> dict[str, Any]:
    """How the lead runs: its whole lane, without the pane it stands in and the count of its changes."""
    here = ("pane", "workspace", "revision")
    row = db.query_one("SELECT * FROM agent_lanes WHERE agent_id='shop-lead'")
    return {k: row[k] for k in row.keys() if k not in here}  # noqa: SIM118


def flags_of_the_guide() -> list[str]:
    """What the guide says to give the command, in its own words."""
    guide = (Path(__file__).parents[3] / "docs/cli-user-guide.md").read_text()
    (told,) = re.findall(r"`crewhub agent start shop-lead --where space`(.*?) approve", guide, re.S)
    return re.findall(r"`(--[a-z-]+)`", told)


def test_a_wizard_lead_whose_ten_minutes_passed_gets_its_key_by_the_owners_click(
    on: Any,  # noqa: F811
    owner: Any,  # noqa: F811
    terminal: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """From the wizard's click to a running lead, which is not on the defaults and stays as it was made."""
    db, host, home = on.db, on.host_key(), str(agent_home())
    folder = home + "/shop"
    Path(folder).mkdir(exist_ok=True)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CREWHUB_HERDR_SESSION", raising=False)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO claude_accounts (id, label, config_dir) VALUES (7, 'two', ?), (8, 'three', ?)",
            (home + ACCOUNT, home + "/.claude-three"),
        )
        conn.execute(
            "INSERT INTO host_reports (host_id, v, seq, os, arch, doctor_version, herdr_sessions, tailscale_serving,"
            " observed_at, received_at, content_sha256) VALUES (?, 2, 1, 'linux', 'x86_64', '1',"
            ' \'[{"name": "s1", "running": true}]\', 0, strftime(\'%Y-%m-%dT%H:%M:%fZ\'),'
            " strftime('%Y-%m-%dT%H:%M:%fZ'), 'x')",
            (host.host_id,),
        )
    fields = {
        "projectName": "Shop", "projectKey": "SHP", "projectSlug": "shop", "rootFolder": folder,
        "leadName": "shop-lead", "kind": "claude", "model": "sonnet", "effort": "high", "folder": folder,
        "session": "s1", "where": "space", "accountId": 7,
    }  # fmt: skip
    plan = owner.post("/api/leads/plan", json=fields).json()
    assert plan.get("problems") == [], plan
    made = owner.post("/api/leads", json={**fields, "planDigest": plan["digest"]})
    assert made.status_code == 201, made.text

    # the computer comes too late: no key, and the project has its lead
    starts = f"/api/hosts/{host.host_id}/lead-starts"
    (asked,) = host.get(starts).json()["requests"]
    assert asked["firstKey"] is True
    with db.write() as conn:
        conn.execute("UPDATE lead_start_requests SET first_key_until='2026-01-01T00:00:00Z'")
    late = host.post(f"{starts}/{asked['id']}/first-key", json={"digest": digest()})
    assert late.status_code == 403, late.text
    assert host.post(f"{starts}/{asked['id']}/answer", json={"answer": "no_key"}).status_code == 204
    assert db.query_one("SELECT lead_id FROM projects WHERE slug='shop'")["lead_id"] == "shop-lead"

    # the main agent tries, and hears where to go
    shell = terminal("shop-lead")
    shell.speaks_as(monkeypatch, on.key("any", scope="admin"))
    assert shell.cli.cmd_agent_start(None, arguments("shop-lead")) != 0
    assert shell.said[-1] == f"crewhub: {sentence('shop-lead')}"
    assert keys(db, "shop-lead") == [] and not shell.key_file.exists()
    made_as = lane(db)
    values = {
        "--kind": "claude", "--model": "sonnet", "--effort": "high", "--session": "s1",
        "--cwd": folder, "--claude-config-dir": home + ACCOUNT,
    }  # fmt: skip

    # the owner follows that sentence in a terminal of their own, with the flags of the guide
    clicked: list[str] = []
    lines: dict[str, str] = {}
    declines: list[str] = []

    def click(_seconds: float) -> None:
        owner_requests._polls.clear()  # the wait between two reads has passed
        for row in db.query("SELECT id, operation FROM owner_requests WHERE state='pending'"):
            assert (keys(db, "shop-lead") == []) is (row["operation"] == "lead.key")
            word = "decline" if row["operation"] in declines else "approve"
            answer = owner.post(f"/api/owner-requests/{row['id']}/{word}")
            assert answer.status_code == 200, answer.text
            clicked.append(row["operation"])
            lines.clear()
            lines.update(
                {
                    x["name"]: x.get("full", x["value"])
                    for x in answer.json()["request"]["card"]["lines"]
                }
            )

    monkeypatch.setattr(shell.cli, "_sleep", click)
    shell.speaks_as(monkeypatch, on.login(owner), login=True)
    capsys.readouterr()
    line = ["agent", "start", "shop-lead", "--where", "space"]
    line += [w for flag in flags_of_the_guide() for w in (flag, values[flag])]

    parser = shell.cli.build_parser()

    def start(words: list[str]) -> str:
        shell.cli.cmd_agent_start(None, parser.parse_args(words))
        shell.seated.clear()
        return capsys.readouterr().out

    # a value that is left out or wrong stands on the card; a No starts nothing and changes nothing
    declines.append("lane.set")
    read: dict[str, str] = {}

    def differs(flag: str, name: str, becomes: str, given: str | None = None) -> None:
        at, begun = line.index(flag), len(shell.calls)
        words = [*line[:at], *([] if given is None else [flag, given]), *line[at + 2 :]]
        assert start(words) == "no_lane\n"
        assert lane(db) == made_as and (lines[f"{name} now"], lines[f"{name} becomes"]) == (
            values[flag],
            becomes,
        )
        assert {n for n in lines if n.endswith(" now")} == {f"{name} now", "Pane now"}
        assert ["agent", "start"] not in [c[:2] for c in shell.calls[begun:]]
        read[flag] = lines[f"{name} now"]

    monkeypatch.chdir(home)
    differs("--model", "Model", "opus", given="opus")
    assert clicked == ["lead.key", "lane.set"] and len(keys(db, "shop-lead")) == 1
    differs("--effort", "Effort", "medium")
    differs("--cwd", "Folder", home)
    differs("--claude-config-dir", "Claude account", "the standard account")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", home + "/.claude-three")
    differs("--claude-config-dir", "Claude account", home + "/.claude-three")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    for flag in ("--kind", "--model"):
        at = line.index(flag)
        with pytest.raises(SystemExit):
            start([*line[:at], *line[at + 2 :]])
    at = line.index("--session")
    with pytest.raises(shell.cli.CliError, match="session"):
        start([*line[:at], *line[at + 2 :]])

    # a lead that did not start in a space: the card says that too
    with db.write() as conn:
        conn.execute("UPDATE agent_lanes SET placement='tab' WHERE agent_id='shop-lead'")
    assert start(line) == "no_lane\n"
    assert {n for n in lines if n.endswith(" now")} == {"Pane now", "Where it starts now"}
    with db.write() as conn:
        conn.execute("UPDATE agent_lanes SET placement='space' WHERE agent_id='shop-lead'")

    # again, with the values that the cards showed: the lead runs, exactly as it was made
    declines.clear()
    again = [read.get(line[at - 1], word) for at, word in enumerate(line)]
    assert start(again) == "ok\n", shell.said
    assert clicked.count("lead.key") == 1  # the key was given once, before the first No
    assert [n for n in lines if n.endswith(" now")] == ["Pane now"]
    assert lane(db) == made_as
    key = shell.key_file.read_text().strip()
    assert keys(db, "shop-lead") == [hashlib.sha256(key.encode()).hexdigest()]
    audit = db.query_one(
        "SELECT actor_id FROM audit_entries WHERE action='keys.register' AND target_id='shop-lead'"
    )
    assert audit["actor_id"] == OWNER_ID
