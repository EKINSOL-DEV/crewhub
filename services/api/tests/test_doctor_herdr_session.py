"""CL-578.1 (the coordinator's read of #1667): `herdr status` answers for ONE session ($HERDR_SESSION, else the default), so the doctor asks it about the session it
checks. A named session that runs is ok while another session's server is stopped; that check is the one setup's doctor step stops on. In memory: herdr is a fake."""

import json
from types import ModuleType

import pytest

from test_start_proof import load_crewhub

HERDR = "/fake/bin/herdr"


@pytest.fixture(scope="module")
def cli() -> ModuleType:
    return load_crewhub()


def status(running: bool) -> str:
    server = (
        {
            "running": True,
            "version": "0.9.0",
            "protocol": 22,
            "compatible": True,
            "restart_needed": False,
        }
        if running
        else {
            "running": False,
            "version": None,
            "protocol": None,
            "compatible": None,
            "restart_needed": False,
        }
    )
    return json.dumps({"client": {"version": "0.9.0", "protocol": 22}, "server": server})


def test_a_named_session_that_runs_is_ok_while_the_default_server_is_stopped(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[list[str]] = []
    answers = {
        (HERDR, "--session", "work", "status", "--json"): status(
            True
        ),  # the session the doctor checks: its server runs
        (HERDR, "status", "--json"): status(False),  # the default session: its server is stopped
        (HERDR, "session", "list", "--json"): json.dumps(
            {"sessions": [{"name": "work", "running": True}, {"name": "default", "running": False}]}
        ),
    }

    def probe(argv: list[str], *a: object, **k: object) -> tuple[int, str, str]:
        asked.append(list(argv))
        out = answers[tuple(argv)]
        return 0, out, out

    monkeypatch.setattr(cli, "HOST_WATCH_RULE", False)
    monkeypatch.setattr(cli, "find_program", lambda name: HERDR if name == "herdr" else None)
    monkeypatch.setattr(cli, "_probe", probe)
    named = cli._look_herdr(
        "work", status=True
    )  # what run_doctor gives `crewhub doctor --session work` and setup's step
    assert named.answer == "ok" and "server 0.9.0 running" in named.detail
    assert asked[0] == [HERDR, "--session", "work", "status", "--json"]
    assert (
        cli._look_herdr(None, status=True).answer == "no_herdr"
    )  # no session named: the default's stopped server, as before
    # setup's doctor step stops on the first check of run_doctor that is not ok: with the machine's other checks ok, it goes on
    for look in ("_look_python", "_look_command", "_look_api", "_look_key"):
        monkeypatch.setattr(cli, look, lambda *a, _n=look, **k: cli.Check(_n, "ok", ""))
    monkeypatch.setattr(cli, "_look_program", lambda kind: cli.Check(kind, "ok", ""))
    monkeypatch.setattr(cli, "_look_login", lambda kind, *a: cli.Check(f"{kind} login", "ok", ""))
    assert [c.answer for c in cli.run_doctor(("claude",), None, "work") if c.answer != "ok"] == []
