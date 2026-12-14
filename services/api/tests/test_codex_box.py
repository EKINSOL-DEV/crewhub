"""CL-754: the codex input box as real codex screens drew it (codex-cli 0.159.0, a 120 x 40 pane, the default theme; captured on
6/12 in a throwaway session with a made-up key: `fixtures/codex-screens.json`, `herdr pane read --source visible --format ansi`, every control and non-ASCII character escaped).

What a person sees: a codex draft longer than one row (wrapped, several lines, an inline paste) now reads as text, so a start types
nothing into it and a stop refuses (`test_stop_box.py`); an echo row of a line sent earlier is never read as the box; codex's own
questions read as a dialog. Every other shape stays `unknown` (fail closed: the start and the stop keep their old road).
The limits of what was seen are written next to the parser (`clients/crewhub_input.py`, `_codex_box`)."""

import importlib.util
import json
import os
import pwd
import re
import socket
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCREENS: dict[str, str] = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "codex-screens.json").read_text()
)["screens"]
KEY = b"k" * 32
DRAFT = (
    "Please start on ticket CL-9001: read the task file in the dossier first, then make your own worktree from fresh"
    " origin/main and report back with the plan. Keep it short please."
)  # the made-up request typed into the box (176 characters, about the size of a stuck start request)


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def parser() -> ModuleType:
    return _load("crewhub_input", ROOT / "clients" / "crewhub_input.py")


def screen(name: str) -> str:
    return SCREENS[name]


# every stored screen and the state it reads as (the text where a person would check it)
EXPECTED = {
    "00-trust-dialog": (
        "dialog",
        None,
    ),  # codex's own question: a numbered choice carries the glyph
    "01-empty-box": ("empty", None),
    "02-wrapped-draft": ("typed", None),
    "03-wrapped-draft-176": ("typed", DRAFT),  # read whole, across the wrap
    "04-draft-several-lines": ("typed", None),
    "05-pasted-block": (
        "typed",
        "line one of a pasted block line two of the block line three line four line five line six line seven, the last",
    ),
    "06-pasted-large": ("typed", "[Pasted Content 1969 chars]"),
    "07-echo-row-short": ("empty", None),  # an echo row above an empty box
    "08-echo-row-wrapped-during-turn": ("empty", None),
    "09-draft-during-turn": ("typed", "a draft typed while the turn runs"),
    "10-draft-after-turn": ("typed", "a draft typed while the turn runs"),
    "11-echo-row-wrapped-empty-box": ("empty", None),
    "12-slash-popup": ("typed", "/mo"),  # the popup is drawn above the box
    "13-at-file-popup": ("typed", "look at @READ"),
    "14-question-permissions": ("dialog", None),
    "15-draft-then-esc-esc": ("typed", "a draft kept in the box"),
    "16-draft-blank-line-and-dot": (
        "typed",
        "a draft kept in the box after a blank line · with a dot",
    ),  # a blank row and a " · " inside the draft
}


def test_every_stored_codex_screen_reads_as_what_it_shows(parser: ModuleType) -> None:
    assert sorted(SCREENS) == sorted(EXPECTED)  # no screen without its state
    for name, (state, text) in EXPECTED.items():
        found = parser.input_state(screen(name), KEY)
        assert found.state == state, name
        if text is not None:
            assert found.text == text, name


def _rows(name: str) -> list[str]:
    return screen(name).split("\n")


def _wrap_row(rows: list[str]) -> int:
    return next(i for i, row in enumerate(rows) if row.startswith("  origin/main"))


def _no_box(rows: list[str]) -> list[str]:
    """The screen with its live box's glyph drawn faint, as every echo row's is: only echo rows are left."""
    at = max(i for i, row in enumerate(rows) if "Ask Codex to do anything" in row)
    return rows[:at] + [rows[at].replace("\x1b[1m› ", "\x1b[1m\x1b[2m› ", 1)] + rows[at + 1 :]


def _three_footer_rows(rows: list[str]) -> list[str]:
    at = max(
        i for i, row in enumerate(rows) if row.startswith("  ") and "·" in row
    )  # the footer's one row while a draft is typed
    more = ["  one more footer row · that the screens never showed", "  and another"]
    return rows[: at + 1] + more + rows[at + 1 :]


# each a REAL screen changed in one place; none is the agreed shape, so none may read as `typed` (or `empty`)
BROKEN = {
    "a wrap row indented three spaces": lambda r: (
        r[: _wrap_row(r)] + [" " + r[_wrap_row(r)]] + r[_wrap_row(r) + 1 :]
    ),
    "no blank row before the footer": lambda r: r[: _wrap_row(r) + 1] + r[_wrap_row(r) + 2 :],
    "a third footer row": _three_footer_rows,
    "a second glyph row in the draft": lambda r: (
        r[: _wrap_row(r)] + ["\x1b[1m› \x1b[0m" + r[_wrap_row(r)][2:]] + r[_wrap_row(r) + 1 :]
    ),
}


@pytest.mark.parametrize("change", sorted(BROKEN))
def test_any_other_shape_under_the_box_stays_unknown(parser: ModuleType, change: str) -> None:
    rows = BROKEN[change](_rows("03-wrapped-draft-176"))
    assert parser.input_state("\n".join(rows), KEY).state == "unknown"


def test_a_row_under_an_empty_box_is_not_read_as_a_draft(parser: ModuleType) -> None:
    rows = _rows("01-empty-box")
    at = max(i for i, row in enumerate(rows) if "Ask Codex to do anything" in row)
    rows.insert(at + 1, "  a row the screens never showed under an empty box")
    assert parser.input_state("\n".join(rows), KEY).state == "unknown"


def test_a_draft_holding_a_numbered_list_is_a_draft_not_a_question(parser: ModuleType) -> None:
    """Outside review r1 P1 on #1696: the agreed box is judged first, so `1.` and `2.` rows in a draft never make it a dialog."""
    rows = _rows("03-wrapped-draft-176")
    at = _wrap_row(rows)
    rows[at - 1] = "\x1b[0m\x1b[1m› \x1b[0m1. read the task file"
    rows[at] = "  2. make the worktree"
    found = parser.input_state("\n".join(rows), KEY)
    assert (found.state, found.text) == ("typed", "1. read the task file 2. make the worktree")


def test_codex_choices_without_the_questions_own_footer_are_not_a_dialog(
    parser: ModuleType,
) -> None:
    rows = [
        row for row in _rows("14-question-permissions") if not ("esc" in row and " back" in row)
    ]  # the footer row
    assert parser.input_state("\n".join(rows), KEY).state == "unknown"


def test_an_echo_row_is_never_read_as_the_box(parser: ModuleType) -> None:
    for name in ("07-echo-row-short", "11-echo-row-wrapped-empty-box"):
        found = parser.input_state("\n".join(_no_box(_rows(name))), KEY)
        assert (found.state, found.text) == ("unknown", ""), (
            name
        )  # no live box on the screen: no frame, never the sent line as a draft


def _real_home() -> str:
    return pwd.getpwuid(os.getuid()).pw_dir


def test_the_stored_screens_hold_no_host_name_no_user_no_home_path_and_no_private_word() -> None:
    """The coordinator's condition (a): the fixtures stay clean. The private words are matched by the guard's own code
    (`scripts/check_private_words.py`, whose list is outside the repository): only a path and a line are ever shown."""
    host = socket.gethostname().split(".")[0]
    user = pwd.getpwuid(os.getuid()).pw_name
    words = [w for w in (host, user) if len(w) >= 3]
    for name, text in sorted(SCREENS.items()):
        for word in words:
            assert not re.search(
                rf"(?<![A-Za-z0-9_]){re.escape(word)}(?![A-Za-z0-9_])", text, re.IGNORECASE
            ), f"{name}: the host or user name"
        assert _real_home() not in text and "/home/" not in text and "/Users/" not in text, (
            f"{name}: a home path"
        )
    guard = _load("check_private_words", ROOT / "scripts" / "check_private_words.py")
    entries = guard.read_list(
        Path(_real_home()) / ".config" / "crewhub-loops" / "private-words.txt"
    )
    rx = guard.matcher(entries or [])
    if rx is not None:  # a contributor without the list: the other checks above still ran
        found = [
            name for name, text in sorted(SCREENS.items()) if rx.search(text)
        ]  # the decoded screen: an escape never hides a word
        assert found == [], "a listed private word in these screens (the word is never shown)"
