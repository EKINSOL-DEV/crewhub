"""CL-751: a stop (`crewhub agent stop`, `crewhub worker close`) looks ONCE at the input box before its `/exit`, and types nothing into a box that holds text.

Threat model: an honest mistake (a person or an agent stops a lane whose box still holds text: a start's request that stands unsent, CL-740 finding 4), not hostile code.
THE ONE INVARIANT: a stop never presses Enter into an input box that is KNOWN to hold text; in every other case it does what it did before, in the same order.
The real `pane_box` and the real parser read the stored screens of finding 4 (`fixtures/f4-screens.json`), some with the box line changed here; herdr itself is a fake that logs every call (nothing live)."""

import argparse
import json
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

from test_start_proof import load_crewhub

SCREENS = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "f4-screens.json").read_text()
)["screens"]
DRAFT, EMPTY, DIALOG = (
    SCREENS["n1-new-client-unsent"],
    SCREENS["n2-new-client-sent-ok"],
    SCREENS["o1-old-client-sent-asked"],
)
SESSION, PANE = "s1", "w1:p2"


def close(name: str, command: str = "agent stop") -> str:
    """The way out the refusal names (CL-754): the refusing command's own flag, never a raw herdr command."""
    return f"`crewhub {command} {name} --session {SESSION} --close-pane`"


ESC, CLAUDE_PROMPT, CODEX_PROMPT, FRAME = chr(27), chr(0x276F), chr(0x203A), chr(0x2500)


def _claude(box: str | None) -> str:
    """The stored empty claude screen with its prompt row replaced (`box`), or with no frame at all (None)."""
    lines = EMPTY.split("\n")
    if box is None:
        return "\n".join(line for line in lines if not line.startswith(FRAME))
    at = max(i for i, line in enumerate(lines) if line.startswith(CLAUDE_PROMPT))
    lines[at] = CLAUDE_PROMPT + chr(0xA0) + box
    return "\n".join(lines)


def _codex(first: str, second: str = "") -> str:
    """The stored codex screen (ANSI) with a draft typed into its box: `first` on the prompt line, `second` on the line under it (a wrap)."""
    lines = SCREENS["codex-a-ansi-after-send"].split("\n")
    at = max(i for i, line in enumerate(lines) if "Ask Codex to do anything" in line)
    lines[at] = f"{ESC}[0m{ESC}[1m{CODEX_PROMPT} {ESC}[0m{first}"
    if second:
        lines[at + 1] = "  " + second
    return "\n".join(lines)


GHOST = _claude(f"{ESC}[2mTry a request{ESC}[0m")  # a faint suggestion in an empty box
NO_FRAME = _claude(None)  # the parser itself cannot place the box: unknown
CODEX_DRAFT = _codex("please run the tests")  # a one-line codex draft: typed
CODEX_WRAP = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "codex-screens.json").read_text()
)["screens"]["03-wrapped-draft-176"]  # CL-754: a REAL wrapped codex draft (176 characters): text
CODEX_ODD = _codex(
    "x" * 60 + " a long request", "that wraps to a second line"
)  # a row under the box with no blank row before the footer: not the agreed shape, so unknown (the old road)


@pytest.fixture(scope="module")
def cli() -> ModuleType:
    return load_crewhub()


class Herdr:
    """A fake herdr: `pane read` answers with `screen` (None = the read fails); every call is logged by its first words."""

    def __init__(self, screen: str | None) -> None:
        self.screen, self.log = screen, []

    def run(
        self, argv: list[str], _timeout: float, _max: int | None = None
    ) -> "subprocess.CompletedProcess[str]":
        words = argv[2:4] if argv[:1] == ["--session"] else argv[:2]
        self.log.append(" ".join(words))
        if words == ["pane", "read"]:
            ok = self.screen is not None
            return subprocess.CompletedProcess(argv, 0 if ok else 1, self.screen or "", "")
        return subprocess.CompletedProcess(argv, 0, "{}", "")


def _stop(
    cli: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    screen: str | None,
    close_pane: bool = False,
) -> tuple[str, str, Herdr]:
    herdr = Herdr(screen)
    entries = iter(
        [{"name": "dev-1", "agent": kind, "pane_id": PANE, "agent_status": "idle"}, None]
    )  # listed, then gone after /exit
    monkeypatch.setattr(cli, "run_herdr", herdr.run)
    monkeypatch.setattr(cli, "check_herdr", lambda _s: "ok")
    monkeypatch.setattr(cli, "admin_name", lambda: "boss")
    monkeypatch.setattr(cli, "key_file_there", lambda _p: False)
    monkeypatch.setattr(cli, "lead_caller_check", lambda _c: None)
    monkeypatch.setattr(cli, "herdr_agent_entry", lambda _s, _n: next(entries))
    monkeypatch.setattr(
        cli, "herdr_call", lambda s, a, timeout=30.0: herdr.log.append(" ".join(a[:2])) or {}
    )
    monkeypatch.setattr(cli, "forget_pane", lambda _n: None)
    monkeypatch.setattr(cli.time, "sleep", lambda _s: None)
    word, detail, _ = cli.agent_stop(
        argparse.Namespace(name="dev-1", session=SESSION, close_pane=close_pane)
    )
    return word, detail, herdr


LOOKED = ["pane read"]  # ONE look, nothing typed
TYPED = ["pane read", "agent prompt"]  # the look, then /exit as before


@pytest.mark.parametrize(
    ("kind", "screen", "word", "log"),
    [
        ("claude", DRAFT, "pane_busy", LOOKED),  # text in the box
        ("claude", EMPTY, "ok", TYPED),  # an empty box
        ("claude", GHOST, "ok", TYPED),  # a faint suggestion counts as empty
        ("claude", DIALOG, "ok", TYPED),  # a dialog: not a box with text
        ("claude", NO_FRAME, "ok", TYPED),  # the parser itself says unknown
        ("claude", None, "ok", TYPED),  # the read fails
        ("codex", CODEX_DRAFT, "pane_busy", LOOKED),  # a one-line codex draft
        ("codex", CODEX_WRAP, "pane_busy", LOOKED),  # CL-754: a wrapped codex draft is text
        (
            "codex",
            CODEX_ODD,
            "ok",
            TYPED,
        ),  # any other shape reads unknown, and unknown keeps the old road (the coordinator, 16/11)
        (
            "opencode",
            DRAFT,
            "ok",
            ["agent prompt"],
        ),  # a program whose box is not known: no look at all
    ],
    ids=[
        "draft",
        "empty",
        "ghost",
        "dialog",
        "parser-unknown",
        "read-fails",
        "codex-draft",
        "codex-wrapped-draft",
        "codex-other-shape-reads-unknown-and-takes-the-old-road",
        "opencode",
    ],
)
def test_agent_stop_types_exit_only_when_the_box_is_not_known_to_hold_text(
    cli: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    screen: str | None,
    word: str,
    log: list[str],
) -> None:
    got, detail, herdr = _stop(cli, monkeypatch, kind, screen)
    assert (got, herdr.log) == (word, log)
    if (
        word == "pane_busy"
    ):  # the sentence names the pane AND its session, and a close command that carries the session
        assert f"pane {PANE} (herdr session {SESSION})" in detail and close("dev-1") in detail


@pytest.mark.parametrize(
    ("screen", "closed", "log"),
    [
        (
            DRAFT,
            False,
            ["agent list", "pane read"],
        ),  # text in the box: nothing typed, nothing closed
        (
            EMPTY,
            True,
            ["agent list", "pane read", "agent prompt", "agent list"],
        ),  # an empty box: /exit and the close as before
    ],
    ids=["draft", "empty"],
)
def test_worker_close_types_nothing_and_closes_nothing_into_a_box_with_text(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, screen: str, closed: bool, log: list[str]
) -> None:
    herdr = Herdr(screen)
    entry = {"name": "boss-dev-1", "agent": "claude", "pane_id": PANE, "agent_status": "done"}
    panes: list[str] = []
    monkeypatch.setattr(cli, "run_herdr", herdr.run)
    monkeypatch.setattr(cli, "_worker_target", lambda _a, _l, _n, _s: (PANE, "done"))
    monkeypatch.setattr(cli, "herdr_agents", lambda _s: herdr.log.append("agent list") or [entry])
    monkeypatch.setattr(
        cli, "_herdr_pane", lambda _s, call, _p: panes.append(call) or call == "close"
    )
    monkeypatch.setattr(cli, "emit", lambda *_a: None)
    args = argparse.Namespace(name="boss-dev-1", session=SESSION, force=False, yes=True)
    if closed:
        assert cli.cmd_worker_close(argparse.Namespace(agent="boss-lead"), args) == cli.EXIT_OK
    else:
        with pytest.raises(cli.CliError) as refused:
            cli.cmd_worker_close(argparse.Namespace(agent="boss-lead"), args)
        said = str(refused.value)
        assert (
            said.endswith("nothing closed")
            and f"pane {PANE} (herdr session {SESSION})" in said
            and close("boss-dev-1", "worker close") in said
        )
    assert (herdr.log, panes) == (log, ["close", "get"] if closed else [])


def test_close_pane_types_nothing_and_closes_the_pane_after_the_fresh_holder_look(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-754: the way out of a refused stop. The box holds text: no look, nothing typed (no `/exit`), only the pane closed."""
    word, detail, herdr = _stop(cli, monkeypatch, "codex", CODEX_WRAP, close_pane=True)
    assert (word, herdr.log) == ("ok", ["pane close"])
    assert f"pane {PANE} was closed without typing anything" in detail


def test_close_pane_says_so_when_the_agent_is_still_listed_after_the_close(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    herdr = Herdr(CODEX_WRAP)
    entry = {"name": "dev-1", "agent": "codex", "pane_id": PANE, "agent_status": "idle"}
    monkeypatch.setattr(cli, "run_herdr", herdr.run)
    monkeypatch.setattr(cli, "check_herdr", lambda _s: "ok")
    monkeypatch.setattr(cli, "admin_name", lambda: "boss")
    monkeypatch.setattr(cli, "key_file_there", lambda _p: False)
    monkeypatch.setattr(cli, "lead_caller_check", lambda _c: None)
    monkeypatch.setattr(cli, "herdr_agent_entry", lambda _s, _n: entry)  # listed before AND after
    word, detail, _ = cli.agent_stop(
        argparse.Namespace(name="dev-1", session=SESSION, close_pane=True)
    )
    assert (word, herdr.log) == ("pane_busy", ["pane close"]) and "still listed" in detail


def test_worker_close_with_close_pane_types_nothing_and_closes_after_the_fresh_holder_look(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-754 (outside review r1 P2): `worker close --close-pane`: the box holds text, yet nothing is read or typed; the holder is looked at fresh, then the pane is closed."""
    herdr = Herdr(DRAFT)
    entry = {"name": "boss-dev-1", "agent": "claude", "pane_id": PANE, "agent_status": "done"}
    panes: list[str] = []
    monkeypatch.setattr(cli, "run_herdr", herdr.run)
    monkeypatch.setattr(cli, "_worker_target", lambda _a, _l, _n, _s: (PANE, "done"))
    monkeypatch.setattr(cli, "herdr_agents", lambda _s: herdr.log.append("agent list") or [entry])
    monkeypatch.setattr(
        cli, "_herdr_pane", lambda _s, call, _p: panes.append(call) or call == "close"
    )
    monkeypatch.setattr(cli, "emit", lambda *_a: None)
    args = argparse.Namespace(
        name="boss-dev-1", session=SESSION, force=False, yes=True, close_pane=True
    )
    assert cli.cmd_worker_close(argparse.Namespace(agent="boss-lead"), args) == cli.EXIT_OK
    assert (herdr.log, panes) == (["agent list"], ["close", "get"])
