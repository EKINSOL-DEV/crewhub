"""Stage 1 of the agents inventory: the import (CL-41 AG1b, PLAN-crewhub-loops-agents §3.1).

The files decide: `agents.tsv` (the lanes), `MODELS.md` (profiles, accounts, the temporary rules)
and `nameplates.toml`. `import_inventory` reads the three texts and replaces the inventory in one
transaction; with `dry_run` the same work is done and rolled back, so the report of a dry run is
the report of the real run. It is repeatable: a lane keeps its id, a profile keeps its id.

What this module never does:
  * write a file. It gets texts, not paths; the command line opens the three files for reading.
  * guess. A row that does not parse is a `Problem` with its file and line, and the other rows go
    on. Start arguments are read by an allowlist of flags per kind; an unknown flag refuses the
    row. A known alias is mapped and listed (`Alias`).
  * keep a secret. A key-shaped value refuses its row, and no message repeats a value.

A lane with the name of an agent is linked to it (one live lane, else none), and only when the
file and the agent name the same session. The import never changes the session of an agent: that
is routing, and it has its own, authorised operation. A lane whose session differs is reported
(`session:mismatch`) and left as it was; should a session change all the same, the whole import is
rolled back.

The import never makes a temporary rule active. Every rule of MODELS.md comes in as an inactive
override (ended at its birth) and is reported (`rule:imported_inactive`); making a rule active is
an act of an admin, later and elsewhere. What the import reads of a rule, its end, its roles, its
start command, is information for that admin and decides nothing: no text of a file, however it
is written, leads to an override that is live. There is no code path that inserts one, an update
never touches the end of a row, a live override of the import that should exist is ended, and the
whole import is rolled back should a live override appear all the same (`override_active`).

Exception (CL-68, T83; unconditional since CL-70, the switch is gone): with an owner who is an
enabled admin, a rule whose raw text is EXACTLY the form below, and only that, is made active by
the import. Everything else stays as described: inactive and reported (`rule:manual_condition`).
The exact form is matched on the raw text and never normalised (see `_exact_rules`); each activation
and deactivation is audited, with the importer as the actor, and is in the report. Without an owner
(`owner_user_id` None, or no enabled admin) nothing of this code runs: the import is what it was.

A rule is found by its heading, `**TIJDELIJKE REGEL …**` or `**TEMPORARY RULE …**`, and is read
best in this form:

    > **TEMPORARY RULE 2 — valid until Wed 2026-09-30 15:00 — roles: builders, qa-workers.**
    > `claude --model claude-fable-5-1 --effort medium`

The roles are keys of the role table; without them a rule has nowhere to go and is reported, not
imported. The report says where a rule holds more than this form (its heading, its end, its
block), as a hint for the reader.
"""

import dataclasses
import hashlib
import json
import re
import sqlite3
import tomllib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.agents import FREEZE_KEY
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_validation as rules
from crewhub_loops.domain.planned import is_planned
from crewhub_loops.domain.project_rules import validate_session
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.textsafe import BAD_CHARS, clean_text
from crewhub_loops.timeutil import now_iso, parse_iso, to_iso

TSV = "agents.tsv"
MODELS_MD = "MODELS.md"
NAMEPLATES = "nameplates.toml"
FILES = (TSV, MODELS_MD, NAMEPLATES)
AUTHORITY_KEY = "lanes_authority"
# CL-268: HOW the authority became `db`: `fresh` (the seed of a new database; the host's
# inventory files were never adopted) or `cutover` (the owner's approved cutover). No row on a
# database that is `db`: it got there by the cutover, before this key existed.
AUTHORITY_ORIGIN_KEY = "lanes_authority_origin"
IMPORTER = "system"  # the command line has no principal of its own
TIMEZONE = "Europe/Brussels"  # the moments in MODELS.md are the pc's local time
MAX_BYTES = 1024 * 1024
NOTE_MAX = 500

ALIASES = {"--dangerously-skip-permissions": ("--permission-mode", "bypassPermissions")}
_UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
# Digits are ASCII digits everywhere: `\d` alone also takes the digits of other scripts.
_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b", re.A)
_RECOVER_RE = re.compile(r"^split (\S+) (\S+)$")
_BACKTICK_RE = re.compile(r"`([^`]*)`")
_RULE_RE = re.compile(r"\*\*\s*(?:TIJDELIJKE REGEL|TEMPORARY RULE)\b")
_TITLE_RE = re.compile(r"(?:TIJDELIJKE REGEL|TEMPORARY RULE)(?: [0-9]{1,3})?")
_QUOTED_RE = re.compile(r" {0,3}>")
_QUOTE_MARKS_RE = re.compile(r"^[ \t]*(?:>[ \t]*)*")
_END_RE = re.compile(r"(?:geldig tot|valid until)\s+(.*)", re.I | re.S)
# A moment: `2026-09-30 15:00`, with the day of the week in front of it or without. The day is
# one of these and is the day of that date; the time is the pc's (`TIMEZONE`).
_MOMENT_RE = re.compile(
    r"(?:([a-z]{2,3})\s+)?(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})\b\s*", re.I | re.A
)
WEEKDAYS = (
    ("ma", "di", "wo", "do", "vr", "za", "zo"),
    ("mon", "tue", "wed", "thu", "fri", "sat", "sun"),
)
_OR_UNTIL_RE = re.compile(r"(?:of tot|or until)\s+", re.I)
_QUOTA_RE = re.compile(r"account\s+\d{1,2}\s+(?:op is|is used up)", re.I | re.A)
_ROLES_RE = re.compile(r"(?:rollen|roles):\s*(.*)", re.I | re.S)
_ROLE_KEY_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
# The body of a rule that the import has read all of: one start command, and nothing else.
_COMMAND_ONLY_RE = re.compile(r"`[^`]+`")
# The one form that may be made active (CL-68). ASCII except the em dash; fullmatch on one raw line.
_KEYS = r"[a-z0-9][a-z0-9_-]{0,39}(?:, [a-z0-9][a-z0-9_-]{0,39})*"
_STAMP = r"([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2})"
_EXACT_HEADINGS = tuple(
    re.compile(
        rf"> \*\*({title})(?: [0-9]{{1,3}})? \u2014 {until} {_STAMP}"
        rf" \u2014 {roles}: ({_KEYS})\.\*\*"
    )
    for title, until, roles in (
        ("TIJDELIJKE REGEL", "geldig tot", "rollen"),
        ("TEMPORARY RULE", "valid until", "roles"),
    )
)
_EXACT_COMMAND_RE = re.compile(r"> `([ -_a-~]+)`")  # printable ASCII but the backtick
_FENCE_RE = re.compile(r" {0,3}(`{3,}|~{3,})")
_RESETS_RE = re.compile(r"\baccount\s+(\d{1,2}):\s+([a-z]{2,3}\s+\d{2}:\d{2})", re.I | re.A)
ACCOUNT_MAX = 99
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
_LINK_SCHEMES = ("https://", "http://", "file://")


class ImportRefused(Exception):  # noqa: N818 - a refusal of the whole run, named as the CLI says it
    """The whole import is refused (nothing was read into the database)."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class Problem:
    """A row that was not imported, or (the message says so) came in inactive. `message` names
    the field and the rule, never the value."""

    file: str
    line: int
    code: str
    message: str


@dataclass(frozen=True)
class Alias:
    file: str
    line: int
    found: str
    mapped: str


@dataclass
class Lane:
    line: int
    session: str
    name: str
    kind: str
    pane: str | None = None
    workspace: str | None = None
    anchor_pane: str | None = None
    split_direction: str | None = None
    cwd: str | None = None
    resume_ids: dict[str, str] = field(default_factory=dict)
    model: str | None = None
    effort: str | None = None
    permission_mode: str = "default"
    env: dict[str, str] = field(default_factory=dict)
    config_dir: str | None = None
    # CL-744: the program's own folder, from its kind's variable (CODEX_HOME, OPENCODE_CONFIG_DIR)
    program_dir: str | None = None
    closed: bool = False
    closed_note: str | None = None
    closed_on: str | None = None


@dataclass
class Profile:
    line: int
    key: str
    variant: str
    label: str
    kind: str | None
    model: str
    effort: str | None
    members_text: str
    model_from_name: bool = False  # no start flags: the model is the name the table shows


@dataclass
class Account:
    line: int
    id: int
    label: str
    config_dir: str | None
    resets: str | None = None


@dataclass
class Rule:
    line: int
    reason: str
    roles: list[str]
    conditions: list[str]  # "heading", "end", "block": where it holds more than the plain form
    model: str | None
    effort: str | None
    config_dir: str | None
    until: str | None
    ends_on_quota: bool
    exact: bool = False  # the raw text is the exact form and its end is ahead (CL-68)


@dataclass
class Nameplate:
    line: int
    key: str
    name: str
    title: str
    color: str | None
    links: list[dict[str, str]]


@dataclass
class Counts:
    added: int = 0
    changed: int = 0
    unchanged: int = 0
    removed: int = 0

    def line(self) -> str:
        return (
            f"{self.added} added, {self.changed} changed, {self.unchanged} unchanged,"
            f" {self.removed} removed"
        )


@dataclass
class Report:
    dry_run: bool
    checksums: dict[str, str] = field(default_factory=dict)
    lanes: Counts = field(default_factory=Counts)
    profiles: Counts = field(default_factory=Counts)
    accounts: Counts = field(default_factory=Counts)
    overrides: Counts = field(default_factory=Counts)
    nameplates: Counts = field(default_factory=Counts)
    nameplates_without_lane: list[str] = field(default_factory=list)
    lanes_without_agent: list[str] = field(default_factory=list)
    lanes_without_profile: list[str] = field(default_factory=list)
    overrides_inactive: list[str] = field(default_factory=list)
    overrides_activated: list[str] = field(default_factory=list)
    overrides_deactivated: list[str] = field(default_factory=list)
    aliases: list[Alias] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)


class _RowError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def _checked[T](validate: Callable[..., T], *args: Any) -> T:
    """Run a rule of `agent_validation`; its refusal becomes the row's problem, without the
    value."""
    try:
        return validate(*args)
    except ApiError as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        where = detail.get("field", "value")
        why = detail.get("reason", exc.code)
        raise _RowError(f"{where}:{why}", f"{where}: {exc.message}") from None


def secretish(text: str) -> bool:
    """Key-shaped text. A session id (a uuid) is not a key: notes and links hold them."""
    return rules.key_like(_UUID_RE.sub("", text))


def _plain(text: str, what: str, limit: int) -> str:
    """Free text of a file: no control characters, not key-shaped, clipped to the column."""
    if secretish(text):
        raise _RowError(f"{what}:key_like", f"{what}: looks like a key")
    return clean_text(text)[:limit]


# -- agents.tsv ------------------------------------------------------------------------------------


def _take(tokens: list[str], index: int, flag: str) -> str:
    if index + 1 >= len(tokens):
        raise _RowError("args:value_missing", f"args: {flag} has no value")
    return tokens[index + 1]


def parse_arguments(kind: str, text: str) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """The start arguments of a row, by the allowlist of its kind: `model`, `effort`,
    `permission_mode` and `resume`, whichever are there, and the aliases that were mapped. Anything
    else refuses the row: an argument is never carried along unread."""
    tokens = text.split()
    found: dict[str, str] = {}
    aliases: list[tuple[str, str]] = []

    def put(name: str, value: str) -> None:
        if name in found:
            raise _RowError("args:duplicate", f"args: {name} is given twice")
        found[name] = value

    index = 0
    if kind == "codex" and tokens[:1] == ["resume"]:
        put("resume", _take(tokens, 0, "resume"))
        index = 2
    flags: dict[str, dict[str, str]] = {
        "claude": {
            "--model": "model",
            "--effort": "effort",
            "--permission-mode": "permission_mode",
            "--resume": "resume",
            "--disallowedTools": "question_off",
        },
        "codex": {
            "-m": "model",
            "-a": "approval",
            "-s": "sandbox",
            "-c": "config",
            "--disable": "question_off",
        },
        "opencode": {"--model": "model", "--session": "resume"},
    }
    fixed = {"approval": "never", "sandbox": "workspace-write"}
    if kind in rules.QUESTION_SWITCH:
        # CL-782: the question switch the export writes on every lane, with its ONE value; read,
        # never stored (every lane has it)
        fixed["question_off"] = rules.QUESTION_SWITCH[kind][1]
    while index < len(tokens):
        token = tokens[index]
        if kind == "claude" and token in ALIASES:
            flag, value = ALIASES[token]
            put(flags[kind][flag], value)
            aliases.append((token, f"{flag} {value}"))
            index += 1
            continue
        name = flags[kind].get(token)
        if name is None:
            raise _RowError("args:unknown_flag", "args: a flag that is not on the list of its kind")
        value = _take(tokens, index, token)
        if name in fixed:
            if value != fixed[name]:
                raise _RowError("args:unknown_value", f"args: {token} takes '{fixed[name]}' only")
        elif name == "config":
            key, _, effort = value.partition("=")
            if key != "model_reasoning_effort":
                raise _RowError("args:unknown_flag", "args: -c takes model_reasoning_effort only")
            put("effort", effort)
        else:
            put(name, value)
        index += 2
    return found, aliases


def _env(
    text: str, name: str, kind: str
) -> tuple[dict[str, str], str | None, str | None, list[str]]:
    """The env column: what is stored, the directory of the account, the program's own folder
    (CL-744: a codex lane's CODEX_HOME, CL-770: an opencode lane's OPENCODE_CONFIG_DIR), and what
    was left out because it is derived."""
    pairs: dict[str, str] = {}
    for part in filter(None, (p.strip() for p in text.split(";"))):
        key, sep, value = part.partition("=")
        if not sep or _ENV_KEY_RE.fullmatch(key) is None:
            raise _RowError("env:format", "env: KEY=VALUE pairs, separated by ';'")
        if key in pairs:
            raise _RowError("env:duplicate", f"env: {key} is given twice")
        pairs[key] = value
    left_out: list[str] = []
    config_dir = pairs.pop("CLAUDE_CONFIG_DIR", None)
    if config_dir is not None:
        _checked(rules.validate_config_dir, config_dir)
    agent = pairs.pop("CREWHUB_AGENT", None)
    if agent is not None:
        if agent != name:
            raise _RowError("env:agent_mismatch", "env: CREWHUB_AGENT is not the name of the lane")
        left_out.append("CREWHUB_AGENT")
    program_dir = None
    for variable in sorted(set(rules.PROGRAM_DIR_ENV.values())):
        found = pairs.pop(variable, None)
        if found is not None:
            if rules.PROGRAM_DIR_ENV.get(kind) != variable:
                raise _RowError("env:program_dir", f"env: {variable} is not for a {kind} lane")
            program_dir = _checked(rules.validate_program_dir, kind, found)
    return _checked(rules.validate_env, pairs), config_dir, program_dir, left_out


def _lane(number: int, cols: list[str], closed: bool, notes: list[str]) -> tuple[Lane, list[Alias]]:
    if len(cols) < 7:
        raise _RowError("columns", "a lane has 7 or 8 tab-separated columns")
    cols = [c.strip() for c in cols] + [""] * (9 - len(cols))
    session, name, kind, pane, cwd, resume, args, env = cols[:8]
    lane = Lane(
        line=number,
        session=_checked(validate_session, session),
        name=_checked(rules.validate_lane_name, name),
        kind=_checked(rules.validate_kind, kind),
        closed=closed,
    )
    lane.pane = _checked(rules.validate_ident, pane, "pane")
    workspace, sep, _ = pane.partition(":")
    lane.workspace = workspace if sep else None  # herdr: a pane id is `<workspace>:<pane>`
    lane.cwd = _checked(rules.validate_cwd, cwd)
    found, mapped = parse_arguments(kind, args)
    if "model" in found:
        lane.model = _checked(rules.validate_model, found["model"])
    if "effort" in found:
        # CL-665: a lane holds what its column holds (a start took it from the model list)
        lane.effort = _checked(rules.validate_lane_effort, found["effort"])
    if "permission_mode" in found:
        lane.permission_mode = _checked(rules.validate_permission_mode, found["permission_mode"])
    ids = {i for i in (found.get("resume"), None if resume in ("", "-") else resume) if i}
    if len(ids) > 1:
        raise _RowError("resumeId:conflict", "resumeId: the column and the arguments differ")
    for value in ids:
        lane.resume_ids = {kind: _checked(rules.validate_ident, value, "resumeId")}
    lane.env, lane.config_dir, lane.program_dir, left_out = _env(env, name, kind)
    for key in left_out:
        notes.append(f"{TSV}:{number}: {key} is derived from the lane's agent, not stored")
    tail = "\t".join(c for c in cols[8:] if c).strip()
    if closed:
        note = tail.lstrip("#").strip()
        if note:
            lane.closed_note = _plain(note, "note", NOTE_MAX)
            day = _DATE_RE.search(note)
            if day:
                lane.closed_on = _day(day)
    elif tail:
        recover = _RECOVER_RE.fullmatch(tail)
        if recover is None:
            raise _RowError("recover:format", "recover: 'split <pane> <right|down>'")
        lane.anchor_pane = _checked(rules.validate_ident, recover[1], "anchorPane")
        lane.split_direction = _checked(rules.validate_split_direction, recover[2])
    return lane, [Alias(TSV, number, a, b) for a, b in mapped]


def _day(match: re.Match[str]) -> str | None:
    try:
        moment = datetime(int(match[1]), int(match[2]), int(match[3]), tzinfo=ZoneInfo(TIMEZONE))
    except ValueError:
        return None
    return to_iso(moment)


def parse_tsv(text: str) -> tuple[list[Lane], list[Problem], list[Alias], list[str]]:
    """A row is a live lane; a row behind `#` with a kind in its third column is a closed lane;
    every other `#` line is a comment."""
    lanes: list[Lane] = []
    problems: list[Problem] = []
    aliases: list[Alias] = []
    notes: list[str] = []
    seen: set[tuple[str, str]] = set()
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        closed = line.startswith("#")
        cols = line[1:].split("\t") if closed else line.split("\t")
        if closed and (len(cols) < 3 or cols[2].strip() not in rules.KINDS):
            continue  # a comment, or the header
        try:
            lane, mapped = _lane(number, cols, closed, notes)
            if (lane.session, lane.name) in seen:
                raise _RowError("duplicate", "this session has a lane of this name already")
        except _RowError as exc:
            problems.append(Problem(TSV, number, exc.code, str(exc)))
            continue
        seen.add((lane.session, lane.name))
        lanes.append(lane)
        aliases.extend(mapped)
    return lanes, problems, aliases, notes


# -- MODELS.md -------------------------------------------------------------------------------------


def _cells(line: str) -> list[str]:
    """The cells of a table row; a `|` inside backticks belongs to its cell."""
    cells: list[str] = []
    current: list[str] = []
    quoted = False
    for char in line.strip().strip("|"):
        if char == "`":
            quoted = not quoted
        if char == "|" and not quoted:
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    cells.append("".join(current).strip())
    return cells


def _slug(label: str) -> str:
    head = re.split(r"[(:]", label, maxsplit=1)[0]
    return "-".join(_WORD_RE.findall(head.lower().replace("-", " ")))[:40].strip("-")


def key_of_label(label: str) -> str:
    """The role key a profile label stands for: the export requires `slug(label) == key`."""
    return _slug(label)


def _command(text: str) -> tuple[str, dict[str, str]] | None:
    """The first backticked start command of a cell: its kind and what its flags say. A cell names
    the kind (`Codex`, `opencode`) or the flags do (`-m` is codex, `--model` is claude)."""
    for match in _BACKTICK_RE.finditer(text):
        tokens = match[1].split()
        while tokens and re.fullmatch(r"[A-Z][A-Z0-9_]*=\S*", tokens[0]):
            tokens.pop(0)  # an env assignment in front of the command
        named = tokens[0] if tokens and tokens[0] in rules.KINDS else None
        if named:
            tokens.pop(0)
        if not tokens or tokens[0] not in ("-m", "--model", "resume", "--session"):
            continue
        before = text[: match.start()].lower()
        if named is None:
            named = "codex" if tokens[0] in ("-m", "resume") else "claude"
            if "opencode" in before:
                named = "opencode"
        found, _ = parse_arguments(named, " ".join(tokens))
        return named, found
    return None


def _profiles(number: int, cells: list[str]) -> list[Profile]:
    if len(cells) < 5:
        raise _RowError("columns", "a role has 5 columns")
    label, members, models, efforts, flags = (c.strip() for c in cells[:5])
    key = _slug(label)
    if not key:
        raise _RowError("key:format", "key: the role has no name")
    names = [m.strip() for m in models.split(";") if m.strip()]
    effort_cells = [e.strip() for e in efforts.split(";")]
    flag_cells = flags.split(";")
    if not names:
        raise _RowError("model:format", "model: the role names no model")
    rows: list[Profile] = []
    for index, shown in enumerate(names):
        command = _command(flag_cells[index]) if index < len(flag_cells) else None
        listed = effort_cells[index] if index < len(effort_cells) else effort_cells[-1]
        effort = listed if listed in rules.EFFORTS else None
        if command is None:
            if len(names) > 1:
                raise _RowError("args:missing", "args: a variant without its start flags")
            kind, model = None, "-".join(_WORD_RE.findall(shown.lower().replace(".", "-")))
        else:
            kind, found = command
            if "model" not in found:
                raise _RowError("model:missing", "model: the start flags name no model")
            model = found["model"]
            if "effort" in found:
                if effort is not None and effort != found["effort"]:
                    raise _RowError("effort:mismatch", "effort: the column and the flags differ")
                effort = found["effort"]
        # CL-679: a flag's word takes the lanes' shape (the prose cell above keeps the closed list)
        if effort is not None:
            _checked(rules.validate_lane_effort, effort)
        rows.append(
            Profile(
                line=number,
                key=key,
                variant=(kind or "") if len(names) > 1 else "",
                label=_plain(label, "label", 200),
                kind=kind,
                model=_checked(rules.validate_model, model),
                effort=None if kind is None else effort,
                members_text=_plain(members.replace("`", ""), "members", 1000),
                model_from_name=command is None,
            )
        )
    if len({r.variant for r in rows}) != len(rows):
        raise _RowError("duplicate", "two variants of one kind")
    return rows


def _account(number: int, cells: list[str], home: str) -> Account:
    head = re.match(r"\s*([0-9]+)\b(.*)", cells[0])
    if head is None or len(cells) < 2:
        raise _RowError("id:format", "id: an account starts with its number")
    config = cells[1]
    config_dir: str | None = None
    if not re.search(r"\b(standaard|default)\b", config, re.I):
        path = _BACKTICK_RE.search(config)
        if path is None:
            raise _RowError("configDir:missing", "configDir: no directory in backticks")
        found = path[1]
        if found.startswith("~/"):
            found = f"{home}/{found[2:]}"
        config_dir = _checked(rules.validate_config_dir, found)
    if len(head[1]) > len(str(ACCOUNT_MAX)) or not 1 <= int(head[1]) <= ACCOUNT_MAX:
        raise _RowError("id:range", f"id: an account number is 1 to {ACCOUNT_MAX}")
    number_of = int(head[1])
    label = _plain(f"Account {head[1]}{head[2].rstrip()}", "label", 80)
    return Account(number, number_of, label, config_dir)


def _heading(text: str, tz: ZoneInfo) -> tuple[str | None, bool, list[str], list[str]]:
    """The heading against its allowlist: the title, `valid until <moment>`, `roles: <keys>`, in
    that order, separated by ` — `. Returns the moment, the quota flag, where the heading is more
    than that (`heading`, `end`) and the roles. Only the roles are needed to import anything:
    without them a rule has nowhere to go."""
    parts = [part.strip() for part in re.split(r"\s+—\s+", text)]
    ends = [i for i, part in enumerate(parts) if _END_RE.fullmatch(part)]
    named = [i for i, part in enumerate(parts) if _ROLES_RE.fullmatch(part)]
    if len(named) != 1:
        raise _RowError("rule:no_scope", "rule: the heading names no roles ('— rollen: a, b')")
    shape = len(parts) == 3 and _TITLE_RE.fullmatch(parts[0]) and ends == [1] and named == [2]
    more = [] if shape else ["heading"]
    moment: str | None = None
    quota = False
    if len(ends) == 1:
        found_end = _END_RE.fullmatch(parts[ends[0]])
        rest = (found_end[1] if found_end else "").strip().rstrip(".").strip()
        found = _MOMENT_RE.match(rest)
        if found is not None:
            try:
                stamp = datetime.fromisoformat(f"{found[2]}T{found[3]}").replace(tzinfo=tz)
            except ValueError:
                pass  # 30 February, 25 o'clock: no moment, so all of it is unread text
            else:
                moment = to_iso(stamp)
                day = (found[1] or "").lower()
                named_days = {names[stamp.weekday()] for names in WEEKDAYS}
                # a day that is not the day of the date: which of the two is meant?
                rest = rest[found.end() :].strip() if not day or day in named_days else rest
        clauses = [c.strip() for c in _OR_UNTIL_RE.split(rest) if c.strip()]
        quota = any(_QUOTA_RE.fullmatch(c) for c in clauses)
        if rest:
            more.append("end")
    found_roles = _ROLES_RE.fullmatch(parts[named[0]])
    listed = (found_roles[1] if found_roles else "").strip().rstrip(".")
    roles = [r.strip() for r in listed.split(",")]
    if not all(roles):
        raise _RowError("rule:no_scope", "rule: the heading names no roles ('— rollen: a, b')")
    if not all(_ROLE_KEY_RE.fullmatch(r) for r in roles) or len(set(roles)) != len(roles):
        raise _RowError("rule:roles", "rule: roles are the keys of the role table, each once")
    return moment, quota, more, roles


def _rule(number: int, block: list[str], tz: ZoneInfo) -> Rule:
    """A rule from its whole block: every line up to the next blank line, as Markdown counts them
    to the blockquote (a line without `>` continues it, and so does an indented one)."""
    text = " ".join(filter(None, (_QUOTE_MARKS_RE.sub("", line).strip() for line in block)))
    start = _RULE_RE.search(text)
    heading = re.match(r"\*\*(.+?)\*\*", text[start.start() :]) if start else None
    if start is None or heading is None:
        raise _RowError("rule:format", "rule: the heading is not closed")
    moment, quota, conditions, roles = _heading(heading[1].strip(), tz)
    before = text[: start.start()].strip()
    body = text[start.start() + heading.end() :].strip()
    command = _command(body)
    if command is None:
        raise _RowError("rule:no_command", "rule: no start command in backticks")
    _, found = command
    config_dir: str | None = None
    first = _BACKTICK_RE.search(body)
    assign = re.match(r"CLAUDE_CONFIG_DIR=(\S+)\s", first[1]) if first else None
    if assign:
        config_dir = _checked(rules.validate_config_dir, assign[1])
    model = found.get("model")
    effort = found.get("effort")
    quoted = all(_QUOTED_RE.match(line) for line in block)
    if before or not quoted or _COMMAND_ONLY_RE.fullmatch(body) is None:
        conditions.append("block")
    return Rule(
        line=number,
        reason=_plain(heading[1].strip(), "reason", 500),
        roles=roles,
        conditions=conditions,
        model=None if model is None else _checked(rules.validate_model, model),
        effort=None if effort is None else _checked(rules.validate_lane_effort, effort),
        config_dir=config_dir,
        until=moment,
        ends_on_quota=quota,
    )


def _clean_lines(lines: list[str]) -> list[bool]:
    """Per line: it starts outside an HTML comment and a code fence, holds no comment marker and
    is no fence line. The whole text is scanned in order, marker by marker, so several markers on
    one line (`<!-- a --> <!--`) are all seen. A fence is `` ``` `` or `~~~` at the start of a line
    (up to 3 spaces), closed by a fence of the same character that is as long, and inside it a
    comment marker is code; inside a comment a fence marker is comment text."""
    clean: list[bool] = []
    fence: str | None = None
    comment = False
    for line in lines:
        starts_outside = fence is None and not comment
        touched = "<!--" in line or "-->" in line
        opened = _FENCE_RE.match(line)
        if fence is not None:
            close = _FENCE_RE.match(line)
            if close and close[1][0] == fence[0] and len(close[1]) >= len(fence):
                if not line[close.end() :].strip(" \t"):
                    fence = None
            clean.append(False)
            continue
        if not comment and opened:
            fence = opened[1]
            clean.append(False)
            continue
        position = 0
        while True:  # markers in order, from where the last one left off
            marker = "-->" if comment else "<!--"
            found = line.find(marker, position)
            if found < 0:
                break
            comment = not comment
            position = found + len(marker)
        clean.append(starts_outside and not touched)
    return clean


def _exact_rules(text: str, tz: ZoneInfo, now: str) -> list[Rule]:
    """The rules whose RAW text is exactly the form that may be made active (CL-68), each one
    built here, from the raw lines and from nothing else: this is the only source of an active
    rule. The legacy parser (`splitlines`, Markdown blocks) has no say in it and is never joined
    to this by a line number.

    Nothing is normalised. The text is split on `\\n` only, and one trailing `\\r` of a line is
    dropped; no strip, no `splitlines`, no folding of Unicode spaces, no removal of `>` before the
    match. The lines are: an empty line (or the start of the file), the heading (fullmatch of an
    ASCII regex, but the em dash), the command (fullmatch), and an empty line (length 0) or the end
    of the file. A heading in a code fence or an HTML comment is an example, not a rule. The moment
    must exist on the pc's clock exactly once and be ahead of `now`; the command must name a model
    and carry no environment assignment."""
    try:
        clock = parse_iso(now)
    except ValueError:
        return []  # no clock, no future
    lines = [line[:-1] if line.endswith("\r") else line for line in text.split("\n")]
    found: list[Rule] = []
    clean = _clean_lines(lines)
    for index, line in enumerate(lines):
        matched = next((m for m in (h.fullmatch(line) for h in _EXACT_HEADINGS) if m), None)
        command = _EXACT_COMMAND_RE.fullmatch(lines[index + 1]) if index + 1 < len(lines) else None
        if (
            matched is not None
            and command is not None
            and (index == 0 or lines[index - 1] == "")
            and (index + 2 >= len(lines) or lines[index + 2] == "")
            # the heading, the command and the empty line are wholly outside a comment and a fence
            and all(clean[index : index + 3])
        ):
            rule = _exact_rule(index + 1, line, matched, command[1], tz, clock)
            if rule is not None:
                found.append(rule)
    return found


def _exact_rule(
    number: int, line: str, heading: re.Match[str], command: str, tz: ZoneInfo, clock: datetime
) -> Rule | None:
    """One rule from lines that fullmatched: its moment, roles and start command, or `None`."""
    if re.match(r"[A-Z][A-Z0-9_]*=", command):
        return None  # an environment (a config directory) is a decision for an admin
    try:
        naive = datetime.fromisoformat(heading[2].replace(" ", "T"))
    except ValueError:
        return None  # 30 February, 25 o'clock
    stamp = naive.replace(tzinfo=tz)
    # a moment the clock skips (spring) or has twice (autumn) is not one moment
    once = stamp.astimezone(UTC).astimezone(tz).replace(tzinfo=None) == naive
    if not once or stamp.replace(fold=1).utcoffset() != stamp.utcoffset() or stamp <= clock:
        return None
    try:
        started = _command(f"`{command}`")
        if started is None or "model" not in started[1]:
            return None
        _, found = started
        model = _checked(rules.validate_model, found["model"])
        effort = (
            None if "effort" not in found else _checked(rules.validate_lane_effort, found["effort"])
        )
        reason = _plain(line[len("> **") : -len("**")], "reason", 500)
    except _RowError:
        return None
    return Rule(
        line=number,
        reason=reason,
        roles=heading[3].split(", "),
        conditions=[],
        model=model,
        effort=effort,
        config_dir=None,
        until=to_iso(stamp),
        ends_on_quota=False,
        exact=True,
    )


def _rule_blocks(lines: list[str]) -> dict[int, list[str]]:
    """The blocks that hold a rule, by the index of their first line. A block is what stands
    between two blank lines: that is never less than what Markdown takes for one blockquote."""
    blocks: dict[int, list[str]] = {}
    start: int | None = None
    for index, line in enumerate([*lines, ""]):
        if line.strip():
            start = index if start is None else start
            continue
        if start is not None and any(_RULE_RE.search(row) for row in lines[start:index]):
            blocks[start] = lines[start:index]
        start = None
    return blocks


def parse_models_md(
    text: str, *, home: str | None = None, timezone: str = TIMEZONE
) -> tuple[list[Profile], list[Account], list[Rule], list[Problem]]:
    """The role table (a row with two models is two variants), the accounts table, and every
    block that holds the heading of a temporary rule. Prose stays prose.
    """
    home = rules.agent_home() if home is None else home  # CL-446: the home of THIS install
    profiles: list[Profile] = []
    accounts: list[Account] = []
    found_rules: list[Rule] = []
    problems: list[Problem] = []
    tz = ZoneInfo(timezone)
    lines = text.splitlines()
    blocks = _rule_blocks(lines)
    table: str | None = None
    keys: set[tuple[str, str]] = set()
    numbers: set[int] = set()
    index = 0
    while index < len(lines):
        number, line = index + 1, lines[index]
        index += 1
        if index - 1 in blocks:
            block = blocks[index - 1]
            index += len(block) - 1
            table = None
            number += next(i for i, row in enumerate(block) if _RULE_RE.search(row))
            try:
                found_rules.append(_rule(number, block, tz))
            except _RowError as exc:
                problems.append(Problem(MODELS_MD, number, exc.code, str(exc)))
            continue
        if not line.lstrip().startswith("|"):
            table = None
            continue
        cells = _cells(line)
        if all(re.fullmatch(r":?-+:?", c) for c in cells if c) and any(cells):
            continue  # the separator under a header
        if table is None:
            head = [c.lower() for c in cells]
            if head[0] in ("rol", "role") and "model" in head:
                table = "roles"
            elif head[0] == "account":
                table = "accounts"
            else:
                table = "other"
            continue
        try:
            if table == "roles":
                rows = _profiles(number, cells)
                if any((r.key, r.variant) in keys for r in rows):
                    raise _RowError("duplicate", "a role of this name exists already")
                keys.update((r.key, r.variant) for r in rows)
                profiles.extend(rows)
            elif table == "accounts":
                account = _account(number, cells, home)
                if account.id in numbers:
                    raise _RowError("duplicate", "this account is listed already")
                numbers.add(account.id)
                accounts.append(account)
        except _RowError as exc:
            problems.append(Problem(MODELS_MD, number, exc.code, str(exc)))
    resets = {int(m[1]): " ".join(m[2].split()) for m in _RESETS_RE.finditer(text)}
    for account in accounts:
        account.resets = resets.get(account.id)
    return profiles, accounts, found_rules, problems


# -- nameplates.toml -------------------------------------------------------------------------------


def _line_of(text: str, key: str) -> int:
    for number, line in enumerate(text.splitlines(), start=1):
        if line.strip() in (f"[agents.{key}]", f'[agents."{key}"]'):
            return number
    return 0


def _nameplate(number: int, key: str, entry: object) -> Nameplate:
    if not isinstance(entry, dict):
        raise _RowError("entry:format", "entry: a table")
    if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", key) is None:
        raise _RowError("key:format", "key: letters, digits, '.', '_' and '-'")
    unknown = set(entry) - {"name", "title", "color", "links"}
    if unknown:
        raise _RowError(
            "entry:unknown_field", "entry: a field that is not name, title, color, links"
        )
    texts: dict[str, str] = {}
    for name, limit in (("name", 80), ("title", 200), ("color", 32)):
        value = entry.get(name, key if name == "name" else "")
        if not isinstance(value, str):
            raise _RowError(f"{name}:format", f"{name}: text")
        texts[name] = _plain(value, name, limit)
    if not texts["name"]:
        raise _RowError("name:format", "name: not empty")
    links: list[dict[str, str]] = []
    raw = entry.get("links", [])
    if not isinstance(raw, list):
        raise _RowError("links:format", "links: a list")
    for link in raw:
        if not isinstance(link, dict) or set(link) != {"label", "url"}:
            raise _RowError("links:format", "links: a label and a url each")
        label, url = link["label"], link["url"]
        if not isinstance(label, str) or not isinstance(url, str):
            raise _RowError("links:format", "links: text")
        if not url.startswith(_LINK_SCHEMES) or BAD_CHARS.search(url) or " " in url:
            raise _RowError("links:url", "links: an https, http or file url")
        if len(url) > 500:
            raise _RowError("links:url", "links: a url of at most 500 characters")
        links.append({"label": _plain(label, "links", 80), "url": _plain(url, "links", 500)})
    return Nameplate(number, key, texts["name"], texts["title"], texts["color"] or None, links)


def parse_nameplates(text: str) -> tuple[list[Nameplate], list[Problem]]:
    """Every `[agents.<key>]` entry. A file that is no TOML is one problem: nothing of it is
    read."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        line = getattr(exc, "lineno", None) or 0
        return [], [Problem(NAMEPLATES, int(line), "toml", "the file is not valid TOML")]
    agents = data.get("agents", {})
    if not isinstance(agents, dict):
        return [], [Problem(NAMEPLATES, 0, "toml", "'agents' is not a table")]
    entries: list[Nameplate] = []
    problems: list[Problem] = []
    for key, entry in agents.items():
        number = _line_of(text, key)
        try:
            entries.append(_nameplate(number, key, entry))
        except _RowError as exc:
            problems.append(Problem(NAMEPLATES, number, exc.code, str(exc)))
    return entries, problems


# -- the database ----------------------------------------------------------------------------------


class _Undo(Exception):  # noqa: N818 - control flow of the dry run, never seen outside
    pass


@contextmanager
def _row(conn: sqlite3.Connection, report: Report, file: str, line: int) -> Iterator[None]:
    """One row, one savepoint: what the database refuses is that row's problem, not the run's."""
    conn.execute("SAVEPOINT inventory_row")
    try:
        yield
    except (sqlite3.IntegrityError, sqlite3.DataError, OverflowError):
        conn.execute("ROLLBACK TO inventory_row")
        report.problems.append(
            Problem(file, line, "refused_by_database", "the database refuses this row")
        )
    finally:
        conn.execute("RELEASE inventory_row")


def _write(
    conn: sqlite3.Connection,
    table: str,
    key: dict[str, object],
    values: dict[str, object],
    old: sqlite3.Row | None,
    counts: Counts,
    *,
    revision: bool = False,
) -> None:
    """Insert the row, or update what differs. Names come from this module, never from a file."""
    if old is None:
        row = {**key, **values}
        marks = ", ".join("?" for _ in row)
        conn.execute(
            f"INSERT INTO {table} ({', '.join(row)}) VALUES ({marks})",  # noqa: S608
            tuple(row.values()),
        )
        counts.added += 1
        return
    changed = {k: v for k, v in values.items() if old[k] != v}
    where = " AND ".join(f"{k} = ?" for k in key)
    if set(changed) <= {"sort"}:
        # The place in the file is kept, but a row that only moved is the same row: no revision.
        if changed:
            conn.execute(
                f"UPDATE {table} SET sort = ? WHERE {where}",  # noqa: S608
                (changed["sort"], *key.values()),
            )
        counts.unchanged += 1
        return
    sets = ", ".join(f"{k} = ?" for k in changed)
    if revision:
        sets += ", revision = revision + 1"
    conn.execute(
        f"UPDATE {table} SET {sets} WHERE {where}",  # noqa: S608
        (*changed.values(), *key.values()),
    )
    counts.changed += 1


def _members(text: str) -> set[str]:
    """The lane names a role lists: the items between commas, without what stands in brackets."""
    items = re.sub(r"\([^)]*\)", " ", text).replace(";", ",").split(",")
    return {i.strip() for i in items if rules.LANE_NAME_RE.fullmatch(i.strip())}


def _apply_accounts(conn: sqlite3.Connection, accounts: list[Account], report: Report) -> None:
    for account in accounts:
        old = conn.execute("SELECT * FROM claude_accounts WHERE id = ?", (account.id,)).fetchone()
        values: dict[str, object] = {
            "label": account.label,
            "config_dir": account.config_dir,
            "resets": account.resets,
        }
        with _row(conn, report, MODELS_MD, account.line):
            _write(conn, "claude_accounts", {"id": account.id}, values, old, report.accounts)


def _apply_profiles(conn: sqlite3.Connection, profiles: list[Profile], report: Report) -> list[str]:
    """Insert and update the roles of the file; return the ids of the roles that left it. Those go
    at the end of the run (`_remove_profiles`): no lane is touched here."""
    kept: set[str] = set()
    for order, profile in enumerate(profiles):
        old = conn.execute(
            "SELECT * FROM agent_profiles WHERE key = ? AND variant = ?",
            (profile.key, profile.variant),
        ).fetchone()
        values: dict[str, object] = {
            "label": profile.label,
            "kind": profile.kind,
            "model": profile.model,
            "effort": profile.effort,
            "members_text": profile.members_text,
            "sort": order,
        }
        key: dict[str, object] = {"key": profile.key, "variant": profile.variant}
        if old is None:
            key = {"id": new_id(PREFIXES["profile"]), **key}
        with _row(conn, report, MODELS_MD, profile.line):
            _write(conn, "agent_profiles", key, values, old, report.profiles, revision=True)
            kept.add(str(key["id"]) if old is None else str(old["id"]))
    rows = conn.execute("SELECT id FROM agent_profiles ORDER BY sort, id").fetchall()
    return [row["id"] for row in rows if row["id"] not in kept]


def _remove_profiles(conn: sqlite3.Connection, stale: list[str], report: Report) -> None:
    """The roles that left the file go, after the lanes: every lane that went in has its role of
    today. A role that a lane still points at belongs to a row the import left as it was (a
    session that differs, a row that was refused): the role stays, and so does the row."""
    for profile_id in stale:
        row = conn.execute(
            "SELECT p.key, count(l.id) AS lanes FROM agent_profiles p"
            " LEFT JOIN agent_lanes l ON l.profile_id = p.id WHERE p.id = ?",
            (profile_id,),
        ).fetchone()
        if row["lanes"]:
            report.notes.append(
                f"{MODELS_MD}: the role {row['key']} left the file and stays:"
                " a lane that was left as it was has it"
            )
            continue
        conn.execute("DELETE FROM agent_profiles WHERE id = ?", (profile_id,))
        report.profiles.removed += 1


def _account_of(conn: sqlite3.Connection, config_dir: str | None) -> int | None:
    row = conn.execute(
        "SELECT id FROM claude_accounts WHERE coalesce(config_dir, '') = ?", (config_dir or "",)
    ).fetchone()
    return None if row is None else int(row["id"])


def _audit_rule(
    conn: sqlite3.Connection, now: str, action: str, row: sqlite3.Row | tuple[Any, ...], **more: Any
) -> None:
    """One audit entry for a rule the import made active or ended; the importer is the actor."""
    evidence = {"overrideId": row[0], "role": row[1], "reason": row[2], **more}
    conn.execute(
        "INSERT INTO audit_entries (ts, actor_id, action, target_id, evidence, outcome)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (now, IMPORTER, action, row[0], json.dumps(evidence, sort_keys=True), action.split(".")[1]),
    )


def _end_rule(
    conn: sqlite3.Connection, report: Report, now: str, row: sqlite3.Row, why: str
) -> None:
    conn.execute(
        "UPDATE policy_overrides SET ended_at = ? WHERE id = ? AND ended_at IS NULL",
        (now, row["id"]),
    )
    _audit_rule(
        conn,
        now,
        "inventory.rule_deactivated",
        (row["id"], row["scope_ref"], row["reason"]),
        why=why,
    )
    report.overrides_deactivated.append(f"{row['scope_ref']} ({why})")
    report.overrides.removed += 1


def _activate(
    conn: sqlite3.Connection,
    report: Report,
    now: str,
    rule: Rule,
    key: str,
    values: tuple[Any, ...],
) -> str:
    """Make one exact rule active for one role: the only statement of this module that inserts an
    override without an end, and only `_apply_overrides` with the flag on reaches it. A live row of
    the same rule and the same values stays; one with other values is ended and replaced. Returns
    the id of the live row."""
    live = conn.execute(
        "SELECT * FROM policy_overrides WHERE scope = 'role' AND scope_ref = ? AND reason = ?"
        " AND set_by = ? AND ended_at IS NULL",
        (key, rule.reason, IMPORTER),
    ).fetchall()
    for row in live:
        if tuple(row[c] for c in _OVERRIDE_VALUES) == values:
            report.overrides.unchanged += 1
            return str(row["id"])
    for row in live:
        _end_rule(conn, report, now, row, "replaced by a changed rule")
    made = new_id(PREFIXES["policy_override"])
    conn.execute(
        "INSERT INTO policy_overrides (id, scope, scope_ref, reason, set_by,"
        " model, effort, account_id, until, ends_on_quota, created_at, ended_at)"
        " VALUES (?, 'role', ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
        (made, key, rule.reason, IMPORTER, *values, now),
    )
    _audit_rule(
        conn,
        now,
        "inventory.rule_activated",
        (made, key, rule.reason),
        model=values[0],
        effort=values[1],
        accountId=values[2],
        until=values[3],
        line=rule.line,
    )
    report.overrides.added += 1
    report.overrides_activated.append(f"{key} ({MODELS_MD}:{rule.line})")
    return made


def _same_rule(legacy: Rule, own: Rule) -> bool:
    fields = ("line", "reason", "roles", "until", "model", "effort", "config_dir")
    return not legacy.conditions and all(getattr(legacy, f) == getattr(own, f) for f in fields)


def _apply_overrides(
    conn: sqlite3.Connection,
    found: list[Rule],
    profiles: list[Profile],
    report: Report,
    now: str,
    *,
    auto: bool = False,
    exact: list[Rule] | None = None,
) -> set[str]:
    """One override per role that the heading names, and every one of them inactive: ended at its
    birth, in the statement that inserts it. Nothing in here can write a live row: the insert
    names the end, the update leaves it alone and only reaches rows that have one.

    With `auto` (the owner's flag is on) the rules of `exact`, which the exact reader
    (`_exact_rules`) made from the raw text, are made active by `_activate`, and every other rule
    says `rule:manual_condition`. Returns the ids of the live
    rows that were made or kept; every other live row of the importer is ended."""
    exact = exact or []
    activated: set[str] = set()
    known = {profile.key for profile in profiles}
    for rule in found:
        if auto and any(_same_rule(rule, own) for own in exact):
            continue  # the exact reader has it, and reports it; nothing is joined by a line number
        account = None if rule.config_dir is None else _account_of(conn, rule.config_dir)
        code = None
        if any(role not in known for role in rule.roles):
            code = ("rule:unknown_role", "rule: a role that is no key of the role table")
        elif rule.config_dir is not None and account is None:
            code = ("rule:account", "rule: the directory belongs to no account")
        if code:
            report.problems.append(Problem(MODELS_MD, rule.line, *code))
            continue
        read = f"until {rule.until or 'no moment'}, roles {', '.join(rule.roles)}"
        if rule.conditions:
            read += f"; more than the plain form in its {', '.join(rule.conditions)}"
        if auto:
            note_code, message = (
                "rule:manual_condition",
                "rule: imported as inactive: it is not exactly the plain form with an end ahead,"
                f" so an admin decides (read: {read})",
            )
        else:
            note_code, message = (
                "rule:imported_inactive",
                "rule: imported as inactive, as every temporary rule is:"
                f" an admin makes a rule active, the import never does (read: {read})",
            )
        report.problems.append(Problem(MODELS_MD, rule.line, note_code, message))
        for key in rule.roles:
            old = conn.execute(
                "SELECT * FROM policy_overrides WHERE scope = 'role' AND scope_ref = ?"
                " AND reason = ? AND set_by = ? AND ended_at = created_at",
                (key, rule.reason, IMPORTER),
            ).fetchone()
            until = rule.until
            if until is None and not rule.ends_on_quota:
                # An end that is no moment and no quota of an account: the row needs one of the
                # two, and it was never live, so it is valid until its birth. The heading is
                # kept, word for word, in `reason`.
                until = now if old is None else old["until"]
            values = (rule.model, rule.effort, account, until, int(rule.ends_on_quota))
            refused = len(report.problems)
            with _row(conn, report, MODELS_MD, rule.line):
                if old is None:
                    conn.execute(
                        "INSERT INTO policy_overrides (id, scope, scope_ref, reason, set_by,"
                        " model, effort, account_id, until, ends_on_quota, created_at, ended_at)"
                        " VALUES (?, 'role', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (new_id(PREFIXES["policy_override"]), key, rule.reason, IMPORTER)
                        + values
                        + (now, now),  # born and ended in the same moment: never live
                    )
                    report.overrides.added += 1
                elif tuple(old[c] for c in _OVERRIDE_VALUES) == values:
                    report.overrides.unchanged += 1
                else:
                    conn.execute(
                        "UPDATE policy_overrides SET model = ?, effort = ?, account_id = ?,"
                        " until = ?, ends_on_quota = ? WHERE id = ? AND ended_at IS NOT NULL",
                        (*values, old["id"]),
                    )
                    report.overrides.changed += 1
            if len(report.problems) == refused:
                report.overrides_inactive.append(f"{key} ({MODELS_MD}:{rule.line})")
    for rule in exact if auto else []:
        if any(role not in known for role in rule.roles):
            code = ("rule:unknown_role", "rule: a role that is no key of the role table")
            report.problems.append(Problem(MODELS_MD, rule.line, *code))
            continue
        read = f"until {rule.until}, roles {', '.join(rule.roles)}"
        made: set[str] = set()
        refused = len(report.problems)
        before = (len(report.overrides_activated), len(report.overrides_deactivated))
        counts = dataclasses.replace(report.overrides)
        with _row(conn, report, MODELS_MD, rule.line):
            for key in rule.roles:
                values = (rule.model, rule.effort, None, rule.until, 0)
                made.add(_activate(conn, report, now, rule, key, values))
        if len(report.problems) == refused:
            activated |= made
            message = f"rule: active, as it is exactly the plain form (read: {read})"
            report.problems.append(Problem(MODELS_MD, rule.line, "rule:activated", message))
        else:  # the database refused it: the savepoint took every row of it back
            del report.overrides_activated[before[0] :]
            del report.overrides_deactivated[before[1] :]
            report.overrides = counts
    # A live override of the import that this run did not make or keep ends here: with the flag
    # off that is every one there is (none was ever made), with it on a rule that changed, went
    # out of the file or is no longer exact.
    stale = conn.execute(
        "SELECT * FROM policy_overrides WHERE set_by = ? AND ended_at IS NULL", (IMPORTER,)
    ).fetchall()
    for row in stale:
        if row["id"] not in activated:
            _end_rule(
                conn,
                report,
                now,
                row,
                "no longer an exact rule of the file" if auto else "the import never activates",
            )
    return activated


_OVERRIDE_VALUES = ("model", "effort", "account_id", "until", "ends_on_quota")


class _Rows:
    """The two reads of `Reader`, on the connection of the import's transaction."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def query(self, sql: str, params: Any = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: Any = ()) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self.conn.execute(sql, params).fetchone()
        return row


def _auto_activation(conn: sqlite3.Connection, owner_user_id: str) -> bool:
    """An exact rule may be made active while the owner is an enabled admin (read here)."""
    from crewhub_loops.domain.features import owner_ready

    return owner_ready(_Rows(conn), owner_user_id)


def _live_overrides(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT id FROM policy_overrides WHERE ended_at IS NULL")
    return {row[0] for row in rows}


def _match_lanes(
    conn: sqlite3.Connection, lanes: list[Lane]
) -> tuple[dict[int, sqlite3.Row], list[sqlite3.Row]]:
    """Which row of the database a lane of the file is: the same session and name, else the one
    lane of that name when the file and the database both hold one (the lane moved session)."""
    # a planned lane (CL-79b) is not in the file and is not "gone" from it: the import leaves it be
    rows = [r for r in conn.execute("SELECT * FROM agent_lanes").fetchall() if not is_planned(r)]
    by_key = {(r["session"], r["name"]): r for r in rows}
    matched: dict[int, sqlite3.Row] = {}
    used: set[str] = set()
    for index, lane in enumerate(lanes):
        row = by_key.get((lane.session, lane.name))
        if row is not None:
            matched[index] = row
            used.add(row["id"])
    for index, lane in enumerate(lanes):
        if index in matched:
            continue
        same_file = [i for i, o in enumerate(lanes) if o.name == lane.name and i not in matched]
        same_db = [r for r in rows if r["name"] == lane.name and r["id"] not in used]
        if len(same_file) == 1 and len(same_db) == 1:
            matched[index] = same_db[0]
            used.add(same_db[0]["id"])
    return matched, [r for r in rows if r["id"] not in used]


def _apply_lanes(
    conn: sqlite3.Connection,
    lanes: list[Lane],
    profiles: list[Profile],
    report: Report,
    now: str,
) -> None:
    agents = {r[0]: r[1] for r in conn.execute("SELECT principal_id, herdr_session FROM agents")}
    external = {r[0] for r in conn.execute("SELECT principal_id FROM agents WHERE external = 1")}
    live_names = [lane.name for lane in lanes if not lane.closed]
    matched, gone = _match_lanes(conn, lanes)
    # The session of an agent is routing: the import never writes it. A lane that would be its
    # agent's lane in another session is reported, and its row stays as it was.
    links: dict[int, str | None] = {}
    skipped: set[int] = set()
    for index, lane in enumerate(lanes):
        if (
            lane.name in external
        ):  # CL-314: an external bot has no lane, so no lane may carry its name
            skipped.add(index)
            report.problems.append(
                Problem(TSV, lane.line, "name:external", "name: an external bot has no lane")
            )
            continue
        linked = lane.name in agents and not lane.closed and live_names.count(lane.name) == 1
        links[index] = lane.name if linked else None
        if linked and agents[lane.name] != lane.session:
            skipped.add(index)
            message = "session: the file and the agent differ; the import changes no session"
            report.problems.append(Problem(TSV, lane.line, "session:mismatch", message))
    for row in gone:
        used = conn.execute(
            "SELECT 1 FROM agent_actions WHERE lane_id = ? LIMIT 1", (row["id"],)
        ).fetchone()
        if used is None:
            conn.execute("DELETE FROM agent_lanes WHERE id = ?", (row["id"],))
        else:  # its actions and their audit stay: the lane is closed instead
            conn.execute(
                "UPDATE agent_lanes SET agent_id = NULL, lifecycle = 'closed',"
                " closed_at = coalesce(closed_at, ?), closed_note = ?, revision = revision + 1"
                " WHERE id = ?",
                (now, f"no longer in {TSV}", row["id"]),
            )
        report.lanes.removed += 1
    # A link moves in two steps: every link that ends goes first (an agent has one lane).
    for index in links:
        if index in skipped:
            continue
        old = matched.get(index)
        if old is not None and old["agent_id"] is not None and old["agent_id"] != links[index]:
            conn.execute("UPDATE agent_lanes SET agent_id = NULL WHERE id = ?", (old["id"],))
    keep = {r["id"] for r in matched.values()}
    for row in conn.execute("SELECT * FROM agent_lanes WHERE agent_id IS NOT NULL").fetchall():
        if row["id"] not in keep and not is_planned(row):  # a planned lane keeps its agent
            conn.execute("UPDATE agent_lanes SET agent_id = NULL WHERE id = ?", (row["id"],))
    by_member: dict[str, list[Profile]] = {}
    for profile in profiles:
        for name in _members(profile.members_text):
            by_member.setdefault(name, []).append(profile)
    for index, lane in enumerate(lanes):
        if index in skipped:
            continue
        where = f"{lane.session}/{lane.name}"
        old = conn.execute(
            "SELECT * FROM agent_lanes WHERE id = ?", (matched[index]["id"],)
        ).fetchone() if index in matched else None  # fmt: skip
        roles = {p.key for p in by_member.get(lane.name, [])}
        fits = [p for p in by_member.get(lane.name, []) if p.kind in (None, lane.kind)]
        profile_id = None
        if len(roles) == 1 and len(fits) == 1:
            found = conn.execute(
                "SELECT id FROM agent_profiles WHERE key = ? AND variant = ?",
                (fits[0].key, fits[0].variant),
            ).fetchone()
            profile_id = None if found is None else found["id"]
        account: int | None = None
        if lane.kind == "claude":
            account = _account_of(conn, lane.config_dir)
            if account is None:
                report.problems.append(
                    Problem(TSV, lane.line, "account", "env: the directory belongs to no account")
                )
                continue
        elif lane.config_dir is not None:
            report.problems.append(
                Problem(TSV, lane.line, "account", "env: only a claude lane has an account")
            )
            continue
        closed_at = None
        if lane.closed:
            closed_at = (old["closed_at"] if old is not None else None) or lane.closed_on or now
        values: dict[str, object] = {
            "agent_id": links[index],
            "session": lane.session,
            "name": lane.name,
            "kind": lane.kind,
            "pane": lane.pane,
            "workspace": lane.workspace,
            "anchor_pane": lane.anchor_pane,
            "split_direction": lane.split_direction,
            "cwd": lane.cwd,
            "resume_ids": json.dumps(lane.resume_ids, sort_keys=True),
            "profile_id": profile_id,
            "desired_model": lane.model,
            "desired_effort": lane.effort,
            "desired_account": account,
            "desired_program_dir": lane.program_dir,
            "permission_mode": lane.permission_mode,
            "env": json.dumps(lane.env, sort_keys=True),
            "lifecycle": "closed" if lane.closed else "fixed",
            "closed_at": closed_at,
            "closed_note": lane.closed_note if lane.closed else None,
            "sort": index,
        }
        if old is not None and (old["session"] != lane.session or old["pane"] != lane.pane):
            values["host_id"] = None  # CL-532: only the host's own key binds a lane to a host
        key: dict[str, object] = {
            "id": new_id(PREFIXES["lane"]) if old is None else old["id"],
        }
        refused = len(report.problems)
        with _row(conn, report, TSV, lane.line):
            _write(conn, "agent_lanes", key, values, old, report.lanes, revision=True)
        if lane.closed or len(report.problems) > refused:
            continue
        if links[index] is None:
            report.lanes_without_agent.append(where)
        if profile_id is None:
            report.lanes_without_profile.append(where)


def _apply_nameplates(conn: sqlite3.Connection, entries: list[Nameplate], report: Report) -> None:
    before = {r["key"]: r for r in conn.execute("SELECT * FROM nameplate_entries")}
    for entry in entries:
        lanes = conn.execute(
            "SELECT id, lifecycle FROM agent_lanes WHERE name = ? ORDER BY lifecycle = 'closed'",
            (entry.key,),
        ).fetchall()
        fixed = [r for r in lanes if r["lifecycle"] == "fixed"]
        pick = fixed if fixed else lanes
        lane_id = pick[0]["id"] if len(pick) == 1 else None
        if lane_id is None:
            report.nameplates_without_lane.append(entry.key)
        values: dict[str, object] = {
            "name": entry.name,
            "title": entry.title,
            "color": entry.color,
            "links": json.dumps(entry.links, sort_keys=True),
            "lane_id": lane_id,
        }
        with _row(conn, report, NAMEPLATES, entry.line):
            old = before.pop(entry.key, None)
            _write(conn, "nameplate_entries", {"key": entry.key}, values, old, report.nameplates)
    for key in before:
        conn.execute("DELETE FROM nameplate_entries WHERE key = ?", (key,))
        report.nameplates.removed += 1


def _sessions(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    rows = conn.execute("SELECT principal_id, herdr_session FROM agents ORDER BY principal_id")
    return [(r[0], r[1]) for r in rows]


def _check_texts(texts: dict[str, str]) -> None:
    if set(texts) != set(FILES):
        raise ImportRefused("files", f"the import takes {', '.join(FILES)}")
    for name, text in texts.items():
        if len(text.encode()) > MAX_BYTES:
            raise ImportRefused("too_large", f"{name} is larger than {MAX_BYTES} bytes")


def import_inventory(
    db: Database,
    texts: dict[str, str],
    *,
    dry_run: bool = False,
    home: str | None = None,
    timezone: str = TIMEZONE,
    now: str | None = None,
    owner_user_id: str | None = None,
) -> Report:
    """Replace the inventory by what the three texts hold (`FILES` are the keys). One transaction;
    a dry run rolls it back. Refused as a whole after the cutover (`authority_db`).

    `owner_user_id` is the owner of the installation. Only with it, and only while that owner is an
    enabled admin (read inside the transaction), may an exact rule be made active. Without it the
    import never activates anything."""
    home = rules.agent_home() if home is None else home  # CL-446: the home of THIS install
    _check_texts(texts)
    now = now or now_iso()
    report = Report(dry_run=dry_run)
    report.checksums = {n: hashlib.sha256(texts[n].encode()).hexdigest() for n in FILES}
    lanes, problems, report.aliases, report.notes = parse_tsv(texts[TSV])
    report.problems.extend(problems)
    nameplates, nameplate_problems = parse_nameplates(texts[NAMEPLATES])
    no_toml = any(p.code == "toml" for p in nameplate_problems)
    try:
        with db.write() as conn:
            auto = owner_user_id is not None and _auto_activation(conn, owner_user_id)
            profiles, accounts, found_rules, problems = parse_models_md(
                texts[MODELS_MD], home=home, timezone=timezone
            )
            exact = _exact_rules(texts[MODELS_MD], ZoneInfo(timezone), now) if auto else []
            report.problems.extend(problems)
            for profile in profiles:
                if profile.model_from_name:
                    report.notes.append(
                        f"{MODELS_MD}:{profile.line}: no start flags,"
                        " the model is the name of the table"
                    )
            if conn.execute("SELECT 1 FROM meta WHERE key = ?", (FREEZE_KEY,)).fetchone():
                # CL-81: an import links lanes by name and would clear the links and the revision
                # the migration's rollback compares against; nothing is imported while an identity
                # migration holds the freeze (the next `complete` or `rollback` lifts it).
                raise ImportRefused(
                    "identity_frozen",
                    "an identity migration holds the freeze: import after it ends",
                )
            authority = conn.execute(
                "SELECT value FROM meta WHERE key = ?", (AUTHORITY_KEY,)
            ).fetchone()
            if authority is not None and authority["value"] != "files":
                raise ImportRefused(
                    "authority_db",
                    "crewhub-loops is the source of the inventory: nothing to import",
                )
            sessions = _sessions(conn)
            live = _live_overrides(conn)
            _apply_accounts(conn, accounts, report)
            stale = _apply_profiles(conn, profiles, report)
            activated = _apply_overrides(
                conn, found_rules, profiles, report, now, auto=auto, exact=exact
            )
            _apply_lanes(conn, lanes, profiles, report, now)
            _remove_profiles(conn, stale, report)
            report.problems.extend(nameplate_problems)
            if not no_toml:  # a file that could not be read replaces nothing
                _apply_nameplates(conn, nameplates, report)
            # by design a live override is one that an exact rule made, and only with the flag on
            if not _live_overrides(conn) <= live | activated:
                raise ImportRefused("override_active", "the import would make an override active")
            if _sessions(conn) != sessions:  # not reached by design: the last line of defence
                raise ImportRefused(
                    "session_changed", "the import would change the session of an agent"
                )
            for name in FILES:
                if name == NAMEPLATES and no_toml:
                    continue
                conn.execute(
                    "INSERT INTO inventory_files (name, sha256, imported_at, imported_by)"
                    " VALUES (?, ?, ?, ?) ON CONFLICT (name) DO UPDATE"
                    " SET sha256 = excluded.sha256, imported_at = excluded.imported_at,"
                    " imported_by = excluded.imported_by",
                    (name, report.checksums[name], now, IMPORTER),
                )
            conn.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES (?, 'files', ?)"
                " ON CONFLICT (key) DO NOTHING",
                (AUTHORITY_KEY, now),
            )
            conn.execute(
                "INSERT INTO audit_entries (ts, actor_id, action, evidence, outcome)"
                " VALUES (?, ?, 'inventory.import', ?, ?)",
                (now, IMPORTER, json.dumps(_evidence(report), sort_keys=True), "imported"),
            )
            if dry_run:
                raise _Undo
    except _Undo:
        pass
    report.problems.sort(key=lambda p: (FILES.index(p.file), p.line, p.code))
    return report


def _evidence(report: Report) -> dict[str, object]:
    evidence: dict[str, object] = {
        "checksums": report.checksums,
        "lanes": report.lanes.line(),
        "profiles": report.profiles.line(),
        "overrides": report.overrides.line(),
        "nameplates": report.nameplates.line(),
        "overridesInactive": report.overrides_inactive,
        "problems": len(report.problems),
    }
    # only when the import made or ended a live rule: with the flag off the entry is what it was
    for key, names in (
        ("overridesActivated", report.overrides_activated),
        ("overridesDeactivated", report.overrides_deactivated),
    ):
        if names:
            evidence[key] = names
    return evidence


def render(report: Report) -> str:
    """The report as the command line prints it. It holds names, lines and rules: no value of a
    refused row."""
    out = ["DRY RUN: nothing was written" if report.dry_run else "imported"]
    for title, counts in (
        ("lanes", report.lanes),
        ("profiles", report.profiles),
        ("accounts", report.accounts),
        ("overrides", report.overrides),
        ("nameplates", report.nameplates),
    ):
        out.append(f"  {title:<11}{counts.line()}")
    for alias in report.aliases:
        out.append(f"alias: {alias.file}:{alias.line}: {alias.found} read as {alias.mapped}")
    out.extend(f"note: {note}" for note in report.notes)
    for title, names in (
        ("lanes without an agent", report.lanes_without_agent),
        ("lanes without a profile", report.lanes_without_profile),
        ("nameplates without a lane", report.nameplates_without_lane),
        ("overrides imported as inactive", report.overrides_inactive),
        ("overrides made active", report.overrides_activated),
        ("overrides ended", report.overrides_deactivated),
    ):
        if names:
            out.append(f"{title} ({len(names)}): {', '.join(names)}")
    out.append(f"{len(report.problems)} row(s) reported")
    for problem in report.problems:
        where = f"{problem.file}:{problem.line}" if problem.line else problem.file
        out.append(f"  {where}: {problem.message} [{problem.code}]")
    return "\n".join(out)
