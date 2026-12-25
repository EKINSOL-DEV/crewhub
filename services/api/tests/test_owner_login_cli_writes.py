"""CL-246 piece B, slice 3: the owner's login carries lead.new, lead.key, lane.set and agent.remove through owner requests, and the setup reads through the typed contexts. A stub of the server's
contract (FakeOwner); the herdr, the screen and the doctor are the fakes of the other start tests. Nothing real."""

import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from test_setup_space import LEAD, POSTMAN, World
from test_start_proof import Harness


class FakeOwner:
    """The server side of the contract, as far as the CLI sees it."""

    def __init__(self, cli: Any, secrets: Path | None = None) -> None:
        self.cli, self.secrets = cli, secrets
        self.agents: dict[str, dict[str, Any]] = {}
        self.requests: list[dict[str, Any]] = []
        self.decline = False
        self.pane_error: str | None = None
        self.execute_error: Any = (
            None  # raised by execute AFTER it committed (committed=True) or not
        )
        self.committed = False
        self.poll_consumed = (
            False  # another call of this login carried it out: a poll finds it consumed
        )
        self.submit_error: Any = None  # raised before there is a card
        self.lost_card = False  # it was made, and is not found any more
        self.events: list[str] = []
        self.panes: list[tuple[str, str]] = []
        self.key_digests: dict[str, str] = {}

    def err(self, status: int, code: str) -> Any:
        return self.cli.CliError(f"{code}: x", 1, None, status)

    def request(self, method: str, path: str, body: Any = None, timeout: float = 30.0) -> Any:
        route, _, query = path.partition("?")
        if route == "/api/cli-logins/me":
            return {"loginId": "cl_1", "label": "t", "expiresAt": "2099-01-01T00:00:00Z"}
        name = query.split("=", 1)[1] if "=" in query else ""
        if route == "/api/owner-requests/context/crewhub-lead":
            return {"name": LEAD}
        if route == "/api/owner-requests/context/agent":
            found = self.agents.get(name) or {"name": name, "exists": False}
            return {
                **found,
                "laneExists": bool(found.get("lane")) or found.get("laneExists", False),
            }
        if (
            route == "/api/owner-requests/context/lane-program-dir"
        ):  # CL-744: any lane, no folder here
            lane = self.agents.get(name, {}).get("laneExists") or bool(
                self.agents.get(name, {}).get("lane")
            )
            return {
                "name": name,
                "lane": lane,
                "kind": "claude" if lane else None,
                "programDir": None,
            }
        if route == "/api/owner-requests/context/key-use":
            return {
                "name": name,
                "lastUsedAt": "t1" if self.agents.get(name, {}).get("everKeyed") else None,
                "liveKeys": 1 if self.agents.get(name, {}).get("everKeyed") else 0,
            }
        if (method, route) == ("POST", "/api/owner-requests"):
            if self.submit_error is not None:
                raise self.submit_error
            if (
                "keyDigest" in body["payload"]
            ):  # the digest of the key FILE that is there at submit time, and only the digest
                key = (self.secrets / f"agent-{body['payload']['name']}.key").read_text()
                assert body["payload"]["keyDigest"] == hashlib.sha256(
                    key.strip().encode()
                ).hexdigest() and key.strip() not in repr(body)
            self.requests.append({"id": f"or_{len(self.requests) + 1}", "state": "pending", **body})
            return {
                "request": {
                    "id": self.requests[-1]["id"],
                    "state": "pending",
                    "card": {"title": f"{body['operation']} {body['payload']['name']}"},
                }
            }
        found = [r for r in self.requests if route.startswith(f"/api/owner-requests/{r['id']}")]
        if not found or self.lost_card:
            raise self.err(404, "not_found")
        record = found[0]
        if route.endswith("/pane"):
            if self.pane_error:
                raise self.err(409, self.pane_error)
            self.panes.append((record["id"], body["pane"]))
            return {"laneId": "ln_1", "revision": 2, "pane": body["pane"]}
        if route.endswith("/execute"):
            op, payload = record["operation"], record["payload"]
            if self.execute_error is None or self.committed:
                if op in ("lead.new", "lead.key"):
                    self.agents[payload["name"]] = {
                        "name": payload["name"],
                        "exists": True,
                        "role": "lead",
                        "plain": True,
                        "everKeyed": True,
                        "lane": None,
                    }
            if self.execute_error is not None:
                if self.committed:
                    record["state"] = "consumed"
                elif str(self.execute_error).startswith("request_stale"):
                    record["state"] = "expired"  # as the server does with such a card
                raise self.execute_error
            if op == "agent.remove":
                self.agents.pop(payload["name"], None)
            return {
                "requestId": record["id"],
                "result": {"removed": ["agent"], "revokedKeys": 0}
                if op == "agent.remove"
                else {"panePending": op == "lead.new"},
            }
        self.events.append(f"request:{record['operation']}")
        if self.poll_consumed and record["operation"] in ("lead.new", "lead.key"):
            record["state"] = "consumed"
            self.agents[record["payload"]["name"]] = {
                "name": record["payload"]["name"],
                "exists": True,
                "role": "lead",
                "plain": True,
                "everKeyed": True,
                "lane": None,
            }
        return {
            "request": {
                "id": record["id"],
                "state": record["state"]
                if record.get("state") in ("consumed", "expired")
                else "declined"
                if self.decline
                else "approved",
                "card": {"title": "t"},
            }
        }


def wire(monkeypatch: pytest.MonkeyPatch, cli: Any, owner: FakeOwner) -> None:
    api = SimpleNamespace(request=owner.request, _auth_headers=lambda: {})
    monkeypatch.setenv(
        "CREWHUB_LOGIN", "/dummy"
    )  # `admin_name()` refuses while a login is active: the admin road is never reached
    monkeypatch.setattr(cli, "_sleep", lambda _s: None)
    monkeypatch.setattr(cli, "login_active", lambda: True)
    monkeypatch.setattr(cli, "login_api", lambda: (api, {}))
    monkeypatch.setattr(cli, "admin_request", lambda a, m, p, b=None: a.request(m, p, b))
    monkeypatch.setattr(
        cli, "AdminApi", lambda *_a, **_k: pytest.fail("the admin road was reached")
    )


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_new_lead_is_a_request_with_only_its_digest_the_pane_is_recorded_once_and_a_decline_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = Harness(tmp_path / "a", monkeypatch, "boing")
    secrets = tmp_path / "a" / "secrets"
    (secrets / "agent-boing.key").unlink()  # the lead is new: no key file yet
    owner = FakeOwner(h.cli, secrets)
    wire(monkeypatch, h.cli, owner)
    h.reply = True
    h.agents = [{"name": "boss", "pane_id": "w3:p1", "workspace_id": "w3"}]
    word, detail, facts = h.start(pane=None, where="space")
    assert word == "ok", detail
    (request,) = owner.requests
    assert (
        request["operation"] == "lead.new"
        and request["payload"]["where"] == "space"
        and request["payload"]["effort"] == "medium"
        and (secrets / "agent-boing.key").stat().st_mode & 0o777 == 0o400
    )
    assert owner.panes == [
        ("or_1", facts["pane"])
    ]  # the pane of the empty lane, recorded through the request, once
    started = next(i for i, c in enumerate(h.calls) if c[:2] == ["agent", "start"])
    assert (
        [c[:2] for c in h.calls[:started]]
        == [
            ["workspace", "create"],
            ["tab", "rename"],  # CL-538: the new workspace's first tab gets the lead's name too
            ["pane", "run"],
        ]
    )  # only the pane was made (and its tab labelled), then (CL-355) the ONE chain `cd <folder> && ... && echo marker`, right before the start; nothing else was typed
    declined = Harness(tmp_path / "b", monkeypatch, "boing")
    refuser = FakeOwner(declined.cli, tmp_path / "b" / "secrets")
    (tmp_path / "b" / "secrets" / "agent-boing.key").unlink()
    refuser.decline = True
    wire(monkeypatch, declined.cli, refuser)
    with pytest.raises(declined.cli.CliError, match="declined it in the web"):
        declined.start(pane=None, where="space")
    assert (
        not (tmp_path / "b" / "secrets" / "agent-boing.key").exists() and declined.calls == []
    )  # the key file of a declined lead.new is gone; no pane, no typing


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_an_existing_lead_gets_its_key_and_lane_by_request_and_a_declined_lane_writes_and_starts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = Harness(tmp_path, monkeypatch, "boing")
    secrets = tmp_path / "secrets"
    (secrets / "agent-boing.key").unlink()
    owner = FakeOwner(h.cli, secrets)
    owner.agents["boing"] = {
        "name": "boing",
        "exists": True,
        "role": "lead",
        "plain": True,
        "everKeyed": False,
        "lane": {"id": "ln_1", "session": "s1", "kind": "claude", "pane": None, "revision": 1},
    }
    wire(monkeypatch, h.cli, owner)
    h.reply = True
    word, detail, _ = h.start(pane="w1:p1")
    assert word == "ok", detail
    assert [r["operation"] for r in owner.requests] == [
        "lead.key",
        "lane.set",
    ]  # the key first, then the lane (the pane is known)
    assert owner.requests[1]["payload"]["pane"] == "w1:p1" and set(
        owner.requests[1]["payload"]
    ) == {"name", "session", "pane", "kind", "model", "effort", "cwd", "where", "accountId"}
    again = Harness(
        tmp_path / "again", monkeypatch, "boing"
    )  # keyed already: no key request, only the lane
    keyed = FakeOwner(again.cli)
    keyed.agents["boing"] = {**owner.agents["boing"], "everKeyed": True}
    keyed.decline = True
    wire(monkeypatch, again.cli, keyed)
    word, detail, _ = again.start(pane="w1:p1")
    assert (
        word == "no_lane" and "declined it in the web" in detail and "pane w1:p1 is empty" in detail
    )
    assert [r["operation"] for r in keyed.requests] == ["lane.set"] and not any(
        c[:2] == ["agent", "start"] for c in again.calls
    )  # nothing was started


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_the_pane_that_cannot_be_recorded_and_the_contract_errors_are_one_sentence_each(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = Harness(tmp_path, monkeypatch, "boing")
    secrets = tmp_path / "secrets"
    (secrets / "agent-boing.key").unlink()
    owner = FakeOwner(h.cli, secrets)
    owner.pane_error = "request_stale"
    wire(monkeypatch, h.cli, owner)
    word, detail, _ = h.start(pane="w1:p1")
    assert (
        word == "no_lane"
        and "exists without a pane" in detail
        and "something changed while you waited" in detail
    )
    assert not any(c[:2] == ["agent", "start"] for c in h.calls)
    cli = h.cli
    for code, status, words in (
        ("not_your_team", 403, "only do this for a plain lead"),
        ("exists", 409, "already exists"),
        ("conflict", 409, "already has a key"),
        ("authority_files", 409, "belong to its files"),
        ("request_stale", 409, "something changed while you waited"),
        ("too_many_attempts", 429, "too many tries on this request"),
    ):
        assert words in str(cli.owner_error(cli.CliError(f"{code}: x", 1, None, status)))


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_agent_remove_is_a_request_after_the_herdr_look_and_setup_reads_through_the_contexts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "hidden").mkdir()
    hidden = World(tmp_path / "hidden", monkeypatch, sessions={"s1": {}}, stub=False)
    seer = FakeOwner(
        hidden.crewhub
    )  # the flagged lead and the postman already have lanes: the context says THAT (laneExists) and hides the details
    seer.agents[LEAD] = {
        "name": LEAD,
        "exists": True,
        "role": "lead",
        "plain": False,
        "lane": None,
        "laneExists": True,
    }
    seer.agents[POSTMAN] = {
        "name": POSTMAN,
        "exists": True,
        "role": "router",
        "plain": False,
        "lane": None,
        "laneExists": True,
    }
    wire(monkeypatch, hidden.crewhub, seer)
    steps = hidden.setup("s1")
    assert (
        any(s["answer"] == "lane_exists" for s in steps) and seer.requests == []
    )  # no fresh-lane request that production would refuse
    assert not [
        c for c in hidden.calls() if c[:2] in (["workspace", "create"], ["pane", "split"])
    ]  # and no pane made for it
    (tmp_path / "w").mkdir()
    w = World(tmp_path / "w", monkeypatch, sessions={"s1": {}}, stub=False)
    cli = w.crewhub
    owner = FakeOwner(cli)
    owner.agents[POSTMAN] = {
        "name": POSTMAN,
        "exists": True,
        "role": "router",
        "plain": False,
        "lane": None,
    }
    owner.agents[LEAD] = {
        "name": LEAD,
        "exists": True,
        "role": "lead",
        "plain": False,
        "lane": None,
    }
    wire(monkeypatch, cli, owner)
    steps = w.setup()
    assert [s["answer"] for s in steps if s["answer"] != "ok"] == [], steps
    assert (
        [r["operation"] for r in owner.requests] == ["lane.set", "lane.set"]
    )  # the first lanes of the crewhub lead and the postman, by request; the keys are the installer's
    owner.agents["gone"] = {
        "name": "gone",
        "exists": True,
        "role": "lead",
        "plain": True,
        "lane": {"id": "ln_9", "session": "s1", "kind": "claude", "pane": "w1:p1", "revision": 1},
    }
    monkeypatch.setattr(cli, "herdr_agent_entry", lambda _s, _n: {"name": "gone"})
    word, detail, _ = cli.agent_remove(SimpleNamespace(name="gone"))
    assert (
        word == "in_use" and "running in herdr session s1" in detail and len(owner.requests) == 2
    )  # herdr first: no request
    monkeypatch.setattr(cli, "herdr_agent_entry", lambda _s, _n: None)
    assert (
        cli.agent_remove(SimpleNamespace(name="gone"))[0] == "ok"
        and owner.requests[-1]["operation"] == "agent.remove"
    )
    assert "gone" not in owner.agents and sys.modules.get("crewhub") is cli
    # CL-945: the agent is gone. Whether something of its removal is left, only the server knows
    asked = len(owner.requests)
    word, detail, _ = cli.agent_remove(SimpleNamespace(name="gone"))
    assert (word, len(owner.requests)) == ("ok", asked + 1) and "gone removed" in detail
    owner.submit_error = owner.err(404, "not_found")
    word, detail, _ = cli.agent_remove(SimpleNamespace(name="gone"))
    assert word == "ok" and "knows no removal of it to finish: nothing to remove" in detail
    owner.submit_error = owner.err(429, "too_many_requests")
    with pytest.raises(cli.CliError, match="is unfinished is not known, and nothing was changed"):
        cli.agent_remove(SimpleNamespace(name="gone"))
    owner.submit_error = None
    owner.lost_card = True  # that is no "nothing to remove"
    with pytest.raises(cli.CliError, match="not_found"):
        cli.agent_remove(SimpleNamespace(name="gone"))


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_an_execute_whose_answer_is_lost_keeps_the_key_until_the_request_is_looked_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results = {}
    for case, (_error, committed) in {
        "committed": (None, True),
        "unknown": (None, False),
        "refused": (None, False),
        "used": (None, True),
        "polled": (None, False),
    }.items():
        h = Harness(tmp_path / case, monkeypatch, "boing")
        secrets = tmp_path / case / "secrets"
        (secrets / "agent-boing.key").unlink()
        owner = FakeOwner(h.cli, secrets)
        h.reply = True
        owner.committed = committed
        if case == "refused":
            owner.execute_error = h.cli.CliError(
                "request_stale: x", 1, None, 409
            )  # a definitive answer: nothing was written
        elif case == "used":
            owner.execute_error = h.cli.CliError(
                "request_used: x", 1, None, 409
            )  # carried out before, by another call
        elif case == "polled":
            owner.poll_consumed = (
                True  # the poll already finds it consumed: executed, not "not executed"
            )
        else:
            owner.execute_error = h.cli.CliError(
                "cannot reach the API", 1, None, None
            )  # no answer at all: the write may have been committed
        wire(monkeypatch, h.cli, owner)
        try:
            results[case] = h.start(pane="w1:p1")[0]
        except h.cli.CliError as exc:
            results[case] = str(exc)
        results[case + "-key"] = (secrets / "agent-boing.key").exists()
    assert all(
        results[c] == "ok" and results[c + "-key"] for c in ("committed", "used", "polled")
    )  # it WAS carried out (answer lost, request_used, or found consumed): the key stays, the start goes on
    assert (
        "could not tell whether the owner's approval was carried out" in results["unknown"]
        and results["unknown-key"]
    )  # kept: a first key cannot be repaired
    assert (
        "something changed while you waited" in results["refused"] and not results["refused-key"]
    )  # a definitive refusal: removed


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_setup_with_a_login_touches_nothing_before_the_login_is_valid_and_installs_the_skill_after_the_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "bad").mkdir()
    bad = World(tmp_path / "bad", monkeypatch, sessions={}, stub=False)
    monkeypatch.setenv("CREWHUB_LOGIN", "/dummy")
    monkeypatch.setattr(bad.crewhub, "login_active", lambda: True)

    def broken() -> Any:
        raise bad.crewhub.CliError("this login has ended", bad.crewhub.EXIT_AUTH)

    monkeypatch.setattr(bad.crewhub, "login_api", broken)
    with pytest.raises(bad.crewhub.CliError, match="this login has ended"):
        bad.setup()
    assert (
        bad.calls() == [] and not (bad.work / ".claude").exists()
    )  # no herdr call, no server, no skill: nothing local was touched
    (tmp_path / "gone").mkdir()
    gone = World(
        tmp_path / "gone", monkeypatch, sessions={}, stub=False
    )  # the session is not running: a login never starts one
    owner = FakeOwner(gone.crewhub)
    wire(monkeypatch, gone.crewhub, owner)
    steps = gone.setup("s1")
    assert (
        steps[-1]["answer"] == "no_herdr"
        and "starts no session" in steps[-1]["detail"]
        and all(c[:2] == ["session", "list"] for c in gone.calls())
    )
    (tmp_path / "w").mkdir()
    w = World(tmp_path / "w", monkeypatch, sessions={"s1": {}}, stub=False)
    cli = w.crewhub
    owner = FakeOwner(cli)
    owner.agents[LEAD] = {
        "name": LEAD,
        "exists": True,
        "role": "lead",
        "plain": False,
        "lane": None,
    }
    owner.agents[POSTMAN] = {
        "name": POSTMAN,
        "exists": True,
        "role": "router",
        "plain": False,
        "lane": None,
    }
    wire(monkeypatch, cli, owner)
    real_skill, real_call = cli.install_lead_skill, cli.herdr_call
    monkeypatch.setattr(
        cli,
        "install_lead_skill",
        lambda k, c, **kw: (owner.events.append("skill"), real_skill(k, c, **kw))[1],
    )
    monkeypatch.setattr(
        cli,
        "herdr_call",
        lambda s, a, *r, **k: (
            owner.events.append("agent-start") if a[:2] == ["agent", "start"] else None,
            real_call(s, a, *r, **k),
        )[1],
    )
    monkeypatch.setattr(
        cli,
        "herdr_call",
        lambda s, a, *r, **k: (
            owner.events.append("export")
            if a[:2] == ["pane", "run"]
            else owner.events.append("agent-start")
            if a[:2] == ["agent", "start"]
            else None,
            real_call(s, a, *r, **k),
        )[1],
    )
    steps = w.setup("s1")
    assert [s["answer"] for s in steps if s["answer"] != "ok"] == [], steps
    assert all(
        c["env"] == [] for c in w.config()["created"]
    )  # the prerequisite panes carry NO agent configuration
    assert owner.events.index("request:lane.set") < owner.events.index(
        "export"
    )  # the agent's variables are exported only after a request was carried out
    first = owner.events.index("agent-start")
    assert (
        owner.events.index("request:lane.set") < owner.events.index("skill") < first
    )  # the skill waits for the carried-out request and comes before the start
    installed = w.work / ".claude" / "skills" / "crewhub-lead" / "SKILL.md"
    installed.write_text("an edit\n")
    again = w.setup(
        "s1"
    )  # the lead runs now: with a login a file is written only after an approved request
    assert (
        any(
            "not refreshed: with a login a file is written only after an approved request"
            in s["detail"]
            for s in again
        )
        and installed.read_text() == "an edit\n"
    )


def test_an_owner_request_never_carries_a_null_account_for_a_claude_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-388: `lead.new` and `lane.set` send a folder as it is, the standard account by NUMBER for a claude lane without a folder, and `accountDir: null` only for another program."""
    h = Harness(tmp_path, monkeypatch, "boing")
    fields = h.cli.owner_account_fields
    assert fields("claude", "/home/x/.claude-two") == {"accountDir": "/home/x/.claude-two"}
    assert fields("claude", None) == {"accountId": 1} and fields("claude", "") == {"accountId": 1}
    assert fields("codex", None) == {"accountDir": None}
    assert "accountDir" not in fields("claude", None)
