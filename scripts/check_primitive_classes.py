#!/usr/bin/env python3
"""The primitives guard (check.sh, CL-664 step 7): a class string one of the five primitives owns is not written by hand in a screen file. Standard library only.

    check_primitive_classes.py <repo-root>

The five primitives (Button, Card, Chip, Menu, Field) emit their own classes through typed props (`Card.Body`, `Card variant=`, `Chip tone=`, `Button variant=` / `grip`, `Menu` trigger `caret` / `tone` and
`trigger="list"`, `Field control="custom"`, ...). CL-664 moved every screen onto them. This guard keeps it so: in a `.tsx` file of `apps/web/src` or `plugins/*/web`, outside
`components/primitives/` and outside the test files (`*.test.tsx`: a test may need a raw class as a fixture), a class string listed in REFUSED below, written at a CLASS POSITION
(`className=`, `class=`, `triggerClass=`, or a `className:` of an object, with any `...Class`/`...ClassName` name), is either on the allowlist (`scripts/primitive_class_allowlist.txt`) or refused.

THREAT MODEL: honest mistakes, not hostile code. One invariant: "a class string that one of the five primitives owns, in a screen file, is either on the allowlist or refused". What they own is
REFUSED below: the base classes (`btn`, `card`, `chip`, `field`, `menu`) and every variant, tone, part and kind class they emit, each with the typed prop that replaces it. SEEN = every string literal
inside the class attribute's value, on one line or over several: a plain string, the strings inside `{...}` (`cx("card-body", x)`, `a ? "chip-warn" : ""`) and the static parts and the
quoted strings inside a template's `${...}` (`card ${open ? "card-notice" : ""}`); the line reported is the token's own. NOT SEEN = a class that is computed: a variable, a call's result
defined elsewhere, a string assembled by concatenation or built from a prop; the guard does not try, whoever hides a class on purpose is not what it is for. A regular expression
literal that holds a quote inside a class expression (`className={/"/.test(v) ? "card" : ""}`) is a known blind spot (no parser here, as in the colours guard; the tree has none).
Comments are skipped (the colours guard's scanner is reused) and so is everything that is not a class position (a `data-testid`, an id, a translation key). A string or a brace at a class position that is never closed is not a class expression and is skipped (the pattern also matches ordinary text, `<p>Class: 'A</p>`);
a real class attribute that is never closed is not valid TSX, so the type check and the build of the same check.sh run fail on it, and the guard does not guess. A FALSE HIT is possible in three
shapes: a `className:` that is not a class (a TypeScript union of string literals typed `className: "a" | "b"`, a ternary's `className : "x"`) and attribute text inside an ordinary string
(`const s = 'className="card"'`); the answer is an allowlist entry with its reason (the tree has none today).

SHARED WORDS ARE NOT REFUSED: `sr-only`, `spinner`, `hint`, `label`, `end` and the base control classes `input`, `select`, `textarea` are other components' words as well as the primitives' (a screen's own
hint line, a visually hidden text, a form control it draws itself); refusing them would make every such screen a false hit. Only the classes that are the primitives' alone are refused.
THE SHELL PIECES are not hand-written primitives: `menu-tabs` and `menu-side` are Menu variants of the shell with their own pieces (`design/README.md`, "Section tabs and the section's side menu (CL-197)", line 34; `design/kit.css`
"variants of the Menu, no new component"): their compact dropdowns (`nav/CompactMenu.tsx`, `nav/SectionTabs.tsx`, `nav/SideMenu.tsx`) are lists of LINKS, which the Menu popup cannot draw, so they keep their classes through
file-scoped allowlist entries, as does the hand-built phone chip that opens a sheet (`mobile/pages/NewTicketPhone.tsx`).

HOW THE LIST STAYS TRUE: one more row of the guard reads the primitives themselves: a `btn-`, `chip-`, `card-`, `menu-`, `field-`, `input-`, `select-` or `textarea-` class literal in `components/primitives/*.tsx` that is in neither
REFUSED nor NOT_GUARDED (with its reason) is a finding, so a class a primitive gains tomorrow cannot be missed.
The row sees class LITERALS: a class a primitive builds from a template (Field's `${control}-sm`, which makes `input-sm` and `select-sm`) is not seen by the row and is listed in REFUSED by hand.

THE ALLOWLIST is data, one entry per line, each with its reason as a trailing comment (a line without a reason is an error):
    card-body @ apps/web/src/pages/Setup.tsx   # why this one file keeps it
    btn-grip                                    # allowed in every file (no bare entry exists today)
`string @ file` allows the string in that file only (a new site in another file fails); a bare `string` allows it anywhere. An entry that no longer matches anything in the tree,
or that names a string the guard does not refuse, is itself a refusal: a stale allowlist is a broken guard.

FAILS CLOSED: a missing, unreadable or undecodable allowlist, a line of it that cannot be parsed, a scope folder that does not exist or holds no file, a source file that cannot be read,
a `git` that cannot be started and a failed `git ls-files` exit 2 with one sentence, never a silent pass. Exit 0 clean, 1 refused (one sentence
per finding, naming the file, the line, the string and the prop to use), 2 the tool failed.
"""

import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_hex_colours import blank_comments  # noqa: E402  (the one comment scanner of the repo's guards)

ALLOWLIST = "scripts/primitive_class_allowlist.txt"
SCOPE_DIRS = ("apps/web/src", "plugins")
SCOPE_SPECS = (":(glob)apps/web/src/**/*.tsx", ":(glob)plugins/*/web/**/*.tsx")
PRIMITIVES_DIR = "apps/web/src/components/primitives/"

_VARIANT = 'Card variant="{}"'
_TONE = 'Chip tone="{}"'
REFUSED: dict[str, str] = {
    "card-body": 'Card.Body (as="form" when the form is the body)',
    "card-body-compact": "Card.Body compact",
    "card-header": "Card.Header",
    "card-bleed": "Card bleed",
    "card-feature": "Card feature",
    "card-title": "Card.Header title= or Card.Summary title=",
    "card-footer": "Card.Footer",
    "card-state": 'Card.State (a line of state in a card) or Card variant="state"',
    "card-accordion": _VARIANT.format("accordion"),
    "card-accordion-summary": "Card.Summary",
    "card-accordion-chevron": "Card.Summary",
    **{f"card-{v}": _VARIANT.format(v) for v in ("chart", "chat", "checklist", "diagram", "float", "graph-panel", "media", "node", "notice", "peek", "sheet", "wizard")},
    **{f"chip-{t}": _TONE.format(t) for t in ("warn", "prepared", "delivery", "milestone")},
    "chip-step-sub": "Chip.Step sub=",
    "chip-dot": "Chip.Dot",
    "chip-status": 'Menu trigger tone="status" (or Chip.Status)',
    "chip-rejected": 'Menu trigger tone="status-rejected" (or Chip.Status of a rejected ticket)',
    "chip-priority": 'Menu trigger tone="priority" (or Chip.Priority)',
    "btn-segmented": 'Button variant="segmented"',
    "btn-grip": "Button grip",
    "btn-wrap": "Button wrap",
    **{f"btn-{v}": f'Button variant="{v}"' for v in ("primary", "accent", "ghost", "danger", "link", "strip", "sort")},
    "btn": "Button",
    "card": "Card",
    "chip": "Chip (or one of its parts: Chip.Status, Chip.Person, ...)",
    "chip-attention": "Chip.Attention", "chip-blocked": "Chip.Blocked", "chip-check": "Chip.Check", "chip-edge": "Chip.Edge", "chip-edge-state": "Chip.Edge stateLabel=",
    "chip-label": "Chip.Label", "chip-link": "Chip.Link", "chip-person": "Chip.Person", "chip-progress": "Chip.Progress", "chip-questions": "Chip.Questions",
    "chip-stalled": "Chip.Stalled", "chip-step": "Chip.Step", "chip-step-label": "Chip.Step", "chip-step-num": "Chip.Step", "chip-waiting": "Chip.Waiting",
    "chip-icon": "Chip.Person iconOnly", "chip-link-inline": "Chip.Link inline",
    "chip-menu": 'Menu trigger variant="chip"',
    "kcard": 'Card variant="kanban" (the kanban card\'s class is `kcard`)',
    "column-collapsed": 'Card variant="column-collapsed"',
    "avatar-toggle": 'Button variant="avatar"',
    "toolbar-btn": 'Button variant="toolbar"',
    "btn-sm": 'Button size="sm"',
    "btn-icon": "Button iconOnly",
    "btn-kbd": "Button kbd=",
    # Menu: the list and its rows (`items`), and the variants that draw the rest
    "menu-wrap": "Menu (it draws its own wrapper; `className` styles it)",
    "menu": "Menu (a trigger and `items`, or `trigger=\"list\"` for the list of a sheet)",
    "menu-end": 'Menu align="end"',
    "menu-item": "a Menu item `{ label, ... }`",
    "is-danger": "a Menu item `{ danger: true }`",
    "menu-hint": "a Menu item `{ hint }`",
    "menu-text": "a Menu item's `label` (the combobox rows draw it)",
    "menu-label": "a Menu item `{ group: \"...\" }` (or `heading` of `trigger=\"list\"`)",
    "menu-sep": "a Menu item `{ separator: true }`",
    "menu-group-wrap": 'the combobox Menu\'s groups (`trigger="combobox"`)',
    "menu-group": 'the combobox Menu\'s groups (`trigger="combobox"`)',
    "menu-group-rows": 'the combobox Menu\'s groups (`trigger="combobox"`)',
    "menu-has-sub": "a Menu item with `submenu`",
    "menu-sub": "a Menu item with `submenu`",
    "menu-caret": "Menu trigger `caret: true` (the chip trigger draws its own)",
    "menu-combobox": 'Menu trigger="combobox"',
    "menu-search": 'Menu trigger="combobox" with `search`',
    "menu-note": 'Menu trigger="combobox" `note` or the strips Menu\'s `note`',
    "menu-foot": 'Menu trigger="combobox" `foot` or the strips Menu\'s `foot`',
    "menu-dot": 'Menu trigger="strips"',
    "menu-dot-n": 'Menu trigger="strips"',
    "menu-strips": 'Menu trigger="strips"',
    "menu-context": 'Menu trigger="context" (useContextMenu)',
    "menu-field": 'Menu trigger="context" with `form`',
    "menu-input": 'Menu trigger="context" with `form`',
    "menu-submit": 'Menu trigger="context" with `form`',
    "field-busy": 'Menu trigger="combobox" with `search` (its busy spinner)',
    # Field: the wrapper, the label of a checkbox, the code field
    "field": "Field (or `Field control=\"custom\"` for a wrapper around content that is not one native control)",
    "label-option": 'Field control="checkbox"',
    "field-code": 'Field control="code"',
    "field-code-row": 'Field control="code"',
    "input-code": 'Field control="code"',
    # Field classes that are Field's alone and carry none of the five prefixes
    "textarea-grow": 'Field control="textarea" autoGrow',
    "input-sm": 'Field size="sm"',
    "select-sm": 'Field control="select" size="sm"',
    "input-file": 'Field control="file"',
}

# Classes a primitive emits that are deliberately NOT refused, each with its reason (the primitives row below accepts these).
NOT_GUARDED: dict[str, str] = {
    "chip-meta": "allowed anywhere (the lead's answer of 12/11): a `meta` prop on the base chip would change the markup (Chip wraps its children in one span)",
}
TOKEN = re.compile(r"(?<![A-Za-z0-9_-])((?:btn|chip|card|menu|field|input|select|textarea)-[a-z0-9][a-z0-9-]*)")

CLASS_POS = re.compile(r"(?<![A-Za-z0-9_$])[A-Za-z]*[Cc]lass(?:Name)?\s*[=:]\s*")
ENTRY = re.compile(r"^(?P<s>[a-z][a-z0-9-]*)(?:\s*@\s*(?P<f>\S+))?\s+#\s*(?P<why>\S.*)$")


def _first_line(text: str) -> str:
    return (text.strip().splitlines() or [""])[0]


class _Unclosed(Exception):
    """A string or a brace at a class-position match that is never closed: not a class expression, that one match is skipped."""


class ToolError(Exception):
    """The guard could not do its job (exit 2)."""


def read_allowlist(root: Path) -> list[tuple[str, str | None, int]]:
    path = root / ALLOWLIST
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError) as e:  # a missing file, a directory, no permission, bytes that are not UTF-8
        raise ToolError(f"{ALLOWLIST} cannot be read ({_first_line(getattr(e, 'strerror', None) or str(e))}): the primitives guard fails closed") from e
    entries: list[tuple[str, str | None, int]] = []
    seen: set[tuple[str, str | None]] = set()
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = ENTRY.match(line)
        if m is None:
            raise ToolError(f"{ALLOWLIST}:{no}: cannot parse the line (want `string [@ file]  # reason`, the reason is required)")
        key = (m["s"], m["f"])
        if key in seen:
            raise ToolError(f"{ALLOWLIST}:{no}: the entry `{raw.strip().split('#')[0].strip()}` is listed twice")
        seen.add(key)
        entries.append((m["s"], m["f"], no))
    return entries


def _skip_string(text: str, i: int) -> int:
    """`i` is at an opening quote; the index after the string (a template's `${...}` is skipped whole).

    A string at a class position may hold newlines (a long `className="a\n  b"` is ordinary), unlike the colours guard's scanner, which ends a '...' or "..." string at the line end because
    JSX text holds apostrophes (`don't`); an apostrophe in JSX text is never at a class position. A string that is never closed is not a class expression (the class-position pattern also
    matches ordinary text such as `<p>Class: 'A</p>`): `_Unclosed` is raised and the caller skips that one match."""
    q = text[i]
    j = i + 1
    while j < len(text):
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if q == "`" and c == "$" and text[j + 1 : j + 2] == "{":
            j = _skip_braces(text, j + 1)
            continue
        if c == q:
            return j + 1
        j += 1
    raise _Unclosed


def _skip_braces(text: str, i: int) -> int:
    """`i` is at `{`; the index after its matching `}`."""
    depth = 0
    j = i
    while j < len(text):
        c = text[j]
        if c in "'\"`":
            j = _skip_string(text, j)
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    raise _Unclosed


def _literals(text: str, start: int, end: int) -> list[tuple[int, str]]:
    """The (offset, raw text) of every string literal in text[start:end], also the ones inside a template's `${...}`; a template's static parts are one entry each, at their own offset."""
    out: list[tuple[int, str]] = []
    j = start
    while j < end:
        c = text[j]
        if c not in "'\"`":
            j += 1
            continue
        k = _skip_string(text, j)
        if c != "`":
            out.append((j + 1, text[j + 1 : k - 1]))
        else:
            seg = j + 1
            m = j + 1
            while m < k - 1:
                if text[m] == "\\":
                    m += 2
                elif text[m] == "$" and text[m + 1 : m + 2] == "{":
                    out.append((seg, text[seg:m]))
                    close = _skip_braces(text, m + 1)
                    out.extend(_literals(text, m + 2, close - 1))
                    seg = m = close
                else:
                    m += 1
            out.append((seg, text[seg : k - 1]))
        j = k
    return out


def occurrences(text: str) -> list[tuple[int, str]]:
    """(line, class token) for every token of a literal written at a class position of a .tsx file (comments blanked first)."""
    stripped = blank_comments(text, ".tsx")
    found: list[tuple[int, str]] = []
    for m in CLASS_POS.finditer(stripped):
        i = m.end()
        if i >= len(stripped):
            continue
        try:
            if stripped[i] in "'\"`":
                end = _skip_string(stripped, i)
            elif stripped[i] == "{":
                end = _skip_braces(stripped, i)
            else:
                continue  # a variable or a call: a computed class, not seen on purpose
            literals = _literals(stripped, i, end)
        except _Unclosed:
            continue  # ordinary text that looks like a class position (`Class: 'A`), not a class expression: the other class positions are visited on their own
        for off, body in literals:
            for t in re.finditer(r"\S+", body):  # the line of the TOKEN, not of the literal's start
                found.append((stripped.count("\n", 0, off + t.start()) + 1, t.group()))
    return found


def scope_files(root: Path) -> list[str]:
    for d in SCOPE_DIRS:
        if not (root / d).is_dir():
            raise ToolError(f"the scope folder {d} does not exist: the primitives guard fails closed")
    try:
        ls = subprocess.run(  # noqa: S603
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *SCOPE_SPECS],  # noqa: S607
            cwd=root, capture_output=True, check=False,
        )
    except OSError as e:  # git is not installed or cannot be started
        raise ToolError(f"git cannot be started ({_first_line(str(e))}): the primitives guard fails closed") from e
    if ls.returncode != 0:
        raise ToolError(f"git ls-files failed ({_first_line(ls.stderr.decode(errors='replace'))})")
    files = sorted({f for f in ls.stdout.decode(errors="replace").split("\0")
                    if f and not f.startswith(PRIMITIVES_DIR) and not f.endswith(".test.tsx") and (root / f).is_file()})  # a test may need a raw class as a fixture
    if not files:
        raise ToolError("the scope holds no .tsx file: the primitives guard fails closed")
    return files


def primitives_row(root: Path) -> list[str]:
    """Keeps REFUSED true: a `btn-`, `chip-`, `card-`, `menu-` or `field-` class literal in components/primitives/*.tsx that is in neither REFUSED nor NOT_GUARDED is a finding."""
    out: list[str] = []
    prim = root / PRIMITIVES_DIR
    if not prim.is_dir():
        raise ToolError(f"{PRIMITIVES_DIR} does not exist: the primitives guard fails closed")
    files = sorted(prim.glob("*.tsx"))
    if not files:
        raise ToolError(f"{PRIMITIVES_DIR} holds no .tsx file: the primitives guard fails closed")
    for f in files:
        try:
            text = blank_comments(f.read_text(), ".tsx")
        except (OSError, UnicodeDecodeError) as e:
            raise ToolError(f"{f.name} cannot be read ({e})") from e
        for no, line in enumerate(text.splitlines(), 1):
            for m in TOKEN.finditer(line):
                if m[1] not in REFUSED and m[1] not in NOT_GUARDED:
                    out.append(f"{PRIMITIVES_DIR}{f.name}:{no}: the primitive emits \"{m[1]}\" but {Path(__file__).name} neither refuses nor names it: add it to REFUSED with its hint, or to NOT_GUARDED with its reason")
    return out


def _hint(tok: str) -> str:
    prop = REFUSED[tok]
    return prop if prop.startswith("there is no") else f"use {prop}"


def run(root: Path) -> list[str]:
    entries = read_allowlist(root)
    findings: list[str] = []
    used: set[tuple[str, str | None]] = set()
    allowed = {(s, f) for s, f, _ in entries}
    for rel in scope_files(root):
        try:
            text = (root / rel).read_text()
        except (OSError, UnicodeDecodeError) as e:
            raise ToolError(f"{rel} cannot be read ({e})") from e
        for line, tok in occurrences(text):
            if tok not in REFUSED:
                continue
            if (tok, rel) in allowed:
                used.add((tok, rel))
            elif (tok, None) in allowed:
                used.add((tok, None))
            else:
                findings.append(
                    f"{rel}:{line}: the class \"{tok}\" is written by hand; {_hint(tok)} "
                    f"(or, if this one must stay, add it to {ALLOWLIST} with its reason)"
                )
    findings.extend(primitives_row(root))
    for s, f, no in entries:
        if s not in REFUSED:
            findings.append(f"{ALLOWLIST}:{no}: \"{s}\" is not a class this guard refuses, so the entry means nothing: remove it")
        elif (s, f) not in used:
            where = f" in {f}" if f else " anywhere in the scope"
            findings.append(f"{ALLOWLIST}:{no}: the entry \"{s}\" matches nothing{where}: it is stale, remove it")
    return findings


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    try:
        findings = run(Path(sys.argv[1]))
    except ToolError as e:
        print(f"check_primitive_classes.py: {e}")
        return 2
    for f in findings:
        print(f)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
