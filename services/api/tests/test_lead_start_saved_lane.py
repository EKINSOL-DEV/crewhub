"""CL-593: the command the web shows as the fallback, `crewhub lead start <name>`, works when pasted. With NO lane flag it reads the saved lane row the way `crewhub setup` does (the admin key,
`GET /api/lanes`, `GET /api/claude-accounts`), says which values it took and starts with them; with ANY lane flag nothing is read and the start is what it always was. In memory: the API, the key
and the start itself are fakes (no herdr, no claude, no socket)."""

import argparse
import importlib.util
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("crewhub_cli_cl593", ROOT / "clients" / "crewhub.py")
assert _spec is not None and _spec.loader is not None
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

ROW = {
    "agentId": "webby",
    "kind": "claude",
    "session": "acme",
    "where": "space",
    "cwd": "/home/x/web",
    "closedAt": None,
    "revision": 4,
    "desired": {"model": "opus", "effort": "medium", "account": 2},
}
ACCOUNTS = {
    "accounts": [
        {"id": 1, "label": "Main", "configDir": None},
        {"id": 2, "label": "Work", "configDir": "/home/x/.claude-work"},
    ]
}


class World:
    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        lanes: list[dict[str, Any]],
        raw: dict[str, Any] | None = None,
    ) -> None:
        self.reads: list[str] = []
        self.starts: list[dict[str, Any]] = []
        self.lines: list[str] = []
        world = self

        class FakeAdminApi:
            def __init__(self, agent: str) -> None:
                self.agent = agent

            def request(self, method: str, path: str, body: Any = None) -> Any:
                world.reads.append(f"{method} {path}")
                if raw and path in raw:
                    if isinstance(raw[path], Exception):
                        raise raw[path]
                    return raw[path]
                return {"lanes": lanes} if path == "/api/lanes" else ACCOUNTS

        real_start = cli.start_lead

        def fake_start(
            name: str, lane: dict[str, Any], *_a: Any, **_k: Any
        ) -> tuple[str, str | None]:
            if not all(lane.get(k) for k in ("session", "kind", "model", "cwd")):
                return real_start(
                    name, lane, by_person=True
                )  # today's own refusal: it starts nothing
            world.starts.append(lane)
            return "ok", None

        monkeypatch.setattr(cli, "admin_name", lambda: "owner")
        monkeypatch.setattr(cli, "AdminApi", FakeAdminApi)
        monkeypatch.setattr(cli, "start_lead", fake_start)
        monkeypatch.setattr(cli, "err_line", world.lines.append)
        monkeypatch.delenv("CREWHUB_HERDR_SESSION", raising=False)

    def run(self, **flags: Any) -> int:
        args = argparse.Namespace(
            name="webby",
            pane=None,
            project=None,
            json=True,
            **{f: None for f in cli.LEAD_START_LANE_FLAGS},
        )
        vars(args).update(flags)
        return int(cli.cmd_lead_start(None, args))


def test_the_bare_line_starts_with_the_saved_lane_and_says_what_it_took(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World(monkeypatch, [ROW])
    assert world.run() == 0
    assert (
        world.starts[0]["kind"] == "claude"
        and world.starts[0]["model"] == "opus"
        and world.starts[0]["session"] == "acme"
    )
    assert (
        world.starts[0]["cwd"] == "/home/x/web"
        and world.starts[0]["where"] == "space"
        and world.starts[0]["effort"] == "medium"
    )
    assert (
        world.starts[0]["claudeConfigDir"] == "/home/x/.claude-work"
        and world.starts[0]["accountPinned"] is True
    )  # the lane's account, not the shell's
    said = " ".join(world.lines)
    assert (
        'account "Work"' in said and "model opus" in said and "/home/x/.claude-work" not in said
    )  # the account by name, never its folder


def test_the_bare_line_without_a_saved_lane_refuses_in_one_sentence_and_starts_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World(monkeypatch, [{**ROW, "agentId": "someone-else"}])
    assert world.run() == 1
    assert (
        world.starts == []
        and len(world.lines) == 1
        and "has no saved lane" in world.lines[0]
        and "crewhub agent start webby" in world.lines[0]
    )
    closed = World(monkeypatch, [{**ROW, "closedAt": "2026-11-01T00:00:00Z"}])
    assert closed.run() == 1 and closed.starts == []  # a closed lane is not started
    nokey = World(monkeypatch, [ROW])

    def no_admin() -> str:
        raise cli.CliError("neither CREWHUB_AGENT nor CREWHUB_ADMIN is set", cli.EXIT_AUTH)

    monkeypatch.setattr(cli, "admin_name", no_admin)
    assert nokey.run() == 1 and nokey.starts == [] and len(nokey.lines) == 1
    assert (
        "admin key" in nokey.lines[0]
        and "give the lane flags" in nokey.lines[0]
        and "`crewhub setup` works" in nokey.lines[0]
        and "press Start on the dashboard instead" in nokey.lines[0]
    )  # the button first, then both ways out, one sentence


def test_any_lane_flag_means_no_read_and_the_flags_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(monkeypatch, [ROW])
    assert (
        world.run(model="sonnet") == 1
    )  # a half-flagged line is today's refusal: it names what is missing and reads nothing
    assert world.reads == [] and world.starts == []
    assert world.run(kind="claude", model="sonnet", session="mine", cwd="/home/x/other") == 0
    assert (
        world.reads == []
        and world.starts[0]["model"] == "sonnet"
        and world.starts[0]["session"] == "mine"
        and "accountPinned" not in world.starts[0]
    )


def test_an_empty_flag_is_a_flag_given_so_the_old_flags_only_path_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World(monkeypatch, [ROW])
    assert world.run(effort="") == 1  # as on main: it names what is missing and reads nothing
    assert world.reads == [] and world.starts == []


def test_a_refusal_prints_nothing_that_came_from_the_server_or_an_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder, key = "/home/someone/.made-up-folder", "chl_" + "Q" * 20 + "-" + "Z" * 20
    for status in (500, 404):
        error = cli.CliError(f"boom in {folder} with {key}", cli.EXIT_ERROR, "x", status)
        world = World(monkeypatch, [ROW], {"/api/lanes": error})
        assert world.run() == 1 and world.starts == [] and len(world.lines) == 1
        assert (
            folder not in world.lines[0]
            and key not in world.lines[0]
            and f"HTTP {status}" in world.lines[0]
        )
    refused = cli.Answer(
        "not_your_team", f"403 {folder} {key}"
    )  # admin_request's own answer for a 403
    world = World(monkeypatch, [ROW], {"/api/lanes": refused})
    assert (
        world.run() == 1
        and folder not in world.lines[0]
        and key not in world.lines[0]
        and "403" in world.lines[0]
    )


def test_an_answer_of_another_shape_is_one_refusal_and_the_standard_account_reads_no_inventory(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for bad in (None, [], {"lanes": None}, {"lanes": [1]}, {"lanes": {"a": 1}}):
        world = World(monkeypatch, [ROW], {"/api/lanes": bad})
        assert world.run() == 1 and world.starts == [] and len(world.lines) == 1
        assert "could not be read" in world.lines[0]
        assert capsys.readouterr().out.strip() == '{"answer": "no_api"}'
    world = World(
        monkeypatch, [ROW], {"/api/claude-accounts": ["x"]}
    )  # the saved account 2 needs the inventory: a list is no answer
    assert world.run() == 1 and world.starts == [] and "could not be read" in world.lines[0]
    standard = World(
        monkeypatch,
        [{**ROW, "desired": {**ROW["desired"], "account": 1}}],
        {"/api/claude-accounts": None},
    )
    assert standard.run() == 0 and standard.reads == [
        "GET /api/lanes"
    ]  # as setup: no inventory for the standard account
    assert standard.starts[0]["claudeConfigDir"] is None and "the standard account" in " ".join(
        standard.lines
    )
