"""CL-246 piece B: the owner's terminal login in the CLI, against a stub transport (the contract of slice 2). No real tool, no real wait."""

import importlib.util
import json
import os
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

TOKEN = "chp_" + "A" * 43
CODE = "K7QF-3WMD-XZ4P"


def ends(minutes: int = 30) -> str:
    return (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


@pytest.fixture
def login_tmp(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Keep the CLI's 200-character export limit independent of the test name."""
    return tmp_path_factory.mktemp("cli")


class World:
    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        spec = importlib.util.spec_from_file_location(
            "crewhub", Path(__file__).resolve().parents[3] / "clients" / "crewhub.py"
        )
        assert spec is not None and spec.loader is not None
        self.cli = cli = importlib.util.module_from_spec(spec)
        sys.modules["crewhub"] = cli
        spec.loader.exec_module(cli)
        run = tmp / "run"
        run.mkdir(mode=0o700)
        for variable in [*os.environ]:
            if variable.startswith(("CREWHUB_", "HERDR_")):
                monkeypatch.delenv(variable, raising=False)
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
        monkeypatch.setenv("TMPDIR", str(run))
        monkeypatch.setenv("CREWHUB_SOCKET", str(tmp / "api.sock"))
        self.calls: list[tuple[str, str, str, Any, dict[str, str]]] = []
        self.answers: dict[tuple[str, str], Any] = {}
        self.told: list[str] = []
        self.polls_pending = 0
        monkeypatch.setattr(
            cli.Api,
            "request",
            lambda api, method, path, body=None, timeout=30.0: self.request(
                api, method, path, body, timeout
            ),
        )
        monkeypatch.setattr(cli, "_stdin_is_tty", lambda: True)
        monkeypatch.setattr(cli, "_sleep", lambda _s: None)
        monkeypatch.setattr(cli, "err_line", self.told.append)
        monkeypatch.setattr("getpass.getpass", lambda _prompt="": CODE)
        monkeypatch.setattr(
            cli, "AdminApi", lambda *_a, **_k: pytest.fail("the admin road was reached")
        )
        self.monkeypatch = monkeypatch

    def request(
        self, api: Any, method: str, path: str, body: Any = None, timeout: float = 30.0
    ) -> Any:
        self.calls.append((type(api).__name__, method, path, body, api._auth_headers()))
        answer = self.answers.get((method, path.split("?")[0]))
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            return answer(path, body)
        return answer

    def login(self, capsys: pytest.CaptureFixture[str]) -> str:
        self.answers[("POST", "/api/cli-logins/redeem")] = {
            "loginId": "cl_1",
            "token": TOKEN,
            "expiresAt": ends(),
            "label": "mac ttys001",
        }
        assert self.cli.cmd_login(None, SimpleNamespace(what=None)) == 0
        line = capsys.readouterr().out.strip()
        assert line.startswith("export CREWHUB_LOGIN=")
        self.monkeypatch.setenv("CREWHUB_LOGIN", line.split("=", 1)[1])
        return line

    def error(self, status: int, code: str, message: str = "x") -> Any:
        return self.cli.CliError(f"{code}: {message}", self.cli.EXIT_ERROR, None, status)


def test_login_keeps_the_token_in_a_private_file_and_prints_only_the_export_line(
    login_tmp: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    w = World(login_tmp, monkeypatch)
    line = w.login(capsys)
    path = Path(line.split("=", 1)[1])
    assert (
        stat.S_IMODE(path.stat().st_mode) == 0o600
        and stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        and json.loads(path.read_text())["token"] == TOKEN
    )
    assert (
        w.calls[0][0] == "AnonymousApi" and w.calls[0][4] == {} and w.calls[0][3]["code"] == CODE
    )  # the redeem carries no credential
    assert TOKEN not in line and not any(TOKEN in t for t in w.told)  # the token is never printed
    w.answers[("GET", "/api/cli-logins/me")] = {
        "loginId": "cl_1",
        "label": "mac ttys001",
        "expiresAt": ends(30),
    }
    assert w.cli.cmd_login(None, SimpleNamespace(what="status")) == 0
    assert "logged in as mac ttys001 (cl_1); ends in " in capsys.readouterr().out and w.calls[-1][
        4
    ] == {"Authorization": "Bearer " + TOKEN}
    w.answers[("POST", "/api/cli-logins/me/revoke")] = None  # slice 3: ends only this login
    assert w.cli.cmd_logout(None, SimpleNamespace()) == 0 and not path.exists()
    assert (
        capsys.readouterr().out.strip() == "unset CREWHUB_LOGIN"
        and "ended on the server too" in w.told[-1]
    )
    monkeypatch.delenv("CREWHUB_LOGIN")  # the shell did what `unset` told it
    w.login(capsys)
    w.answers[("POST", "/api/cli-logins/me/revoke")] = w.error(
        404, "not_found"
    )  # an older server: the file still goes, honestly
    assert (
        w.cli.cmd_logout(None, SimpleNamespace()) == 0
        and "stays valid there until it expires" in w.told[-1]
    )


def test_a_login_that_cannot_be_used_stops_with_one_sentence_and_never_falls_back_to_the_admin_road(
    login_tmp: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    w = World(login_tmp, monkeypatch)
    cli = w.cli
    monkeypatch.setenv(
        "CREWHUB_ADMIN", "boss"
    )  # the legacy road is available, and must NOT be used
    args = SimpleNamespace(project="alpha", lead="boing", json=False)
    path = Path(w.login(capsys).split("=", 1)[1])
    good = path.read_text()
    breakages = {
        "gone": lambda: path.unlink(),
        "expired": lambda: path.write_text(json.dumps({**json.loads(good), "expiresAt": ends(-1)})),
        "mode": lambda: (path.write_text(good), path.chmod(0o644)),
        "malformed": lambda: (path.write_text("{not json"), path.chmod(0o600)),
        "other api": lambda: (
            path.write_text(json.dumps({**json.loads(good), "api": "elsewhere"})),
            path.chmod(0o600),
        ),
        "link": lambda: (path.unlink(missing_ok=True), path.symlink_to(login_tmp / "target")),
        "naive expiry": lambda: (
            path.write_text(json.dumps({**json.loads(good), "expiresAt": "2099-01-01T00:00:00"})),
            path.chmod(0o600),
        ),
        "hard link": lambda: (  # CL-415 (the outside review on #776): another name for the same file is refused
            path.write_text(good),
            path.chmod(0o600),
            os.link(path, path.with_name("login-0000000000000000.json")),
        ),
        "open folder": lambda: (path.write_text(good), path.chmod(0o600), path.parent.chmod(0o770)),
    }
    for name, break_it in breakages.items():
        break_it()
        with pytest.raises(cli.CliError) as stopped:
            cli.cmd_project_assign_lead(None, args)
        assert stopped.value.code == cli.EXIT_AUTH, name  # exit 3, one sentence, no request made
        path.parent.chmod(0o700)
        path.unlink(missing_ok=True)
        path.write_text(good)
        path.chmod(0o600)
    assert not [c for c in w.calls if c[1] == "PUT"]
    monkeypatch.setenv("CREWHUB_AGENT", "boing")  # an agent: the login is refused
    with pytest.raises(cli.CliError, match="an agent cannot use the owner's login"):
        cli.cmd_project_assign_lead(None, args)
    with pytest.raises(cli.CliError, match="not supported with a login yet"):
        cli.admin_name()  # also with BOTH variables: the agent's admin key is not taken while a login is active
    monkeypatch.delenv("CREWHUB_AGENT")
    with pytest.raises(cli.CliError, match="not supported with a login yet"):
        cli.admin_name()  # every other admin command stops here while the login is active
    monkeypatch.setenv(
        "CREWHUB_LOGIN", str(login_tmp / "elsewhere" / "login-0123456789abcdef.json")
    )
    with pytest.raises(cli.CliError, match="does not name a login file"):
        cli.cmd_project_assign_lead(None, args)


def test_assign_lead_submits_then_waits_for_the_card_then_executes_once(
    login_tmp: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    w = World(login_tmp, monkeypatch)
    w.login(capsys)
    states = iter(["pending", "pending", "approved"])
    request = {
        "id": "or_1",
        "operation": "project.lead",
        "state": "pending",
        "card": {"title": "Make boing the lead of alpha"},
    }
    w.answers[("GET", "/api/owner-requests/context/project")] = {
        "slug": "alpha",
        "revision": 4,
        "leadId": None,
        "archived": False,
    }
    w.answers[("POST", "/api/owner-requests")] = {"request": request}
    w.answers[("GET", "/api/owner-requests/or_1")] = lambda _p, _b: {
        "request": {**request, "state": next(states)}
    }
    w.answers[("POST", "/api/owner-requests/or_1/execute")] = {
        "requestId": "or_1",
        "result": {"project": "alpha", "revision": 5},
    }
    code = w.cli.cmd_project_assign_lead(
        None, SimpleNamespace(project="alpha", lead="boing", json=False)
    )
    assert code == 0 and "ok  alpha lead - -> boing" in capsys.readouterr().out
    assert (
        "crewhub: approve it in the web (Settings / the card): Make boing the lead of alpha"
        in w.told
    )
    order = [(c[1], c[2].split("?")[0]) for c in w.calls if c[0] == "LoginApi"]
    assert order == [
        ("GET", "/api/owner-requests/context/project"),
        ("POST", "/api/owner-requests"),
        ("GET", "/api/owner-requests/or_1"),
        ("GET", "/api/owner-requests/or_1"),
        ("GET", "/api/owner-requests/or_1"),
        ("POST", "/api/owner-requests/or_1/execute"),
    ]
    assert next(c[3] for c in w.calls if c[2] == "/api/owner-requests") == {
        "operation": "project.lead",
        "payload": {"slug": "alpha", "revision": 4, "leadId": "boing"},
    }
    w.answers[("GET", "/api/owner-requests/context/project")] = {
        "slug": "alpha",
        "revision": 5,
        "leadId": "boing",
        "archived": False,
    }
    before = len(w.calls)
    assert (
        w.cli.cmd_project_assign_lead(
            None, SimpleNamespace(project="alpha", lead="boing", json=False)
        )
        == 0
        and len(w.calls) == before + 1
    )  # already the lead: no card


def test_every_refusal_of_the_contract_is_one_sentence_and_an_exit_code(
    login_tmp: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    w = World(login_tmp, monkeypatch)
    cli = w.cli
    w.login(capsys)
    pending = {"request": {"id": "or_1", "state": "pending", "card": {"title": "t"}}}
    w.answers[("GET", "/api/owner-requests/context/project")] = {
        "slug": "alpha",
        "revision": 4,
        "leadId": None,
    }
    w.answers[("POST", "/api/owner-requests")] = pending
    args = SimpleNamespace(project="alpha", lead="boing", json=False)
    table = [
        ("submit", 401, "login_ended", "this login has ended", cli.EXIT_AUTH),
        (
            "submit",
            403,
            "pairing_not_allowed",
            "does not let a terminal login call that route",
            cli.EXIT_AUTH,
        ),
        ("submit", 400, "operation_unsupported", "cannot do that with a login yet", cli.EXIT_USAGE),
        ("submit", 429, "too_many_requests", "10 requests of this login are open", cli.EXIT_ERROR),
        ("execute", 409, "not_approved", "not approved yet", cli.EXIT_ERROR),
        ("execute", 409, "request_ended", "declined or expired", cli.EXIT_ERROR),
        ("execute", 409, "request_stale", "changed while you waited", cli.EXIT_ERROR),
        ("execute", 401, "login_ended", "this login has ended", cli.EXIT_AUTH),
    ]
    for step, status, code, words, exit_code in table:
        w.answers[("POST", "/api/owner-requests")] = (
            w.error(status, code) if step == "submit" else pending
        )
        w.answers[("GET", "/api/owner-requests/or_1")] = {
            "request": {**pending["request"], "state": "approved"}
        }
        w.answers[("POST", "/api/owner-requests/or_1/execute")] = (
            w.error(status, code) if step == "execute" else {"result": {}}
        )
        with pytest.raises(cli.CliError) as stopped:
            cli.cmd_project_assign_lead(None, args)
        assert words in str(stopped.value) and stopped.value.code == exit_code, (step, code)
    w.answers[("POST", "/api/owner-requests")] = (
        pending  # request_used: it was carried out before, so the result is the request's own
    )
    w.answers[("GET", "/api/owner-requests/or_1")] = lambda _p, _b: {
        "request": {
            **pending["request"],
            "state": "consumed"
            if any(c[1] == "POST" and c[2].endswith("/execute") for c in w.calls)
            else "approved",
            "result": {"project": "alpha", "revision": 9},
        }
    }
    w.answers[("POST", "/api/owner-requests/or_1/execute")] = w.error(409, "request_used")
    assert cli.run_owner_request(cli.LoginApi(TOKEN), "project.lead", {}) == {
        "project": "alpha",
        "revision": 9,
    }
    for state, words in (
        ("declined", "declined it in the web"),
        ("expired", "expired"),
    ):  # states other than approved
        w.answers[("POST", "/api/owner-requests")] = pending
        w.answers[("GET", "/api/owner-requests/or_1")] = {
            "request": {**pending["request"], "state": state}
        }
        with pytest.raises(cli.CliError, match=words):
            cli.cmd_project_assign_lead(None, args)
    w.answers[("POST", "/api/cli-logins/redeem")] = w.error(401, "code_invalid")
    monkeypatch.delenv("CREWHUB_LOGIN")
    with pytest.raises(cli.CliError, match="that code is not valid") as bad:
        cli.cmd_login(None, SimpleNamespace(what=None))
    assert bad.value.code == cli.EXIT_AUTH
