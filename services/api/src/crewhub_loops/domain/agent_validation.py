"""The rules for lanes, models, environments and start arguments (CL-41 AG1a).

PLAN-crewhub-loops-agents §2.2. One module for every writer of the agents inventory: the import
(AG1b), the API (AG2, AG6), the export (AG4a) and the controller's plan (AG7a). The validators touch
no database: callers hand in what they know (the names that exist, the models that are allowed), so
the same function serves a request, a file row and a test. The two readers at the end
(`allowed_models`, `owner_problem`) fetch that knowledge.

These values end up in `agents.tsv`, in a pane and in an argv list, where a restore script expands
them. So every rule is an allowlist, a value never starts with `-`, and nothing here accepts free
text. The migration repeats the shapes as CHECKs; the closed sets that may grow (effort, permission
mode, env keys) live only here.
"""

import bisect
import ntpath
import os
import posixpath
import re
import sys
from collections.abc import Collection, Mapping
from typing import get_args

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.vocab import LanePlacement
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.team import IDENT_RE
from crewhub_loops.ids import NOT_OWNERS, PRINCIPAL_ID_RE
from crewhub_loops.textsafe import BAD_CHARS, has_key
from crewhub_loops.textsafe import KEY_LIKE as _OWN_KEY
from crewhub_loops.timeutil import now_iso

KINDS = ("claude", "codex", "opencode")
EFFORTS = ("low", "medium", "high")
PERMISSION_MODES = ("default", "bypassPermissions")
SPLIT_DIRECTIONS = ("right", "down")
LANE_PLACEMENTS = get_args(LanePlacement)  # contracts/vocab.py owns the words (CL-592.8 C1)

LANE_NAME_RE = PRINCIPAL_ID_RE  # a lane name is a principal id when the lane has an agent
# The plan's character set; the first character is a letter or a digit, so that a model is never
# read as a flag.
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:\[\]-]{0,79}$")
_IDENT_RE = re.compile(IDENT_RE)
# System principals, and the literal paths under /api/agents/ that a name would shadow (§5.2).
RESERVED_NAMES = frozenset({"system", "legacy-import", "export", "cutover"})

PATH_MAX = 255
_PATH_RE = re.compile(r"^/[A-Za-z0-9._/@+-]*$")

# The env a lane may carry. `CLAUDE_CONFIG_DIR` comes from the account, `CREWHUB_AGENT` from the
# linked agent (R20), and `CODEX_HOME` (CL-744) or `OPENCODE_CONFIG_DIR` (CL-770) from the lane's
# program folder: they are derived at export and at start, never stored.
ENV_KEYS = ("INBOX_TARGET", "CONTROL_CENTER_DIR", "CREWHUB_SOCKET")
DERIVED_ENV_KEYS = ("CLAUDE_CONFIG_DIR", "CREWHUB_AGENT", "CODEX_HOME", "OPENCODE_CONFIG_DIR")
# CL-744: the kinds whose lane may hold its program's own folder (`desired_program_dir`), with the
# variable its pane is told: codex its home (CL-744), opencode its settings folder (CL-770; not
# a login of its own: the lane keeps the person's opencode login); claude never (its account).
PROGRAM_DIR_ENV = {"codex": "CODEX_HOME", "opencode": "OPENCODE_CONFIG_DIR"}
# The shape of the column's CHECK (migration 111), the same as a claude account's folder
_PROGRAM_DIR_RE = re.compile(r"^/[A-Za-z0-9._/-]{1,254}$")
ENV_VALUE_RE = re.compile(r"^[A-Za-z0-9_./:@-]{1,200}$")
# Key-shaped values: our own keys (`textsafe`), the usual vendor prefixes, and a long unbroken run
# of letters and digits (a token, a digest). The prefixes are spelled with classes so that this
# file holds no key-shaped text.
_VENDOR_KEY_BODY = (
    r"(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr][_][A-Za-z0-9]+|github[_]pat[_]"
    r"|lin[_]api[_]|xox[abprs]-|AKIA[0-9A-Z]{12,})"
)
_VENDOR_KEY_RE = re.compile(r"(?:^|[^A-Za-z0-9])" + _VENDOR_KEY_BODY)
# the same shape as a span to replace: where it starts (not inside a word) and the rest of its run
_VENDOR_KEY_SPAN = re.compile(r"(?<![A-Za-z0-9])" + _VENDOR_KEY_BODY + r"[A-Za-z0-9_-]*")
REDACTED = "[redacted]"
_TOKEN_RUN_RE = re.compile(r"[A-Za-z0-9_-]{32,}")


def _invalid(field: str, message: str, reason: str) -> ApiError:
    return ApiError("validation_error", message, {"field": field, "reason": reason})


def key_like(value: str) -> bool:
    """True for a value that looks like a credential. A pattern match: it refuses, it proves
    nothing."""
    if has_key(value) or _VENDOR_KEY_RE.search(value) is not None:
        return True
    return any(
        re.search(r"[0-9]", run) and re.search(r"[A-Za-z]", run)
        for run in _TOKEN_RUN_RE.findall(value)
    )


def _opaque_run(match: re.Match[str]) -> str:
    run = match.group(0)
    mixed = re.search(r"[0-9]", run) and re.search(r"[A-Za-z]", run)
    return REDACTED if mixed else run


def redact_key_like(value: str) -> str:
    """`value` with every part that `key_like` refuses replaced by `[redacted]`: our own keys, a
    vendor key (to the end of its run) and a long mixed run. For an automatic writer that copies
    text it did not write into something `key_like` checks. It is defined here, from the same
    three patterns, so what it leaves can never be refused; if it ever did, the whole value goes."""
    out = _OWN_KEY.sub(REDACTED, value)
    out = _VENDOR_KEY_SPAN.sub(REDACTED, out)
    out = _TOKEN_RUN_RE.sub(_opaque_run, out)
    return REDACTED if key_like(out) else out


# CL-624 (the coordinator, 12/11; changed 12/11 before step 3): THE rule for the text of a ticket
# comment, a ticket body and a ticket title. Reports and DMs keep `key_like`.
#
# FIXED patterns, judged EVERYWHERE (also inside a URL, also in a URL's path): our own token
# prefixes (`has_key`), the six vendor families with this rule's OWN `sk-` pattern (20 or more
# after `sk-`, `_TEXT_VENDOR_SPAN`; `key_like` keeps 8), and a JWT (three base64url parts joined
# by dots, the first starting `eyJ`).
#
# ONE generic part, judged by PIECES (a piece is a whole run of letters and digits): a piece of 32
# or more that mixes letters and digits and is not hexadecimal. So a git sha, a sha256 (also
# `sha256-<hex>`, `commit_<hex>`), a UUID, a dated name or a path piece passes. The generic part
# does NOT apply inside an exempt span (`_exempt_spans`):
# - the host (with its port) and the PATH of an http(s) URL. A URL starts at `http://` or
#   `https://` (any case) that does not follow a letter, a digit, `_` or `-`; it ends at whitespace
#   or one of < > " ' ` ) } | and a backslash (NOT at [ or ]: those are marker characters; so a
#   link with ) in its path is cut there and the rest is judged as plain text: stricter). Its
#   authority runs to the first / ? or #; the USERINFO is what stands before the authority's last
#   @; the path runs to the first ? or #. The userinfo, the QUERY and the FRAGMENT are judged.
# - the base64 of an integrity line: `sha256-`, `sha384-` or `sha512-` (not after a letter or a
#   digit) followed by exactly that digest's standard base64 (43 + `=`, 64, 86 + `==`) and then
#   no base64 character. Another length after the prefix is judged as any text.
# What this gives up: a token of an unknown vendor made only of pieces shorter than 32; and a
# secret in the HOST or the PATH of a URL (for example a webhook address without a vendor pattern
# of its own) is not seen.
#
# ONE judge: `_text_hits` returns the spans the rule refuses. The detector (`text_key_like`) asks
# whether there is one; the redactor (`redact_text_key_like`) replaces them. They cannot drift.
_TEXT_VENDOR_BODY = _VENDOR_KEY_BODY.replace("sk-[A-Za-z0-9_-]{8,}", "sk-[A-Za-z0-9_-]{20,}")
if _TEXT_VENDOR_BODY.count("{20,}") != 1:  # the shared body was changed: this rule must follow
    raise RuntimeError("agent_validation: the sk- pattern of the text rule could not be derived")
_TEXT_VENDOR_SPAN = re.compile(r"(?<![A-Za-z0-9])" + _TEXT_VENDOR_BODY + r"[A-Za-z0-9_-]*")
_JWT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}"
)
_PIECE_RE = re.compile(r"[A-Za-z0-9]{32,}")  # a whole piece: the run cannot grow on either side
_HEX_RE = re.compile(r"[0-9A-Fa-f]{7,64}")
_URL_END = r"\s<>\"'`)}|\\"  # what ends a URL in running text (never [ or ]: marker characters)
_URL_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?i:https?)://"
    rf"(?P<authority>[^/?#{_URL_END}]*)(?P<path>/[^?#{_URL_END}]*)?"
    rf"(?:\?[^#{_URL_END}]*)?(?:#[^{_URL_END}]*)?"
)
_INTEGRITY_RE = re.compile(
    r"(?<![A-Za-z0-9])sha(?:256-(?P<b256>[A-Za-z0-9+/]{43}=)|384-(?P<b384>[A-Za-z0-9+/]{64})"
    r"|512-(?P<b512>[A-Za-z0-9+/]{86}==))(?![A-Za-z0-9+/=])"
)


def _secret_piece(piece: str) -> bool:
    """A piece (32+ letters and digits) the rule refuses: letters AND digits, not hexadecimal."""
    mixed = re.search(r"[0-9]", piece) and re.search(r"[A-Za-z]", piece)
    return bool(mixed) and _HEX_RE.fullmatch(piece) is None


def _exempt_spans(value: str) -> list[tuple[int, int]]:
    """Where the GENERIC part does not apply: a URL's host (and port) and path; an integrity
    line's base64. Sorted, and spans that overlap merged (an integrity line can stand inside a
    URL's path), so `_text_hits` finds the one span that could hold a piece by bisection."""
    spans: list[tuple[int, int]] = []
    for m in _URL_RE.finditer(value):
        start, end = m.span("authority")
        spans.append((start + m.group("authority").rfind("@") + 1, end))  # after the userinfo
        if m.group("path") is not None:
            spans.append(m.span("path"))
    for m in _INTEGRITY_RE.finditer(value):
        name = next(g for g in ("b256", "b384", "b512") if m.group(g) is not None)
        spans.append(m.span(name))
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:  # overlaps the one before: one span
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


# CL-624 step 3: the KIND of what the rule refuses, named in a refusal (never the matched text). The
# order is FIXED: when several kinds hit one text, the first of this tuple is named, never the one
# that stands first in the text.
TEXT_KEY_KINDS: tuple[str, ...] = ("own_key", "vendor_key", "sign_in_token", "secret_run")


def _text_hits(value: str) -> list[tuple[int, int]]:
    """The spans of THE judge (`_text_matches`), without their kind."""
    return [(start, end) for start, end, _ in _text_matches(value)]


def _text_matches(value: str) -> list[tuple[int, int, str]]:
    """THE judge: the spans of `value` the rule refuses, in order, each with its kind. The fixed
    patterns everywhere:
    an exempt span never exempts them, so a fixed pattern that starts inside a URL's path is a hit
    whatever the URL's parts are (and it cannot run past the URL's end: no end character is in a
    fixed pattern's characters). A secret piece only outside an exempt span (a piece is a whole run
    of letters and digits, and every exempt span ends at a character that is neither, so a piece
    is inside one or outside it)."""
    fixed = (("sign_in_token", _JWT_RE), ("vendor_key", _TEXT_VENDOR_SPAN), ("own_key", _OWN_KEY))
    hits = [(*m.span(), kind) for kind, p in fixed for m in p.finditer(value)]
    exempt = _exempt_spans(value)  # sorted, not overlapping
    starts = [start for start, _ in exempt]
    for m in _PIECE_RE.finditer(value):
        if not _secret_piece(m.group(0)):
            continue
        # the last exempt span that starts at or before the piece is the only one that could hold
        # it: one bisection per piece, so the judge stays linear (up to a log) in the text
        i = bisect.bisect_right(starts, m.start()) - 1
        if i < 0 or exempt[i][1] < m.end():
            hits.append((*m.span(), "secret_run"))
    return sorted(hits)


def text_key_kind(value: str) -> str | None:
    """The kind (`TEXT_KEY_KINDS`, in that fixed order) of what the rule refuses in `value`, or
    None. The same judge as the redactor's, so the two cannot drift."""
    found = {kind for _, _, kind in _text_matches(value)}
    return next((kind for kind in TEXT_KEY_KINDS if kind in found), None)


def text_key_like(value: str) -> bool:
    """True for a comment, a ticket body or a ticket title that holds something shaped like a
    credential. A pattern match only. The rule IS `text_key_kind` (its form changed in step 3, not
    its behaviour)."""
    return text_key_kind(value) is not None


def _marker(length: int) -> str:
    """CL-624 (the outside review r2/r3 P1s): what a refused span becomes: `[redacted]` when it is
    10 characters or more, else an ASCII marker of its OWN length (`[***]` for 5). Every span is
    ASCII without whitespace, so neither the length in characters, nor in bytes, nor the line
    structure of the text can grow. The shortest span per pattern (so the marker covers every case):
    our own tokens
    12 (a 4-character prefix + 8), `sk-` 23, `gh?_` 5, GitHub's fine-grained prefix 11, `lin_api_`
    8, `xox?-` 5, `AKIA` 16, a JWT 17, a piece 32."""
    return REDACTED if length >= len(REDACTED) else "[" + "*" * max(length - 2, 0) + "]"


def _replace(value: str, hits: list[tuple[int, int]]) -> str:
    """`value` with each run of spans that overlap or touch MERGED first and replaced by ONE marker,
    whose length rule (`_marker`) is applied to the merged run: never longer, per replacement."""
    out: list[str] = []
    pos = 0
    run_start, run_end = hits[0]
    for start, end in [*hits[1:], (len(value) + 1, len(value) + 1)]:
        if start <= run_end:  # overlaps or touches the run: the run grows
            run_end = max(run_end, end)
            continue
        out += [value[pos:run_start], _marker(run_end - run_start)]
        pos, run_start, run_end = run_end, start, end
    return "".join(out) + value[pos:]


def redact_text_key_like(value: str) -> str:
    """`value` with every span the judge (`_text_hits`) refuses replaced by a marker (`_marker`):
    our own token, a vendor key (to the end of its run) and a JWT as a whole, a secret piece as
    THAT PIECE only. Then the judge reads the result again, and again, until it finds nothing.

    So, by construction: the result is never refused; redacting it again changes nothing; the
    detector refuses a text exactly when the redactor changes it (a marker never equals the span it
    replaces). It is never longer than `value`, in characters or in bytes, and its whitespace is
    untouched (every span is ASCII, holds no whitespace, and its marker is at most as long). The
    repeat matters only where a replacement takes away an exemption: it changes a URL's parts (a
    JWT that swallowed the scheme), or it breaks an integrity line (a fixed pattern inside its
    base64: the line is no longer one, and the rest of its base64 is judged). It ends: a marker's
    characters are never inside a span the judge returns (no pattern takes `[`, `*` or `]`, and the
    8 letters of `redacted` stand between brackets), so every pass turns at least one character that
    was not yet part of a marker into one, and no pass makes the text longer. The bound, with the
    all-`*` fallback (never longer, whitespace kept), is a fail-closed net that is never reached."""
    return _redact(value)[0]


_REDACT_PASSES = 64


def _redact(value: str) -> tuple[str, int]:
    """`redact_text_key_like` and the number of passes it took (the property test reads it):
    `_REDACT_PASSES + 1` means the all-`*` net was used."""
    out = value
    for passes in range(_REDACT_PASSES):
        hits = _text_hits(out)
        if not hits:
            return out, passes
        out = _replace(out, hits)
    return re.sub(r"\S", "*", value), _REDACT_PASSES + 1


# CL-624 step 2: the ONE name every AUTOMATIC writer of a comment, a ticket body or a ticket title
# calls on the text it COPIES (the grill summary, the release carrier, the automation comments and
# question card, a plugin's comment). Which redactor it is, is this line alone: the coordinator's
# choice.
redact_copied = redact_text_key_like


def validate_lane_name(name: str, taken: Collection[str] = (), *, field: str = "name") -> str:
    """The name of a lane or of a new principal: the format, not reserved, not in `taken` (the names
    of the lane's session, or the principal ids, as the caller's case is)."""
    if LANE_NAME_RE.fullmatch(name) is None:
        raise _invalid(field, "Invalid name", "format")
    if name in RESERVED_NAMES:
        raise _invalid(field, "This name is reserved", "reserved")
    if name in taken:
        raise ApiError("exists", "This name is taken", {"field": field})
    return name


# CL-681 (the coordinator's ruling, 12/11): the sentences of a NEW name that looks like a key.
# Fixed words naming the kind, never the name. A name is lower case, digits and `-` only
# (`PRINCIPAL_ID_RE`), so of `key_like`'s kinds only two can occur in it: a vendor key's prefix
# (`sk-` + 8 or more, a chat vendor's token prefix), at the start or after a `-`; and a whole name
# of 32 characters that mixes letters and digits. Our own prefixes, the `_` families and `AKIA`
# need `_` or upper case.
NAME_KEY_LIKE_VENDOR = (
    "This name starts, or goes on after a hyphen, like a key of another service, and a name that"
    " looks like a key is refused: choose another name."
)
NAME_KEY_LIKE_RUN = (
    "This name is 32 characters that mix letters and digits, which looks like a secret, and a name"
    " that looks like a key is refused: choose a shorter or another name."
)


DISPLAY_NAME_KEY_LIKE_VENDOR = (
    "A part of this name starts like a key of another service, so it is refused: choose another"
    " name."
)
DISPLAY_NAME_KEY_LIKE_RUN = (
    "This name has 32 or more characters in a row without a space and with a digit, which looks"
    " like a secret: put a space in it, leave the digit out, or choose a shorter name."
)
NAME_KEY_LIKE = (
    "name_key_like"  # the detail's reason: a word of its own for names (the web matches it alone)
)


def validate_new_name(name: str, *, field: str = "name") -> str:
    """CL-681: a NEW principal name (an agent, a lead, a person) that `key_like` refuses: the rule
    the audit applies to every evidence value and target. Every creation road audits the new name
    as its target, so such a name is refused there today with the audit's vague sentence.

    Called WHERE THE AUDIT REFUSES TODAY: directly before the first audit record that holds the new
    name, in the same transaction. So every earlier answer of the road (rights, taken, stale, other
    fields) still comes first, the status (400) and the rollback are the audit's, and only the
    sentence and the reason change (`validation_error` `{"field", "reason": "name_key_like"}`, a
    fixed sentence naming the kind, never the name). Two named exceptions refuse earlier, so a
    doomed request never reaches a Confirm card: `lead new` when the request is made (the LAST
    check of `_lead_new_prepare`) and the desktop plan (the LAST check of `desktop_lead.plan`).
    The delegated `agents.create` is refused at its bind today (`delegations.payload_hash`, before
    any row), unchanged.

    The format is each road's own check and runs before. `validate_lane_name`, `PRINCIPAL_ID_RE`,
    `PrincipalId`, `lanes.Name` and every name alias stay the format alone: the export and the
    agents-inventory import pass `validate_lane_name` as a value on STORED names, and the seed's
    config loader checks the format only."""
    if key_like(name):
        vendor = has_key(name) or _VENDOR_KEY_RE.search(name) is not None
        raise _invalid(field, NAME_KEY_LIKE_VENDOR if vendor else NAME_KEY_LIKE_RUN, NAME_KEY_LIKE)
    return name


def validate_display_name(name: str) -> None:
    """The name that people read, of an agent that is made or changed: the same rule as above, and
    here a space helps, so the sentence says so."""
    if key_like(name):
        vendor = has_key(name) or _VENDOR_KEY_RE.search(name) is not None
        sentence = DISPLAY_NAME_KEY_LIKE_VENDOR if vendor else DISPLAY_NAME_KEY_LIKE_RUN
        raise _invalid("displayName", sentence, NAME_KEY_LIKE)


# The sessions that are the operator's or the unnamed server's, never made by a create (CL-79).
RESERVED_SESSIONS = frozenset({"default", "ekinsol"})


def validate_kind(kind: str) -> str:
    if kind not in KINDS:
        raise _invalid("kind", "Unknown kind", "unknown")
    return kind


def model_format_ok(model: str) -> bool:
    return MODEL_RE.fullmatch(model) is not None


def model_allowed(model: str, allowed: Collection[str]) -> bool:
    """`allowed` = the models of the profiles of the lane's kind plus those of the live overrides
    (`allowed_models`). A switch against it is the caller's 409 `policy_violation` (§4.3)."""
    return model_format_ok(model) and model in allowed


def validate_model(model: str, allowed: Collection[str] | None = None) -> str:
    """The format, and with `allowed` also the policy. `None` checks the format only (a profile's
    own model, an import row)."""
    if not model_format_ok(model):
        raise _invalid("model", "Invalid model", "format")
    if allowed is not None and model not in allowed:
        raise _invalid("model", "This model is in no profile and no live override", "not_allowed")
    return model


def validate_effort(effort: str) -> str:
    if effort not in EFFORTS:
        raise _invalid("effort", "Unknown effort", "unknown")
    return effort


# CL-665: what a LANE can hold as its effort: one word of 1 to 16 lower-case letters, the shape of
# the lanes' columns (`024_agents_schema.sql`: `effort` / `desired_effort` CHECK). Which words a
# START may take is the model list's (`models.check_effort`); what a lane holds is stored, exported
# and restored as it is. The ONE copy in the API (the lane write, the model list's entries, the
# `agents.tsv` import and the export); `clients/crewhub_restore.py` mirrors it (stdlib-only), and a
# test holds the two equal.
LANE_EFFORT_RE = re.compile(r"[a-z]{1,16}")


def validate_lane_effort(effort: str) -> str:
    if LANE_EFFORT_RE.fullmatch(effort) is None:
        raise _invalid("effort", "Invalid effort", "format")
    return effort


def validate_permission_mode(mode: str) -> str:
    if mode not in PERMISSION_MODES:
        raise _invalid("permissionMode", "Unknown permission mode", "unknown")
    return mode


def validate_split_direction(direction: str) -> str:
    if direction not in SPLIT_DIRECTIONS:
        raise _invalid("splitDirection", "Unknown split direction", "unknown")
    return direction


def validate_where(where: str) -> str:
    if where not in LANE_PLACEMENTS:
        raise _invalid("where", "Unknown placement", "unknown")
    return where


def validate_ident(value: str, field: str) -> str:
    """A pane, a workspace, a resume or thread id: the identifier rule of the team snapshot. The
    caller reads panes and workspaces fresh from herdr before any action; this is the shape only."""
    if _IDENT_RE.fullmatch(value) is None:
        raise _invalid(field, "Invalid identifier", "format")
    return value


def _validate_path(path: str, field: str) -> str:
    if len(path) > PATH_MAX or _PATH_RE.fullmatch(path) is None:
        raise _invalid(field, "Invalid path", "format")
    if ".." in path:
        raise _invalid(field, "A path holds no '..'", "dotdot")
    if posixpath.normpath(path) != path or path.startswith("//"):
        raise _invalid(field, "A path is normalised", "not_normalised")
    return path


SYSTEM_DIRS = frozenset(
    {
        "etc",
        "usr",
        "bin",
        "sbin",
        "lib",
        "lib64",
        "boot",
        "dev",
        "proc",
        "sys",
        "run",
        "root",
        "var",
    }
)


def validate_agent_home(value: str) -> str:
    """The configured home of the agents' folders: absolute, normalised, no `..`, at least two
    components (never `/` or `/home`), and not a system directory (`/etc`, `/usr`, `/root`...).
    A wrong one would admit the whole file system through every folder rule relative to it."""
    if sys.platform == "win32":
        return _validate_windows_home(value)  # Windows only (CL-457)
    parts = value.split("/")[1:] if value.startswith("/") else []
    if (
        not value.startswith("/")
        or os.path.normpath(value) != value
        or ".." in value.split("/")
        or len(parts) < 2
        or parts[0] in SYSTEM_DIRS
        or BAD_CHARS.search(value) is not None
    ):
        raise ValueError(
            f"CHL_AGENT_HOME must be the user's own home: an absolute, normalised path of at least"
            f" two components that is not a system directory (got {value[:80]!r})"
        )
    return value


# Windows only (CL-457): the system folders of a drive, by their first component (lowercase).
WINDOWS_SYSTEM_DIRS = frozenset({"windows", "program files", "program files (x86)", "programdata"})


def _validate_windows_home(value: str) -> str:
    """Windows only (CL-457): the same rule in Windows' form, `C:\\Users\\you`: absolute on a drive
    (no UNC or device path), normalised, no `..`, at least two components below the drive's root,
    not a system folder. The folder rules relative to the home (`validate_cwd`...) stay `/`-based:
    they are not ported, so a Windows folder is refused by them (an agent cannot be given one)."""
    drive, rest = ntpath.splitdrive(value)
    parts = rest.split("\\")[1:] if rest.startswith("\\") else []
    if (
        re.fullmatch(r"[A-Za-z]:", drive) is None
        or ntpath.normpath(value) != value
        or ".." in parts
        or len(parts) < 2
        or "" in parts
        or parts[0].lower() in WINDOWS_SYSTEM_DIRS
        or "/" in value
        or BAD_CHARS.search(value) is not None
    ):
        raise ValueError(
            f"CHL_AGENT_HOME must be the user's own home: an absolute, normalised path on a drive"
            f" of at least two components that is not a system folder (got {value[:80]!r})"
        )
    return value


MISSING_HOME = (
    "CHL_AGENT_HOME is not set: put your own home folder in it (for example"
    " CHL_AGENT_HOME=/Users/you or /home/you in the install's env file), then start again"
)


def agent_home() -> str:
    """The home the agents' folders must lie in: `CHL_AGENT_HOME`, the user's own home (the
    installers write it into the env file, the desktop app sets it, prod's compose lists it).
    CL-446: there is no built-in home any more; a missing or empty variable is the one sentence
    `MISSING_HOME`. A bad value refuses the start (`check_agent_home`); here it is checked again,
    never trusted."""
    value = os.environ.get("CHL_AGENT_HOME")
    if not value:
        raise ValueError(MISSING_HOME)
    return validate_agent_home(value)


def check_agent_home() -> None:
    """Boot check: a missing, empty or implausible `CHL_AGENT_HOME` stops the start, with a plain
    line (CL-280 for a generic install; since CL-446 for every install)."""
    agent_home()


def validate_cwd(cwd: str, home: str | None = None) -> str:
    """Absolute, normalised, no `..`, the home or under it."""
    home = agent_home() if home is None else home
    _validate_path(cwd, "cwd")
    if cwd != home and not cwd.startswith(home + "/"):
        raise _invalid("cwd", f"The directory is outside the home {home}", "outside_home")
    return cwd


def validate_config_dir(config_dir: str) -> str:
    """The directory of a Claude account: absolute and never a `.claude` (the default account is the
    one without a directory; `CLAUDE_CONFIG_DIR=~/.claude` breaks it, OPS/MODELS.md)."""
    _validate_path(config_dir, "configDir")
    if config_dir == "/" or ".claude" in config_dir.split("/"):
        raise _invalid("configDir", "The default directory is never set", "default_dir")
    return config_dir


def validate_program_dir(kind: str, program_dir: str) -> str:
    """CL-744: the program's own folder of a lane of `kind` (a codex home; CL-770: an opencode
    settings folder): only a kind of `PROGRAM_DIR_ENV` has one (422 `kind` otherwise: claude
    keeps its account); absolute, normalised, plain characters, no `..`, not `/` and not
    key-shaped. Whether the folder is safe to run from (ours, under HOME, no link, not writable
    by others) is the client's judge at the start, on the machine that has it."""
    if kind not in PROGRAM_DIR_ENV:
        raise _invalid("programDir", "Only a codex or opencode lane has a program folder", "kind")
    if _PROGRAM_DIR_RE.fullmatch(program_dir) is None or program_dir.endswith("/"):
        raise _invalid("programDir", "Invalid path", "format")
    _validate_path(program_dir, "programDir")
    if key_like(program_dir):
        raise _invalid("programDir", "The folder looks like a key", "key_like")
    return program_dir


def validate_env(env: Mapping[str, str]) -> dict[str, str]:
    """The stored env of a lane: allowlisted keys, plain values, nothing key-shaped."""
    result: dict[str, str] = {}
    for key, value in env.items():
        if key in DERIVED_ENV_KEYS:
            raise _invalid("env", f"{key} is derived, never stored", "derived")
        if key not in ENV_KEYS:
            raise _invalid("env", "Unknown env key", "unknown_key")
        if not isinstance(value, str) or ENV_VALUE_RE.fullmatch(value) is None:
            raise _invalid("env", f"Invalid value for {key}", "format")
        if key_like(value):
            raise _invalid("env", f"The value of {key} looks like a key", "key_like")
        result[key] = value
    return result


# CL-782: each program's question tool, switched off by a flag in its argv (CL-772; the client's
# `CLAUDE_NO_QUESTION` and `CODEX_NO_QUESTION`, `clients/crewhub.py`). Every lane row of agents.tsv
# carries it, so a road that restores a lane from the inventory starts it with the switch; the
# import reads it with its ONE value and stores nothing (every lane has it). opencode's switch is a
# pane variable, not an argument: the restorer types it, never the env column (typed unquoted).
QUESTION_SWITCH: dict[str, tuple[str, str]] = {
    "claude": ("--disallowedTools", "AskUserQuestion"),
    "codex": ("--disable", "default_mode_request_user_input"),
}


def start_arguments(
    kind: str,
    model: str,
    effort: str | None,
    permission_mode: str = "default",
    resume_id: str | None = None,
) -> list[str]:
    """The argv after `--` of `herdr agent start`, generated and never free text (R1, §3.3).

    claude:   `[--resume I] --model M --effort E [--permission-mode bypassPermissions]
              --disallowedTools AskUserQuestion`
    codex:    `[resume T] -m M -a never -s workspace-write -c model_reasoning_effort=E
              --disable default_mode_request_user_input`
    opencode: `[--session I] --model M`

    Every part is validated here again, whatever the caller did. `agents.tsv` keeps the resume id of
    a claude lane in its own column: the export passes `resume_id=None` for that kind. A codex lane
    has one permission setting, an opencode lane no effort: the argument is not used for them.
    """
    validate_kind(kind)
    validate_model(model)
    validate_permission_mode(permission_mode)
    if resume_id is not None:
        validate_ident(resume_id, "resumeId")
    if kind == "opencode":
        return ([] if resume_id is None else ["--session", resume_id]) + ["--model", model]
    if effort is None:
        raise _invalid("effort", "This kind needs an effort", "required")
    validate_effort(effort)
    if kind == "codex":
        head = [] if resume_id is None else ["resume", resume_id]
        tail = ["-a", "never", "-s", "workspace-write", "-c", f"model_reasoning_effort={effort}"]
        return [*head, "-m", model, *tail, *QUESTION_SWITCH[kind]]
    args = [] if resume_id is None else ["--resume", resume_id]
    args += ["--model", model, "--effort", effort]
    if permission_mode != "default":
        args += ["--permission-mode", permission_mode]
    return [*args, *QUESTION_SWITCH[kind]]


def allowed_models(reader: Reader, kind: str, now: str | None = None) -> frozenset[str]:
    """The models a lane of `kind` may get: those of the profiles of its kind, and those a live
    override carries (not ended, and its moment, when it has one, not passed)."""
    validate_kind(kind)
    rows = reader.query(
        "SELECT model FROM agent_profiles WHERE kind = ?"
        " UNION SELECT model FROM policy_overrides"
        " WHERE model IS NOT NULL AND ended_at IS NULL AND (until IS NULL OR until > ?)",
        (kind, now or now_iso()),
    )
    return frozenset(str(r["model"]) for r in rows)


def owner_problem(reader: Reader, owner_user_id: str) -> str | None:
    """Why the agents features cannot start, or `None`. The owner (`CHL_OWNER_USER_ID`) must be an
    enabled admin: `missing`, `not_admin` or `disabled` otherwise (§2.1). CL-752, LAST: an
    id that can never be an owner (`ids.NOT_OWNERS`: a system principal, or the built-in owner id
    that names no one) is not one, also when a hand-made or adopted database holds an enabled admin
    of that id: `reserved`."""
    row = reader.query_one(
        "SELECT role, disabled FROM users WHERE principal_id = ?", (owner_user_id,)
    )
    if row is None:
        return "missing"
    if row["role"] != "admin":
        return "not_admin"
    if row["disabled"]:
        return "disabled"
    if owner_user_id in NOT_OWNERS:
        return "reserved"
    return None
