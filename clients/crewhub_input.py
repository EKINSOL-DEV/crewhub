#!/usr/bin/env python3
"""Unsent-input parser for a herdr lane's visible screen (CL-27 W6a, PLAN-crewhub-loops-watchdog §5.2).

    input_state(ansi, key) -> InputState(state, text, hash, length, reason)

`ansi` is `herdr agent read NAME --source visible --format ansi --lines 12`. The parser looks at the
input box at the bottom of a Claude Code or Codex screen:

- `empty`   nothing in the box (the Codex placeholder counts as nothing);
- `ghost`   only faint (SGR 2) text: a suggestion the tool draws, not something anybody typed;
- `typed`   any visible character that is not faint (a paste placeholder counts as text);
- `dialog`  no input box, but a question the tool asks before or instead of it: the folder-trust,
  login or update screen of a starting Claude, or what is left of one above a shell prompt. The
  `❯` there marks a choice, not typed text (T67);
- `unknown` no frame, several glyph lines, a layout it cannot read, or anything hostile in the
  escape sequences (an unfinished or unexpected sequence, absurd parameters, more than 64 KiB).
  Never guessed, never an exception. `length` counts the solid characters the parser saw in a box
  it could not read, and is 0 when it saw no box at all.

`hash` is 16 hex characters of HMAC-SHA256 over the whitespace-normalised text with a key that lives
only on this machine (`${XDG_STATE_HOME:-~/.local/state}/crewhub/probe-input.key`, 0600, created on first
use): a short draft such as `yes` cannot be recovered from its hash. `length` is the text length. The text
itself only ever leaves this module through the return value; the CLI modes print hashes and lengths.

    herdr ... agent read ... | python3 clients/crewhub_input.py --lane --session S --name N --pane P --status idle
    ... | python3 clients/crewhub_input.py --report          (JSON lines in, {"v":1,"inputs":[...]} out)

`--lane` reads one screen from stdin (never a file: no screen is written to disk) and prints one JSON line
for a `typed` or `unknown` lane that holds at least one character, and nothing for anything else:
`empty`, `ghost`, `dialog`, a blank read, and every screen with length 0 (no frame: a shell prompt,
a pane too small to show the box, a working agent's partial screen). 0 characters is never unsent
text (T67). Stdlib only.
"""

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CLAUDE_GLYPH = "❯"  # ❯
CODEX_GLYPH = "›"  # ›
RULE_CHARS = frozenset("─━═")  # ─ ━ ═
CODEX_PLACEHOLDER = "Ask Codex to do anything"
MAX_READ = 64 * 1024  # one screen; more is not a screen
MAX_SGR_CHARS = 64
MAX_SGR_PARAMS = 32
MAX_REPORT_LINES = 200
KEY_BYTES = 32
IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}")

_TOKEN = re.compile(
    r"(?:\x1b\[|\x9b)(?P<params>[0-?]*)(?P<inter>[ -/]*)(?P<final>[@-~])"  # CSI, 7- or 8-bit
    r"|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"  # OSC, terminated
)
_ESC_OR_C1 = re.compile(
    r"[\x1b\x80-\x9f]"
)  # what is left of an escape sequence we did not read whole
_BAD_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1a\x1c-\x1f\x7f]")
_SGR_PARAMS = re.compile(r"[0-9;:]*")

Cell = tuple[str, bool, bool]  # character, faint, reverse


class Hostile(Exception):
    """A screen the parser refuses to interpret; the lane becomes `unknown`."""


@dataclass(frozen=True)
class InputState:
    state: str  # empty | ghost | typed | dialog | unknown
    text: str
    hash: str
    length: int
    reason: str = ""  # why `unknown`


def _digest(key: bytes, text: str) -> str:
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def _make(
    key: bytes, state: str, text: str = "", reason: str = "", length: int = 0
) -> InputState:
    if state in ("unknown", "dialog"):
        # nothing readable: the hash names the reason, so one pane reports it once; `length` is
        # what was seen in a box that could not be read, never text
        return InputState(state, "", _digest(key, f"{state}:{reason}"), length, reason)
    normal = " ".join(text.split())
    return InputState(state, normal, _digest(key, normal), len(normal))


def _apply_sgr(params: str, faint: bool, reverse: bool) -> tuple[bool, bool]:
    if len(params) > MAX_SGR_CHARS or not _SGR_PARAMS.fullmatch(params):
        raise Hostile("bad_sgr")
    parts = params.split(";") if params else [""]
    if len(parts) > MAX_SGR_PARAMS:
        raise Hostile("bad_sgr")
    i = 0
    while i < len(parts):
        part = parts[i]
        if ":" in part:  # sub-parameters (`4:3`, `38:2::r:g:b`): none of them is faint or reverse
            i += 1
            continue
        n = int(part) if part.isdigit() else 0
        if n == 0:
            faint = reverse = False
        elif n == 2:
            faint = True
        elif n == 22:
            faint = False
        elif n == 7:
            reverse = True
        elif n == 27:
            reverse = False
        elif n in (38, 48, 58):  # `;5;n` or `;2;r;g;b` are arguments, never faint or reverse
            kind = parts[i + 1] if i + 1 < len(parts) else ""
            i += 5 if kind == "2" else 3 if kind == "5" else 1
            continue
        i += 1
    return faint, reverse


def styled_lines(ansi: str) -> list[list[Cell]]:
    """Every line as (character, faint, reverse) cells. Every escape sequence is consumed whole; one
    that is unfinished, not SGR or absurd raises `Hostile` (the caller says `unknown`)."""
    lines: list[list[Cell]] = []
    for raw in ansi.replace("\r\n", "\n").replace("\r", "").split("\n"):
        cells: list[Cell] = []
        faint = reverse = False
        pos = 0

        def text(chunk: str, faint: bool, reverse: bool) -> None:
            if _ESC_OR_C1.search(chunk):
                raise Hostile("bad_escape")
            cells.extend((c, faint, reverse) for c in _BAD_CONTROL.sub("", chunk))

        for match in _TOKEN.finditer(raw):
            text(raw[pos : match.start()], faint, reverse)
            pos = match.end()
            if (
                match.group("final") is not None
            ):  # a CSI: only SGR (`m`, no intermediates) is allowed
                if match.group("final") != "m" or match.group("inter"):
                    raise Hostile("non_sgr_csi")
                faint, reverse = _apply_sgr(match.group("params"), faint, reverse)
        text(raw[pos:], faint, reverse)
        lines.append(cells)
    return lines


def _visible(cells: list[Cell]) -> str:
    return "".join(c for c, _, _ in cells)


def _is_rule(cells: list[Cell]) -> bool:
    text = _visible(cells).strip()
    return len(text) >= 8 and all(c in RULE_CHARS for c in text)


def _is_braille(char: str) -> bool:
    return "⠀" <= char <= "⣿"


def _strip_edges(cells: list[Cell]) -> list[Cell]:
    start, end = 0, len(cells)
    while start < end and cells[start][0].isspace():
        start += 1
    while end > start and cells[end - 1][0].isspace():
        end -= 1
    return cells[start:end]


def _classify(key: bytes, cells: list[Cell]) -> InputState:
    """The state of the box content (glyph and indent already removed)."""
    cells = _strip_edges([c for c in cells if not _is_braille(c[0])])
    text = "".join(c for c, _, _ in cells)
    if not text.strip() or (text.strip() == CODEX_PLACEHOLDER and all(f for _, f, _ in cells)):
        return _make(key, "empty")
    solid = [c for c in cells if not c[0].isspace()]
    if any(not faint and not rev for _, faint, rev in solid):
        return _make(key, "typed", text)
    if any(faint for _, faint, _ in solid):  # a reversed cell is the cursor, whatever it covers
        return _make(key, "ghost", text)
    return _make(key, "unknown", reason="cursor_only", length=len(solid))


def _solid_count(rows: list[list[Cell]], glyph: str) -> int:
    """How many characters somebody may have typed in a box the parser cannot read: visible, not
    faint, not the glyph, not decoration."""
    return sum(
        1
        for cells in rows
        for char, faint, _ in cells
        if not (faint or char.isspace() or char == glyph or _is_braille(char))
    )


def _after_glyph(cells: list[Cell], glyph: str) -> "list[Cell] | None":
    for i, (char, _, _) in enumerate(cells):
        if char.isspace():
            continue
        return cells[i + 1 :] if char == glyph else None
    return None


def _claude_frame(key: bytes, lines: list[list[Cell]]) -> "InputState | None":
    rules = [i for i, cells in enumerate(lines) if _is_rule(cells)]
    if len(rules) < 2:
        return None
    inner = lines[rules[-2] + 1 : rules[-1]]
    if not inner or _after_glyph(inner[0], CLAUDE_GLYPH) is None:
        return None
    if any(_after_glyph(cells, CLAUDE_GLYPH) is not None for cells in inner[1:]):
        return _make(
            key,
            "unknown",
            reason="several_glyph_lines",
            length=_solid_count(inner, CLAUDE_GLYPH),
        )
    first = _after_glyph(inner[0], CLAUDE_GLYPH) or []
    return _classify(
        key, first + [c for cells in inner[1:] for c in [("\n", False, False), *cells]]
    )


# CL-754: the codex box, as real screens drew it (the fixtures of services/api/tests/test_codex_box.py).
# THE LIMITS of what was seen: ONE codex version (0.159.0), ONE width (120 columns), the default theme, and NO
# approval raised by the model (only codex's own questions: the folder trust and /permissions). The styling read
# here is codex's drawing, not a contract: a new version is read against the fixtures again before it is trusted.
# What the screens showed:
# - the LIVE box's glyph is bold; every ECHO row's glyph (a line sent earlier, in the history above) is bold AND
#   faint, and the chosen row of a popup or of codex's own question is reversed. So the box is the ONE glyph row
#   whose glyph is neither faint nor reversed (an echo row is never the box); a second such row: `unknown`;
# - a draft longer than one row (wrapped, several lines, an inline paste) goes on in rows indented by exactly two
#   spaces (blank rows inside the draft stay blank); then ONE blank row; then the footer, one or two rows at the
#   bottom of the screen, the first holding " · " (the model and the folder). Popups are drawn ABOVE the box;
# - codex's own question has no box: a numbered choice carries the glyph (`› 1. Trust and continue`), and its own
#   footer says `enter select · esc back` or `enter continue · esc back`.
# ORDER (outside review r1 on #1696): the agreed box is judged FIRST, so a draft that holds a numbered list is still a draft; only
# a screen that is not the agreed box is looked at for a question, and a question needs its choices AND its footer.
# Fail closed: every shape other than exactly this stays `unknown` (the start and the stop keep their old road).
CODEX_FOOTER_ROWS = 2  # the most rows the footer took on the screens (model and folder; the hints or the warning)
_CODEX_CHOICE = re.compile(r"\d{1,2}\.\s+\S")  # what follows the glyph on a choice row of codex's own question
_CODEX_QUESTION_FOOTER = re.compile(r"\benter (?:select|continue)\b.*\besc back\b")  # the footer of codex's own question (the screens)


def _glyph_is_plain(cells: list[Cell]) -> bool:
    """The row's glyph is drawn neither faint (an echo row) nor reversed (a popup's or a question's chosen row)."""
    return next((not (faint or rev) for char, faint, rev in cells if not char.isspace()), False)


def _is_blank(cells: list[Cell]) -> bool:
    return not any(not c[0].isspace() and not _is_braille(c[0]) for c in cells)


def _codex_box(key: bytes, glyph_row: list[Cell], first: list[Cell], below: list[list[Cell]]) -> InputState:
    """The box from its glyph row down to the screen's end, in the one shape the screens showed, else `unknown`."""
    if all(_is_blank(cells) for cells in below):
        return _classify(key, first)  # one row, nothing under it (a short read)
    unreadable = _make(key, "unknown", reason="unreadable_wrap", length=_solid_count([glyph_row, *below], CODEX_GLYPH))
    gap = max(i for i, cells in enumerate(below) if _is_blank(cells)) if any(_is_blank(c) for c in below) else None
    if gap is None:
        return unreadable
    body, footer = below[:gap], below[gap + 1 :]
    if not 1 <= len(footer) <= CODEX_FOOTER_ROWS or " · " not in _visible(footer[0]):
        return unreadable
    if body and _classify(key, first).state != "typed":
        return unreadable  # rows under an empty box (the placeholder) or a faint one: not a draft
    rows: list[Cell] = list(first)
    for cells in body:
        if _is_blank(cells):
            rows.append(("\n", False, False))
            continue
        if _after_glyph(cells, CODEX_GLYPH) is not None:
            return _make(key, "unknown", reason="several_glyph_lines", length=_solid_count([glyph_row, *body], CODEX_GLYPH))
        text = _visible(cells)
        if not (text.startswith("  ") and not text[2:3].isspace()):
            return unreadable  # not the draft's two-space indent
        rows += [("\n", False, False), *cells[2:]]
    return _classify(key, rows)


def _codex_question(lines: list[list[Cell]], rows: list[int]) -> bool:
    """codex's own question: two or more numbered choice rows, one of them carrying the glyph, AND the question's own footer."""
    def choice(cells: list[Cell]) -> bool:
        return bool(_CODEX_CHOICE.match(_visible(cells).lstrip(" " + CODEX_GLYPH)))
    return (
        any(choice(lines[i]) for i in rows)
        and sum(1 for cells in lines if choice(cells)) >= 2
        and any(_CODEX_QUESTION_FOOTER.search(_visible(cells)) for cells in lines)
    )


def _codex_frame(key: bytes, lines: list[list[Cell]]) -> "InputState | None":
    rows = [i for i, cells in enumerate(lines) if _after_glyph(cells, CODEX_GLYPH) is not None]
    if not rows:
        return None
    plain = [i for i in rows if _glyph_is_plain(lines[i])]  # an echo row or a chosen row is never the box
    box: "InputState | None" = None
    if len(plain) == 1:
        index = plain[0]
        box = _codex_box(key, lines[index], _after_glyph(lines[index], CODEX_GLYPH) or [], lines[index + 1 :])
        if box.state != "unknown":
            return box  # the agreed box wins: a draft holding a numbered list is a draft
    elif len(plain) > 1:
        box = _make(key, "unknown", reason="several_glyph_lines", length=_solid_count([lines[i] for i in plain], CODEX_GLYPH))
    if _codex_question(lines, rows):
        return _make(key, "dialog", reason="dialog")
    if box is None and any(_CODEX_CHOICE.match(_visible(lines[i]).lstrip(" " + CODEX_GLYPH)) for i in rows):
        return _make(key, "unknown", reason="no_question_footer", length=0)  # choices without their footer: not called a question
    return box


# What a Claude screen that asks a question says under its choices, and the questions of a starting
# Claude (folder trust, login, update). Matched on the visible text of one line, outside any box.
DIALOG_FOOTERS = ("Enter to confirm", "Esc to cancel", "Esc to exit")
DIALOG_TITLES = (
    "Is this a project you created or one you trust",
    "Do you trust the files in this folder",
    "Select login method",
    "Paste code here if prompted",
    "Browser didn't open? Use the url below to sign in",
    "Choose the text style that looks best with your terminal",
)
_CHOICE = re.compile(r"\s*(?:[❯›]\s*)?\d{1,2}\.\s+\S")


def _is_dialog(lines: list[list[Cell]]) -> bool:
    """A screen without an input box that asks something: a known footer or title, or a list of
    numbered choices with the glyph on one of them."""
    texts = [_visible(cells) for cells in lines]
    if any(mark in text for text in texts for mark in (*DIALOG_FOOTERS, *DIALOG_TITLES)):
        return True
    choices = [text for text in texts if _CHOICE.match(text)]
    return len(choices) >= 2 and any(text.lstrip()[:1] in (CLAUDE_GLYPH, CODEX_GLYPH) for text in choices)


def input_state(ansi: str, key: bytes) -> InputState:
    """Never raises: whatever goes wrong, or looks hostile, the lane is `unknown`."""
    try:
        lines = styled_lines(ansi)
        found = _claude_frame(key, lines) or _codex_frame(key, lines)
        if found is None and _is_dialog(lines):
            return _make(key, "dialog", reason="dialog")
        return found or _make(key, "unknown", reason="no_frame")
    except Hostile as exc:
        return _make(key, "unknown", reason=str(exc))
    except Exception:  # noqa: BLE001 - a bug or a surprise on one lane must not stop the batch
        return _make(key, "unknown", reason="error")


# -- the local key -----------------------------------------------------------------------------


class ProbeKeyError(Exception):
    """The probe-local key cannot be read or created (the message never holds key material)."""


def key_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "crewhub" / "probe-input.key"


def _open_key_dir(path: Path) -> int:
    """A directory fd for the key's directory, checked on every call. Each component is opened from its
    parent's fd with `O_NOFOLLOW|O_DIRECTORY` (a symlink anywhere is refused); missing ones are made
    0700 and set to 0700 whatever the umask. The last one must be ours with no group or other bits."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    absolute = Path(os.path.abspath(path))
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in absolute.parts[1:]:
            try:
                nxt = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                old = os.umask(0o077)
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                finally:
                    os.umask(old)
                nxt = os.open(part, flags, dir_fd=fd)
                os.fchmod(nxt, 0o700)
            os.close(fd)
            fd = nxt
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ProbeKeyError(f"{absolute} must be a directory of yours with mode 0700")
        return fd
    except ProbeKeyError:
        os.close(fd)
        raise
    except OSError as exc:
        os.close(fd)
        raise ProbeKeyError(f"cannot use {absolute}: {type(exc).__name__}") from None


def _read_key(dir_fd: int, name: str, mode: int = 0o600) -> "bytes | None":
    try:
        fd = os.open(
            name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dir_fd
        )
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ProbeKeyError(f"cannot open the key file: {type(exc).__name__}") from None
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != mode
        ):
            raise ProbeKeyError(f"the key file must be a regular file of yours with mode {mode:04o}")
        raw = os.read(fd, 256).strip()
    finally:
        os.close(fd)
    if len(raw) != KEY_BYTES * 2 or not re.fullmatch(rb"[0-9a-f]+", raw):
        raise ProbeKeyError("the key file does not hold a probe key")
    return bytes.fromhex(raw.decode("ascii"))


def load_key(path: "Path | None" = None, mode: int = 0o600) -> bytes:
    """The key, read now, after the directory was checked (every call, not only the first). First use
    creates it: file 0600 written to a temp file in that directory and linked into place (`O_EXCL`,
    `O_NOFOLLOW`; two probes racing end up with the same key). CL-781: the service road's team probe
    names its own file and mode (the install's key folder, 0400); every other caller gets the default
    path and 0600, as before."""
    path = path or key_path()
    dir_fd = _open_key_dir(path.parent)
    try:
        found = _read_key(dir_fd, path.name, mode)
        if found is not None:
            return found
        tmp = f".{path.name}.{secrets.token_hex(6)}.tmp"
        try:
            fd = os.open(
                tmp,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                mode,
                dir_fd=dir_fd,
            )
            try:
                with os.fdopen(fd, "w", encoding="ascii") as handle:
                    os.fchmod(handle.fileno(), mode)
                    handle.write(secrets.token_hex(KEY_BYTES) + "\n")
                try:
                    os.link(tmp, path.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
                except FileExistsError:
                    pass  # another probe was first: use its key
            finally:
                os.unlink(tmp, dir_fd=dir_fd)
        except OSError as exc:
            raise ProbeKeyError(f"cannot create the key file: {type(exc).__name__}") from None
        found = _read_key(dir_fd, path.name, mode)
        if found is None:
            raise ProbeKeyError("cannot read the key file after creating it")
        return found
    finally:
        os.close(dir_fd)


# -- the CLI modes -----------------------------------------------------------------------------


def _ident(value: Any) -> "str | None":
    return value if isinstance(value, str) and IDENT.fullmatch(value) else None


def lane_report(
    data: bytes, overflow: bool, lane: dict[str, str], key: bytes
) -> "dict[str, Any] | None":
    """The report row for one lane's screen: only for a `typed` or `unknown` box that holds at
    least one character. None for `empty`, `ghost`, `dialog`, a blank read and length 0."""
    session, name, pane = (_ident(lane.get(k)) for k in ("session", "name", "pane"))
    if not (session and name and pane):
        return None
    if overflow:
        state = _make(key, "unknown", reason="overflow")
    elif not data.strip():
        return None  # nothing came back: not evidence of anything
    else:
        try:
            screen = data.decode("utf-8")  # strict: a stray 8-bit control byte is not text
        except UnicodeDecodeError:
            state = _make(key, "unknown", reason="bad_utf8")
        else:
            state = input_state(unicodedata.normalize("NFC", screen), key)
    if state.state not in ("typed", "unknown"):
        return None  # a ghost, an empty box or a dialog is never reported
    if state.length < 1:
        return None  # 0 characters is not unsent text, whatever the screen was (T67)
    return {
        "session": session,
        "name": name,
        "pane": pane,
        "status": lane.get("status") if lane.get("status") in ("idle", "done") else "idle",
        "state": state.state,
        "hash": state.hash,
        "length": state.length,
    }


def _read_screen(stream: Any) -> tuple[bytes, bool]:
    """At most MAX_READ bytes; the rest is drained so the writer never dies of a broken pipe."""
    data = stream.read(MAX_READ + 1)
    overflow = len(data) > MAX_READ
    if overflow:
        while stream.read(1 << 16):
            pass
    return data[:MAX_READ], overflow


def report_lines(lines: list[str]) -> dict[str, Any]:
    rows: list[Any] = []
    for line in lines[:MAX_REPORT_LINES]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return {"v": 1, "inputs": rows}


def main(argv: "list[str] | None" = None) -> int:
    parser = argparse.ArgumentParser(prog="crewhub_input", description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--lane", action="store_true", help="one screen on stdin, one JSON line out")
    mode.add_argument("--report", action="store_true", help="JSON lines on stdin, the PUT body out")
    for flag in ("session", "name", "pane", "status"):
        parser.add_argument(f"--{flag}")
    args = parser.parse_args(argv)
    if args.report:
        json.dump(report_lines(sys.stdin.read().splitlines()), sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
        return 0
    try:
        key = load_key()
    except ProbeKeyError as exc:
        print(f"crewhub_input: {exc}", file=sys.stderr)
        return 3
    data, overflow = _read_screen(sys.stdin.buffer)
    lane = {k: getattr(args, k) or "" for k in ("session", "name", "pane", "status")}
    row = lane_report(data, overflow, lane, key)
    if row is not None:
        print(json.dumps(row, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
