"""The key file of a first key when the answer to its registration does not come: the main agent's road (`lead_key_ready`) and the wizard's (`first_key_for`).
The real door, and the real commands talking to it. Every key is made in the test."""

import hashlib
from pathlib import Path
from typing import Any

import pytest

from test_real_door_first_key_of_a_lead import OTHER, arguments, keys, terminal  # noqa: F401
from test_real_door_roles_roads import on, owner  # noqa: F401  (fixtures)

KEPT = (
    " was KEPT. Look in the web (Settings > Agents, shop-lead, Access keys; not listed = none)."
    " No access key there: move that file away and run the same command again."
    " An access key there: just run the same command again"
)


def digest_in(file: Path) -> str:
    return hashlib.sha256(file.read_text().strip().encode()).hexdigest()


class Line:
    """The connection to the server: what goes wrong at the one write that registers the key."""

    def __init__(self, cli: Any, real: Any, file: Path, what: str) -> None:
        self.cli, self.real, self.file, self.what, self.down = cli, real, file, what, False

    def request(self, method: str, path: str, body: Any = None, *_a: Any, **_k: Any) -> Any:
        lost = self.cli.ApiUnreachable("cannot reach the API")
        if self.down:
            raise lost
        if method == "POST" and path.endswith(("/keys", "/first-key")) and self.what:
            what, self.what = self.what, ""
            self.down = "server gone" in what
            if "another file" in what:
                self.file.rename(self.file.with_name("moved"))
                self.file.write_text(OTHER)
            if "refused" in what:
                raise self.cli.CliError("forbidden: no", 1, None, 403)
            if "saved" in what:
                self.real(method, path, body)
            if "Ctrl-C" in what:
                raise KeyboardInterrupt
            raise self.cli.CliError("fault: no", 1, None, 500) if "fault" in what else lost
        return self.real(method, path, body)


class Main:
    """The crewhub lead starts a new lead with its admin key."""

    def __init__(self, on: Any, shell: Any, patch: pytest.MonkeyPatch) -> None:  # noqa: F811
        self.db, self.shell, self.file = on.db, shell, shell.key_file
        on.make_agent("shop-lead")
        with on.db.write() as conn:
            conn.execute("UPDATE agents SET herdr_session='s1' WHERE principal_id='shop-lead'")
        shell.speaks_as(patch, on.key("any", scope="admin"))
        self.real = shell.client.request

    def run(self, what: str = "") -> str:
        self.line = Line(self.shell.cli, self.real, self.file, what)
        self.shell.client.request = self.line.request
        try:
            return str(self.shell.cli.cmd_agent_start(None, arguments("shop-lead")))
        except KeyboardInterrupt:
            return "stopped"
        except self.shell.cli.CliError as exc:
            return str(exc)
        finally:
            self.shell.seated.clear()


@pytest.fixture
def main(on: Any, terminal: Any, monkeypatch: pytest.MonkeyPatch) -> Main:  # noqa: F811
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return Main(on, terminal("shop-lead"), monkeypatch)


@pytest.mark.parametrize("what", ["saved, lost", "saved, fault"])
def test_main_agent_a_key_that_the_server_has_keeps_its_file_and_the_start_goes_on(
    main: Main, what: str
) -> None:
    assert main.run(what) == "0", main.shell.said
    assert keys(main.db, "shop-lead") == [digest_in(main.file)]


@pytest.mark.parametrize("what", ["saved, lost, server gone", "saved, Ctrl-C, server gone", "lost"])
def test_main_agent_when_nobody_knows_the_file_stays_and_the_sentence_says_what_to_do(
    main: Main, what: str
) -> None:
    said = main.run(what)
    assert said == ("stopped" if "Ctrl-C" in what else "1")
    assert f"the key file {main.file}{KEPT}" in main.shell.said[-1]
    if "saved" not in what:  # what the sentence says: no key there
        assert keys(main.db, "shop-lead") == []
        assert main.run() != "0" and "move it away" in main.shell.said[-1]
        main.file.rename(main.file.with_name("moved"))
    assert main.run() == "0", main.shell.said
    assert keys(main.db, "shop-lead") == [digest_in(main.file)]


@pytest.mark.parametrize("what", ["refused", "fault"])
def test_main_agent_a_key_that_the_server_did_not_take_leaves_no_file(
    main: Main, what: str
) -> None:
    assert main.run(what) != "0"
    assert not main.file.exists() and keys(main.db, "shop-lead") == []
    assert main.run() == "0", main.shell.said


def test_main_agent_only_the_file_of_this_run_goes(main: Main) -> None:
    main.run("refused, another file")
    assert main.file.read_text() == OTHER


class Wizard:
    """The computer that takes up the start which the wizard asked for."""

    def __init__(self, on: Any, owner: Any, cli: Any, folder: Path, patch: Any) -> None:  # noqa: F811
        self.db, self.cli, self.file = on.db, cli, folder / "agent-shop-lead.key"
        host = on.host_key()
        on.make_agent("shop-lead")
        asked = owner.post("/api/agents/shop-lead/start-request")
        assert asked.status_code == 202, asked.text
        with on.db.write() as conn:  # the door that only the wizard opens
            conn.execute("UPDATE lead_start_requests SET first_key_until='2999-01-01T00:00:00Z'")
        patch.setenv("CREWHUB_SECRETS_DIR", str(folder))
        self.started: list[str] = []

        def real(method: str, path: str, body: Any = None) -> Any:
            got = host.request(method, path, json=body)
            if got.status_code >= 400:
                raise cli.Api._raise(got.status_code, got.content)
            return got.json() if got.content else None

        self.real, self.api = real, cli.HostApi(host.host_id, "")

    def look(self, what: str = "") -> str | None:
        """One pass of the watch. Returns the word the server has for the request, None = open."""
        self.api.request = Line(self.cli, self.real, self.file, what).request

        def start(agent: str, *_a: Any) -> tuple[str, None]:
            self.started.append(agent)
            return "ok", None

        self.cli.watch_once(self.api, start=start)
        row = self.db.query_one("SELECT answer FROM lead_start_requests")
        return None if row["answer"] is None else str(row["answer"])


@pytest.fixture
def wizard(
    on: Any,  # noqa: F811
    owner: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Wizard:
    from test_start_proof import load_crewhub

    folder = tmp_path / "keys"
    folder.mkdir(mode=0o700)
    return Wizard(on, owner, load_crewhub(), folder, monkeypatch)


@pytest.mark.parametrize("what", ["saved, lost", "saved, fault"])
def test_wizard_a_key_that_the_server_has_keeps_its_file_and_the_start_goes_on(
    wizard: Wizard, what: str
) -> None:
    assert wizard.look(what) == "ok" and wizard.started == ["shop-lead"]
    assert keys(wizard.db, "shop-lead") == [digest_in(wizard.file)]


def test_wizard_when_nobody_knows_the_file_stays_and_the_next_look_goes_on(
    wizard: Wizard, capsys: pytest.CaptureFixture[str]
) -> None:
    assert wizard.look("saved, lost, server gone") is None and wizard.started == []
    assert (
        "shop-lead: not started (no answer about its first key: the key file is kept, and this is"
        " looked at again)" in capsys.readouterr().err
    )
    assert wizard.look() == "ok" and wizard.started == ["shop-lead"]
    assert keys(wizard.db, "shop-lead") == [digest_in(wizard.file)]


def test_wizard_a_registration_that_never_arrived_ends_at_the_next_look(wizard: Wizard) -> None:
    assert wizard.look("lost") is None and wizard.file.exists()
    assert wizard.look() == "no_key" and wizard.started == []
    assert keys(wizard.db, "shop-lead") == [] and wizard.file.exists()


@pytest.mark.parametrize("what", ["refused", "fault"])
def test_wizard_a_key_that_the_server_did_not_take_leaves_no_file(
    wizard: Wizard, what: str
) -> None:
    assert wizard.look(what) == "no_key" and wizard.started == []
    assert not wizard.file.exists() and keys(wizard.db, "shop-lead") == []
