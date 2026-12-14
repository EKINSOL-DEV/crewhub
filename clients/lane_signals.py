#!/usr/bin/env python3
"""Signals on a lane's visible screen: regions and rules (CL-82 K1, PLAN-crewhub-loops-wake 3e, 3i, 5.1).

    classify(screen, status, rules=None) -> Signal | None
    extract_regions(screen, limits=None) -> Regions
    load_rules(path=DEFAULT_CONFIG) -> Rules          (the only I/O of this module: one config read)
    parse_rules(obj) -> Rules                          (pure; raises ConfigError)

`screen` is what `herdr agent read NAME --source visible` prints (plain text; ANSI colour sequences are
stripped, CRLF is fine). A screen with a NUL or any other control character (C0 except tab, newline and
carriage return; C1) left after the colour sequences is not a screen: no signal. Input is capped at 64 KiB.

THE RULES ARE LITERAL (ruling of the lead, the outside review on #187). The config holds no regex and no pattern language:
a rule is a list of terms, a term is a matcher (or a list of matchers, any of them), and a matcher is a few
literal phrases that this code compares with one line of the region: `equals`, `starts`, `ends`,
`contains` (several, in order), `option` (a numbered choice `1.`) and `then_digits` (digits after the prefix),
case-sensitive unless `ci`. Whitespace runs are one space, curly quotes are straight. A banner matcher has a
`mark` (the line starts with the mark in column 0, then a space): anything indented is a tool's output or
the agent's own text, and a line inside a drawn box is indented too: never a banner. There is no backtracking, so there is no way for a screen to stall a sweep.

WHEN A SIGNAL COUNTS. Every rule declares the herdr states it applies to (never `working`, a rule without
`status` is refused): a dialog, a question form or a model switch only while herdr itself says `blocked` (it
recognised an interactive UI), the model picker only under `unknown`, a banner whenever the lane is not
working. A dialog on an idle lane is scrollback. Anything ambiguous gives no signal: a miss costs less than a
false wake.

REGIONS (current screen, never scrollback):
- `form`  what a dialog or a question form draws:
    * with a prompt box that is the BOTTOM-most thing on the screen (Claude: two rules around the `❯` line and
      then its mode line; Codex: the `›` composer and a `model · directory` footer): the footer lines;
    * a box with anything else under it is stale (a dialog was drawn below it): the bottom-most form wins;
    * without a box: from the selected numbered choice (`❯ 2. Sonnet`, `› 1. Yes`) the lines after it and up
      to 8 non-empty lines before it, never above the last horizontal rule or the last transcript line (a
      tool call, a reply: what the agent said is not what the dialog asks);
    * without a choice: the lines after the last rule, at most 15.
- `tail`  the last 3 non-empty lines above the bottom-most prompt box. No box, no tail.
- `mode_line` the current Claude mode line, extracted here for the jobs parser (K3b), not read.

A region that cannot be found is empty: nothing is guessed. The result of `classify` carries the kind, the
rule id and the region name and **no text**, so nothing of the screen can leave through it (PLAN 3i).
Stdlib only (`unicodedata` for NFC), and nothing but the config file is ever read.
"""

import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "config" / "lane-signals.yaml"

RULE_ID = re.compile(r"[a-z][a-z0-9_]{1,40}\Z")  # the evidence format (K2a validates the same shape)
KINDS = frozenset({"dialog", "question", "capacity", "model_switch", "error"})
REGIONS = frozenset({"form", "tail"})
STATUSES = frozenset({"working", "idle", "done", "blocked", "unknown"})  # herdr agent_status
RULE_STATUSES = STATUSES - {"working"}  # a rule never applies to a working lane
PICKER_RULE = "model_picker_menu"  # the only rule that may (and must) read an `unknown` lane
BANNER_KINDS = frozenset({"capacity", "error"})

RULE_CHARS = frozenset("─━═╭╮╰╯┌┐└┘├┤┬┴┼")  # a horizontal rule (or a box edge) is at least 8 of these
CLAUDE_GLYPH = "❯"
CODEX_GLYPH = "›"
MODE_MARKS = ("⏵", "⏸")  # a Claude mode line starts with one of these
SHORTCUTS_FOOTER = "? for shortcuts"  # the mode line of the default permission mode
TRANSCRIPT_MARKS = ("•", "■", "└", "⎿", "●", "✻")  # what a transcript line starts with

VERSION = 4  # 4: the `login_expired` rule (CL-329)
MAX_RULES = 64
MAX_TERMS = 8
MAX_MATCHERS = 12
MAX_PHRASE = 120
MAX_CONTAINS = 4
MAX_MARKS = 4
MATCHER_KEYS = frozenset(
    {"equals", "starts", "ends", "contains", "then_digits", "mark", "ci", "option", "max_indent", "result"}
)
# CL-329: the ONE banner-kind rule that may be drawn without a banner mark: the tool's own login line, which Claude Code prints as a
# transcript line (optionally under its result mark `⎿`). It is held to the strictest matcher there is: the WHOLE line equals one fixed
# text (`equals`), at a small indent, in the tail. A tool's output that merely quotes it is longer or not alone on its line.
UNMARKED_BANNER_RULES = frozenset({"login_expired"})
RESULT_MARKS = ("⎿ ", "● ")  # the tool-result mark and the reply mark: the real pane draws "● Login expired · …" (CL-329 capture)
BANNER_INDENT = 0  # a banner starts in column 0: the harness draws it there, a tool or the agent never does
BANNER_MARKS = frozenset("■⚠✖▲")  # the only marks a banner may use (never a tool-result or reply mark)

_SGR = re.compile(r"\x1b\[[0-9;:]*m")  # colour only: any other escape leaves its ESC behind, and that is no screen
_CHOICE = re.compile(r"\s*[❯›]\s*\d{1,2}\.\s+\S")  # a dialog's selected choice, not the prompt
_OPTION = re.compile(r"\s{0,8}[❯›]?\s{0,4}\d{1,2}\.\s+\S")  # any numbered option line
_BAD_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")  # C0 but \t \n \r, C1, surrogates
_INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")
_SPACES = re.compile(r"[\xa0\u2007\u202f]")  # a no-break space is a space
_BOX_EDGES = re.compile(r"^\s*[│┃║][ ]?|[ ]?[│┃║]\s*$")  # the sides of a drawn box
_QUOTES = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"'})


class ConfigError(ValueError):
    """The signal config is not usable; the watcher exits 3."""


@dataclass(frozen=True)
class Limits:
    max_screen_bytes: int = 65536
    max_line_chars: int = 400
    tail_lines: int = 3
    max_form_lines: int = 40
    form_context: int = 8
    form_unanchored_lines: int = 15
    footer_lines: int = 4


@dataclass(frozen=True)
class Matcher:
    """A few literal phrases that one line of a region must show (all of those given)."""

    equals: str | None = None
    starts: str | None = None
    ends: str | None = None
    contains: tuple[str, ...] = ()
    then_digits: int | None = None
    marks: tuple[str, ...] = ()
    ci: bool = False
    option: int | None = None
    max_indent: int | None = None
    result: bool = False  # the line may sit under the tool-result mark `⎿` (CL-329)


Term = tuple[Matcher, ...]  # any of these


@dataclass(frozen=True)
class Rule:
    id: str
    kind: str
    region: str
    status: frozenset[str]  # the herdr states this rule applies to; never working, never empty
    all: tuple[Term, ...] = ()
    none: tuple[Matcher, ...] = ()


@dataclass(frozen=True)
class Rules:
    version: int
    limits: Limits
    rules: tuple[Rule, ...]


@dataclass(frozen=True)
class Regions:
    """What `extract_regions` found; the text stays in memory of the caller and is never sent."""

    form: tuple[str, ...] = ()
    tail: tuple[str, ...] = ()
    mode_line: str | None = None

    def lines(self, name: str) -> tuple[str, ...]:
        return getattr(self, name)  # type: ignore[no-any-return]


@dataclass(frozen=True)
class Signal:
    """Evidence of one rule: its kind, its id and the region it matched in. There is no text here."""

    kind: str
    rule: str
    region: str = field(default="form")


# -- the config -------------------------------------------------------------------------------------


def _phrase(rule_id: str, value: Any, what: str, ci: bool) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= MAX_PHRASE
        or _BAD_CONTROL.search(value)
        or "\n" in value
        or "\t" in value
        or "\r" in value
    ):
        raise ConfigError(f"{rule_id}: {what} is a literal phrase of 1 to {MAX_PHRASE} characters")
    phrase = " ".join(unicodedata.normalize("NFC", _SPACES.sub(" ", value)).translate(_QUOTES).split())
    if not phrase:
        raise ConfigError(f"{rule_id}: {what} is a literal phrase of 1 to {MAX_PHRASE} characters")
    return phrase.lower() if ci else phrase


def _matcher(rule_id: str, raw: Any) -> Matcher:
    if not isinstance(raw, dict):
        raise ConfigError(f"{rule_id}: a matcher is an object of literal phrases, never a pattern")
    unknown = set(raw) - MATCHER_KEYS
    if unknown:
        raise ConfigError(f"{rule_id}: unknown matcher fields {sorted(unknown)}")
    ci = raw.get("ci", False)
    if type(ci) is not bool:
        raise ConfigError(f"{rule_id}: ci is true or false")
    contains_raw = raw.get("contains", [])
    if not isinstance(contains_raw, list) or len(contains_raw) > MAX_CONTAINS:
        raise ConfigError(f"{rule_id}: contains is a short list of phrases")
    option = raw.get("option")
    if option is not None and (type(option) is not int or not 1 <= option <= 9):
        raise ConfigError(f"{rule_id}: option is a number from 1 to 9")
    digits = raw.get("then_digits")
    if digits is not None and (type(digits) is not int or not 1 <= digits <= 6 or "starts" not in raw):
        raise ConfigError(f"{rule_id}: then_digits is 1 to 6 digits after a starts phrase")
    marks_raw = raw.get("mark", [])
    if (
        not isinstance(marks_raw, list)
        or len(marks_raw) > MAX_MARKS
        or any(c not in BANNER_MARKS for c in marks_raw)
    ):
        raise ConfigError(f"{rule_id}: mark is a short list of single banner characters")
    indent = raw.get("max_indent")
    limit = BANNER_INDENT if marks_raw else 20
    if indent is not None and (type(indent) is not int or not 0 <= indent <= limit):
        raise ConfigError(f"{rule_id}: max_indent is a number from 0 to {limit}")
    result = raw.get("result", False)
    if type(result) is not bool:
        raise ConfigError(f"{rule_id}: result is true or false")
    matcher = Matcher(
        result=result,
        equals=_phrase(rule_id, raw["equals"], "equals", ci) if "equals" in raw else None,
        starts=_phrase(rule_id, raw["starts"], "starts", ci) if "starts" in raw else None,
        ends=_phrase(rule_id, raw["ends"], "ends", ci) if "ends" in raw else None,
        contains=tuple(_phrase(rule_id, p, "contains", ci) for p in contains_raw),
        then_digits=digits,
        marks=tuple(marks_raw),
        ci=ci,
        option=option,
        max_indent=indent if indent is not None else (BANNER_INDENT if marks_raw else None),
    )
    if not (matcher.equals or matcher.starts or matcher.ends or matcher.contains or matcher.option):
        raise ConfigError(f"{rule_id}: a matcher needs a phrase to look for")
    return matcher


def _term(rule_id: str, raw: Any) -> Term:
    items = raw if isinstance(raw, list) else [raw]
    if not 1 <= len(items) <= MAX_MATCHERS:
        raise ConfigError(f"{rule_id}: a term is one matcher or a short list of matchers")
    return tuple(_matcher(rule_id, item) for item in items)


def _int(limits: dict[str, Any], name: str, default: int, low: int, high: int) -> int:
    value = limits.get(name, default)
    if type(value) is not int or not low <= value <= high:
        raise ConfigError(f"limits.{name} is an integer from {low} to {high}")
    return value


def parse_rules(obj: Any) -> Rules:
    """Validate a loaded config. Pure: nothing is read here."""
    if not isinstance(obj, dict) or obj.get("version") != VERSION:
        raise ConfigError(f"the signal config is an object of version {VERSION}")
    limits_raw = obj.get("limits", {})
    if not isinstance(limits_raw, dict):
        raise ConfigError("limits is an object")
    limits = Limits(
        max_screen_bytes=_int(limits_raw, "max_screen_bytes", 65536, 1024, 1 << 20),
        max_line_chars=_int(limits_raw, "max_line_chars", 400, 40, 4000),
        tail_lines=_int(limits_raw, "tail_lines", 3, 1, 10),
        max_form_lines=_int(limits_raw, "max_form_lines", 40, 1, 200),
        form_context=_int(limits_raw, "form_context", 8, 1, 20),
        form_unanchored_lines=_int(limits_raw, "form_unanchored_lines", 15, 1, 60),
        footer_lines=_int(limits_raw, "footer_lines", 4, 1, 10),
    )
    raw_rules = obj.get("rules")
    if not isinstance(raw_rules, list) or not 1 <= len(raw_rules) <= MAX_RULES:
        raise ConfigError(f"rules is a list of 1 to {MAX_RULES} rules")
    rules: list[Rule] = []
    seen: set[str] = set()
    for raw in raw_rules:
        if not isinstance(raw, dict):
            raise ConfigError("a rule is an object")
        rule_id = raw.get("id")
        if not isinstance(rule_id, str) or not RULE_ID.fullmatch(rule_id):
            raise ConfigError("a rule id is [a-z][a-z0-9_]{1,40}")
        if rule_id in seen:
            raise ConfigError(f"{rule_id}: the id is used twice")
        seen.add(rule_id)
        kind, region = raw.get("kind"), raw.get("region")
        if not isinstance(kind, str) or kind not in KINDS:
            raise ConfigError(f"{rule_id}: kind is one of {sorted(KINDS)}")
        if not isinstance(region, str) or region not in REGIONS:
            raise ConfigError(f"{rule_id}: region is one of {sorted(REGIONS)}")
        status = raw.get("status")
        if (
            not isinstance(status, list)
            or not status
            or any(not isinstance(s, str) or s not in RULE_STATUSES for s in status)
            or len(set(status)) != len(status)
        ):
            raise ConfigError(
                f"{rule_id}: status is required: a list of herdr states from {sorted(RULE_STATUSES)} (never working)"
            )
        unknown = set(raw) - {"id", "kind", "region", "status", "all", "none"}
        if unknown:
            raise ConfigError(f"{rule_id}: unknown fields {sorted(unknown)}")
        if (rule_id == PICKER_RULE) != (kind == "model_switch" and status == ["unknown"]):
            raise ConfigError(f"{rule_id}: {PICKER_RULE} is the model_switch rule that reads unknown, and only it")
        if kind in BANNER_KINDS:
            if region != "tail":
                raise ConfigError(f"{rule_id}: a banner reads the tail")
        elif region != "form" or status != (["unknown"] if rule_id == PICKER_RULE else ["blocked"]):
            raise ConfigError(
                f"{rule_id}: a dialog, question or model switch reads the form while blocked"
                f" (only {PICKER_RULE} reads unknown, and only unknown)"
            )
        terms_raw = raw.get("all")
        if not isinstance(terms_raw, list) or not 1 <= len(terms_raw) <= MAX_TERMS:
            raise ConfigError(f"{rule_id}: all is a list of 1 to {MAX_TERMS} terms")
        none_raw = raw.get("none", [])
        if not isinstance(none_raw, list) or len(none_raw) > MAX_MATCHERS:
            raise ConfigError(f"{rule_id}: none is a short list of matchers")
        terms = tuple(_term(rule_id, term) for term in terms_raw)
        if kind in BANNER_KINDS and not all(m.marks for term in terms for m in term):
            only_lines = all(m.equals and m.max_indent is not None for term in terms for m in term)
            if rule_id not in UNMARKED_BANNER_RULES or not only_lines:
                raise ConfigError(f"{rule_id}: every matcher of a banner carries the column-0 mark itself")
        rules.append(
            Rule(
                id=rule_id,
                kind=kind,
                region=region,
                status=frozenset(status),
                all=terms,
                none=tuple(_matcher(rule_id, item) for item in none_raw),
            )
        )
    return Rules(version=VERSION, limits=limits, rules=tuple(rules))


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ConfigError("a key is given twice in one object")
    return dict(pairs)


def load_rules(path: Path | str = DEFAULT_CONFIG) -> Rules:
    """The one read of this module. The file is JSON (written as YAML-compatible JSON)."""
    try:
        with open(path, encoding="utf-8") as handle:
            raw = handle.read(1 << 20)
        return parse_rules(json.loads(raw, object_pairs_hook=_no_duplicates))
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        if isinstance(exc, ConfigError):
            raise
        raise ConfigError(f"the signal config cannot be read: {type(exc).__name__}") from None


_cache: dict[str, Rules] = {}


def default_rules() -> Rules:
    if "default" not in _cache:
        _cache["default"] = load_rules()
    return _cache["default"]


# -- the screen -------------------------------------------------------------------------------------


SGR_PLAIN = frozenset({0, 1, 2, 3, 4, 22, 23, 24, 39, 49})
SGR_COLOURS = frozenset(range(30, 38)) | frozenset(range(40, 48)) | frozenset(range(90, 98)) | frozenset(range(100, 108))


def _sgr_allowed(body: str) -> bool:
    """A colour sequence says only what a person sees in colour: a fixed set of integer parameters (any
    spelling of a number is its value: `08` is 8) and 38/48 with `5;n` or `2;r;g;b`. Anything else (conceal,
    blink, reverse, ...) changes what is shown: no screen."""
    parts = body.replace(":", ";").split(";")
    values = []
    for part in parts:
        if len(part) > 4:
            return False
        values.append(int(part) if part else 0)
    index = 0
    while index < len(values):
        value = values[index]
        if value in (38, 48):
            kind = values[index + 1] if index + 1 < len(values) else -1
            width = 3 if kind == 5 else 5 if kind == 2 else 0
            if not width or index + width > len(values) or any(v > 255 for v in values[index + 2 : index + width]):
                return False
            index += width
        elif value in SGR_PLAIN or value in SGR_COLOURS:
            index += 1
        else:
            return False
    return True


def _colour_only(match: "re.Match[str]") -> str:
    """The sequence is removed when it is a plain colour one; otherwise its ESC stays and no screen follows."""
    body = match.group(0)[2:-1]
    return "" if _sgr_allowed(body) else "\x1b"


def _lines(screen: Any, limits: Limits) -> list[str] | None:
    """The visible lines, cleaned; None for input that is not a screen (not text, too big, or a control
    character other than colour sequences, tab, newline and carriage return)."""
    if not isinstance(screen, str) or len(screen) > limits.max_screen_bytes:
        return None
    if len(screen.encode("utf-8", "replace")) > limits.max_screen_bytes:
        return None
    text = screen.replace("\r\n", "\n")
    if "\r" in text:
        return None  # a lone carriage return moves the cursor: ambiguous
    text = _SGR.sub(_colour_only, text)  # an OSC, any other escape, a refused SGR keeps its ESC: no screen
    if _BAD_CONTROL.search(text):
        return None
    text = _SPACES.sub(" ", _INVISIBLE.sub("", text.replace("\t", " ")))
    text = unicodedata.normalize("NFC", text)
    lines = []
    for line in text.split("\n"):
        line = line.rstrip()[: limits.max_line_chars]
        # a line inside a drawn box keeps one column of indent: the harness's own banner is never boxed
        lines.append(" " + _BOX_EDGES.sub("", line) if line.lstrip()[:1] in ("│", "┃", "║") else line)
    return lines


def _is_rule(line: str) -> bool:
    text = line.strip()
    return len(text) >= 8 and all(c in RULE_CHARS for c in text)


def _is_braille(line: str) -> bool:
    text = "".join(line.split())
    return bool(text) and all("⠀" <= c <= "⣿" for c in text)


def _decoration(line: str) -> bool:
    """A line that says nothing: blank, a rule, braille dots, a spinner line."""
    return not line.strip() or _is_rule(line) or _is_braille(line) or line.lstrip().startswith("✻")


def _glyph(line: str) -> str | None:
    text = line.lstrip()
    return text[0] if text and text[0] in (CLAUDE_GLYPH, CODEX_GLYPH) else None


def _codex_box(lines: list[str]) -> int | None:
    """The Codex composer when it is the bottom-most thing: the last `›` line that is not a choice, with
    nothing under it but at most two lines (a typed continuation) and the footer `model · directory`. A past
    user message is also shown as `› text`, but a transcript follows it; a dialog drawn below a stale
    composer has more lines and no such footer: that composer is stale."""
    for index in range(len(lines) - 1, -1, -1):
        if _glyph(lines[index]) != CODEX_GLYPH or _CHOICE.match(lines[index]):
            continue
        rest = [line for line in lines[index + 1 :] if not _decoration(line)]
        if not rest:
            return index
        footer = rest[-1].lstrip()
        if len(rest) > 3 or "·" not in footer or footer.startswith(MODE_MARKS) or "ctrl+" in footer:
            return None
        if any(
            line.lstrip().startswith(TRANSCRIPT_MARKS) or _OPTION.match(line) for line in rest[:-1]
        ):
            return None
        return index
    return None


def _claude_footer(under: list[str]) -> bool:
    """What stands under Claude's box when it is the bottom-most thing: its mode line (and nothing that
    is a transcript line or an option)."""
    if not 1 <= len(under) <= 2:
        return False
    first = under[0].lstrip()
    if not (first.startswith(MODE_MARKS) or first.strip() == SHORTCUTS_FOOTER):
        return False
    return not any(
        line.lstrip().startswith(TRANSCRIPT_MARKS) or _OPTION.match(line) for line in under[1:]
    )


def _claude_box(lines: list[str], rules: list[int]) -> tuple[int, int] | None:
    """The lowest two-rule frame whose first inner line is the `❯` prompt (not a numbered choice), but only
    when it is the bottom-most thing on the screen: its mode line is all that follows. A frame with
    anything else under it is stale (a dialog was drawn below): None, and the bottom-most form wins."""
    for i in range(len(rules) - 2, -1, -1):
        inner = lines[rules[i] + 1 : rules[i + 1]]
        if inner and _glyph(inner[0]) == CLAUDE_GLYPH and not _CHOICE.match(inner[0]) and len(inner) <= 12:
            under = [line for line in lines[rules[i + 1] + 1 :] if not _decoration(line)]
            return (rules[i], rules[i + 1]) if _claude_footer(under) else None
    return None


def _has_claude_frame(lines: list[str], rules: list[int]) -> bool:
    """Any two-rule frame with the `❯` prompt in it, stale or not: this is a Claude screen."""
    return any(
        (inner := lines[rules[i] + 1 : rules[i + 1]]) and _glyph(inner[0]) == CLAUDE_GLYPH
        for i in range(len(rules) - 1)
    )


def _choices(lines: list[str], start: int) -> list[int]:
    """The selected numbered choices from `start`. A real dialog lists its options next to the selected
    one: among the three non-empty lines around it there is another option, and the lines after it are
    no transcript. A past user message (`› 1. Fix the tests`) has a transcript after it: no choice."""
    found = []
    for i in range(start, len(lines)):
        if not _CHOICE.match(lines[i]):
            continue
        before = [line for line in lines[max(start, i - 8) : i] if line.strip()][-3:]
        after = [line for line in lines[i + 1 : i + 9] if line.strip()][:3]
        if any(_OPTION.match(line) for line in before + after) and not any(
            line.lstrip().startswith(TRANSCRIPT_MARKS) for line in after
        ):
            found.append(i)
    return found


def extract_regions(screen: Any, limits: Limits | None = None) -> Regions:
    """The regions of the current screen. Empty where the layout is not recognised; never raises."""
    limits = limits or Limits()
    lines = _lines(screen, limits)
    if lines is None:
        return Regions()
    rules = [i for i, line in enumerate(lines) if _is_rule(line)]
    claude = _claude_box(lines, rules)
    claude_frame = claude is not None or _has_claude_frame(lines, rules)
    codex = None if claude_frame else _codex_box(lines)
    top = claude[0] if claude is not None else codex

    form: tuple[str, ...]
    mode_line = None
    if claude is not None:
        under = [line for line in lines[claude[1] + 1 :] if not _decoration(line)]
        form = tuple(under[: limits.footer_lines])
    elif codex is not None:
        under = [line for line in lines[codex + 1 :] if not _decoration(line)]
        form = tuple(under[-limits.footer_lines :])
    else:
        start = rules[-1] + 1 if rules else 0
        if len(rules) >= 2 and lines[rules[-1]].lstrip()[:1] in ("╰", "└"):
            start = rules[-2] + 1  # a drawn box: its form is between its top and its bottom edge
        choices = _choices(lines, start)
        if choices:
            # the question stands between the last transcript line (a tool call, a reply) and the choice
            marks = [
                i for i in range(start, choices[-1]) if lines[i].lstrip().startswith(TRANSCRIPT_MARKS)
            ]
            first = marks[-1] + 1 if marks else start
            before = [line for line in lines[first : choices[-1]] if not _decoration(line)]
            after = [line for line in lines[choices[-1] :] if not _decoration(line)]
            form = tuple((before[-limits.form_context :] + after)[-limits.max_form_lines :])
        else:
            after = [line for line in lines[start:] if not _decoration(line)] if rules else []
            form = tuple(after[-limits.form_unanchored_lines :])
    if rules:
        floor = claude[1] if claude is not None else rules[-1]
        for line in reversed([line for line in lines[floor + 1 :] if line.strip()]):
            if line.lstrip().startswith(MODE_MARKS):
                mode_line = line.strip()
                break
    tail: tuple[str, ...] = ()
    if top is not None:
        above = [line for line in lines[:top] if not _decoration(line)]
        tail = tuple(above[-limits.tail_lines :])
    return Regions(form=form, tail=tail, mode_line=mode_line)


# -- the rules: literal phrases against the lines of a region ---------------------------------------


def _norm(line: str) -> str:
    return " ".join(line.translate(_QUOTES).split())


def _line_matches(matcher: Matcher, raw: str) -> bool:
    text = _norm(raw)
    if not text:
        return False
    indent = len(raw) - len(raw.lstrip())
    if matcher.max_indent is not None and indent > matcher.max_indent:
        return False  # indented output: a tool's, not the harness's
    if matcher.result and text.startswith(RESULT_MARKS):
        text = text[2:]  # the result or reply mark the line may carry (CL-329); only these two
    if matcher.marks:
        if text[0] not in matcher.marks or text[1:2] != " ":
            return False
        text = text[2:]
    if matcher.option is not None:
        item = text[1:].lstrip() if text[:1] in (CLAUDE_GLYPH, CODEX_GLYPH, ">") else text
        prefix = f"{matcher.option}. "
        if not item.startswith(prefix) or not item[len(prefix) :].strip():
            return False
    if matcher.ci:
        text = text.lower()
    if matcher.equals is not None and text != matcher.equals:
        return False
    if matcher.starts is not None:
        if not text.startswith(matcher.starts):
            return False
        if matcher.then_digits is not None:
            rest = text[len(matcher.starts) :].lstrip()
            digits = len(rest) - len(rest.lstrip("0123456789"))
            if digits < matcher.then_digits:
                return False
    if matcher.ends is not None and not text.endswith(matcher.ends):
        return False
    position = 0
    for phrase in matcher.contains:
        found = text.find(phrase, position)
        if found < 0:
            return False
        position = found + len(phrase)
    return True


def _term_matches(term: Term, lines: tuple[str, ...]) -> bool:
    return any(_line_matches(matcher, line) for matcher in term for line in lines)


def _matches(rule: Rule, lines: tuple[str, ...]) -> bool:
    if not lines:
        return False
    if not all(_term_matches(term, lines) for term in rule.all):
        return False
    return not any(_line_matches(matcher, line) for matcher in rule.none for line in lines)


def classify(screen: Any, status: str | None, rules: Rules | None = None) -> Signal | None:
    """The first rule (in config order) that applies to herdr's `agent_status` and matches in its region, or
    None. A rule applies only to the statuses it declares: with no status, or a status no rule names, nothing
    applies. Never raises (but a ConfigError of the default config)."""
    try:
        active = rules or default_rules()
        if status not in RULE_STATUSES:
            return None
        regions = extract_regions(screen, active.limits)
        hits = [
            rule
            for rule in active.rules
            if status in rule.status and _matches(rule, regions.lines(rule.region))
        ]
        # two kinds in one form (a command that quotes another dialog) is ambiguous: no signal
        if hits and (
            hits[0].kind in BANNER_KINDS or all(rule.kind == hits[0].kind for rule in hits)
        ):
            return Signal(kind=hits[0].kind, rule=hits[0].id, region=hits[0].region)
    except ConfigError:
        raise
    except Exception:  # noqa: BLE001 - one odd screen must not stop a sweep: no signal
        return None
    return None
