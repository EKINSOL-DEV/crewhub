"""Export generations of the agents inventory (CL-41 AG4a, PLAN-crewhub-loops-agents §3.3).

The way back of the import (`inventory.py`): from the database to `agents.tsv`, `MODELS.md` and
`nameplates.toml`. One bundle is one generation, named by the sha256 of its three files; the host
writes the bundle, installs it and keeps the marker (`clients/crewhub.py`, `crewhub agents`).

What the server gets is the three files as the host has them now (the sources). It needs them twice:
`MODELS.md` is prose with generated blocks. Only generated edits and source hashes leave this
module; the host splices edits locally. Full texts exist transiently for checksums and comparison.

What this module never does:
  * write a file, or say where one goes. It returns texts; the host decides its own paths.
  * carry text it did not check. Every value of a row is validated again on its way out, because a
    restore script expands it (§8). A row that does not pass stops the export: a restore file with a
    lane left out is worse than no new file.
  * trust its own output. The bundle is imported into a scratch database and compared with the
    inventory: a bundle that does not read back as the same data is refused (`export_mismatch`).
  * store or echo host prose. The bundle holds generated replacements and numeric byte ranges;
    unknown host values in diagnostics are hashed before responses or persistence.

"The same data" is the semantic snapshot below: lanes, profiles, accounts, role overrides and
nameplates. Row order, the spelling of the start arguments, the derived env and the comments of a
file are not data; the diff lists them as `normalised`.
"""

import difflib
import hashlib
import json
import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo

from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import agent_validation as rules
from crewhub_loops.domain import inventory as inv
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.features import require_owner_ready
from crewhub_loops.domain.planned import is_planned
from crewhub_loops.domain.project_rules import validate_session
from crewhub_loops.domain.runtime import DATED_SNAPSHOT
from crewhub_loops.domain.tx import Tx
from crewhub_loops.ids import CROCKFORD, ID_LEN, new_id
from crewhub_loops.textsafe import BAD_CHARS
from crewhub_loops.timeutil import now_iso, parse_iso

TSV, MODELS_MD, NAMEPLATES, FILES = inv.TSV, inv.MODELS_MD, inv.NAMEPLATES, inv.FILES
GENERATION_PREFIX = "eg_"
GENERATION_ID_RE = re.compile(rf"^{GENERATION_PREFIX}[{CROCKFORD}]{{{ID_LEN}}}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_BYTES = inv.MAX_BYTES
KEEP_TEXTS = 10  # the newest generations keep their texts; an older one keeps its checksums
DIFF_LINES = 4000  # per file, of the text diff
BLOCKS = ("overrides", "roles", "accounts")

_BEGIN = "<!-- crewhub-loops:begin {name} (generated: change it in crewhub-loops) -->"
_END = "<!-- crewhub-loops:end {name} -->"
_MARK_RE = re.compile(r"^<!-- crewhub-loops:(begin|end) ([a-z]+)\b[^>]*-->$")
_HISTORY_RE = re.compile(r"^##\s+(?:History|Geschiedenis|Historiek)\b", re.I)
_HEADING_RE = re.compile(r"^#{1,2}\s")
_SEPARATOR_RE = re.compile(r":?-+:?")
_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_WITHHELD = "[a line that looks like a key is not shown]"

# CL-162: the one sentence every generated file of the inventory starts with
# (agents.tsv and nameplates.toml as a `#` comment).
GENERATED_NOTE = (
    "Generated from crewhub-loops. Change it via Settings \u2192 Agents (or the crewhub CLI)"
    " + crewhub agents export --install; never by hand."
)
# CL-570: what a reader of the inventory must know about claude lanes: the flag is not in the file.
SETTINGS_NOTE = (
    "claude lanes: every start road adds `--settings <this machine's crewhub permissions.json>`"
    " itself; the extra-args column does not carry it."
)
TSV_HEAD = (
    "# session\tname\tkind\tpane\tcwd\tresume-session-id\textra-args (after --)"
    "\tenv (KEY=VALUE;KEY=VALUE, optional)\trecover (split <pane> <right|down>, optional)\n"
    f"# {GENERATED_NOTE}\n"
    f"# {SETTINGS_NOTE}\n"
)
NAMEPLATES_HEAD = (
    f"# Nameplates for the herdr plugin: per agent a name, a title and links.\n# {GENERATED_NOTE}\n"
)
# What MODELS.md said before the cutover (CL-90): the host's own title, now false.
# The exporter replaces exactly this line and no other. (CL-755: the two legacy lines it also
# dropped are no longer matched: a file that still holds them keeps them, as any other prose line.)
LEGACY_TITLE = "# Modellen en effort (enige bron)"
MODELS_TITLE = "# Modellen en effort (gegenereerd uit crewhub-loops)"

Snapshot = dict[str, dict[str, dict[str, Any]]]
SECTIONS = ("lanes", "profiles", "accounts", "overrides", "nameplates")


# -- who may, and when -----------------------------------------------------------------------------


def require_access(reader: Reader, actor_id: str, *, is_admin: bool, owner_user_id: str) -> None:
    """A human admin, or the crewhub lead (§5.2: "A, the lead"). Then an owner who is an enabled
    admin (§2.1); without one it fails closed as 409 `owner_unavailable`."""
    if not is_admin:
        row = reader.query_one(
            "SELECT is_crewhub_lead, disabled FROM agents WHERE principal_id = ?", (actor_id,)
        )
        if row is None or not row["is_crewhub_lead"] or row["disabled"]:
            raise ApiError("forbidden", "Admins and the crewhub lead only")
    require_owner_ready(reader, owner_user_id)


# -- the inventory, read once ----------------------------------------------------------------------


@dataclass
class Inventory:
    """The rows an export is made of, read in one transaction."""

    lanes: list[dict[str, Any]] = field(default_factory=list)
    profiles: list[dict[str, Any]] = field(default_factory=list)
    accounts: list[dict[str, Any]] = field(default_factory=list)
    overrides: list[dict[str, Any]] = field(default_factory=list)  # the live ones
    nameplates: list[dict[str, Any]] = field(default_factory=list)
    authority: str = "files"
    left_out: list[str] = field(default_factory=list)  # CL-573: one plain line per lane left out

    def account_dir(self, account_id: object) -> str | None:
        for account in self.accounts:
            if account["id"] == account_id:
                found: str | None = account["config_dir"]
                return found
        return None


def _no_pane_reason(reader: Reader, lane: Mapping[str, Any]) -> str | None:
    """CL-573: why a lane that has NO pane is left out of the files instead of refusing the whole
    export: `disabled` (its agent is), `closed`, `never started` (a lane of an agent that no
    lead start ever answered `ok`), or `gone since <time>` (CL-580: the host's listing reported
    the lane's pane gone, the `lanes.pane_gone` audit row; it comes back when the lead starts
    again and gets a pane). None for a lane with a pane, and for an enabled, open lane that once
    ran (or has no agent) and was never reported gone: that one keeps refusing as `pane/missing`."""
    if lane["pane"] is not None:
        return None
    return _lane_left_out_reason(reader, lane)


def _agent_disabled(reader: Reader, lane: Mapping[str, Any]) -> bool:
    agent_id = lane["agent_id"]
    if agent_id is None:
        return False
    agent = reader.query_one("SELECT disabled FROM agents WHERE principal_id = ?", (agent_id,))
    return agent is not None and bool(agent["disabled"])


def _lane_left_out_reason(reader: Reader, lane: Mapping[str, Any]) -> str | None:
    try:  # the line names the row: a name the file would not take refuses as before
        _ok(validate_session, lane["session"])
        _ok(rules.validate_lane_name, lane["name"])
    except _RowError:
        return None
    agent_id = lane["agent_id"]
    if agent_id is not None:
        agent = reader.query_one("SELECT disabled FROM agents WHERE principal_id = ?", (agent_id,))
        if agent is not None and agent["disabled"]:
            return "disabled"
    if lane["lifecycle"] == "closed":
        return "closed"
    if agent_id is not None:
        ran = reader.query_one(
            "SELECT 1 FROM lead_start_requests WHERE agent_id = ? AND answer = 'ok' LIMIT 1",
            (agent_id,),
        )
        if ran is None:
            return "never started"
    gone = reader.query_one(
        "SELECT ts FROM audit_entries WHERE action = 'lanes.pane_gone' AND target_id = ?"
        " ORDER BY id DESC LIMIT 1",
        (lane["id"],),
    )
    if gone is not None:
        return f"gone since {gone['ts']}"
    return None


def load(reader: Reader, now: str) -> Inventory:
    """A live override is one that did not end and whose moment, when it has one, did not pass (as
    `agent_validation.allowed_models` reads it)."""

    def rows(sql: str, params: tuple[object, ...] = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in reader.query(sql, params)]

    authority = reader.query_one("SELECT value FROM meta WHERE key = ?", (inv.AUTHORITY_KEY,))
    lanes: list[dict[str, Any]] = []
    left_out: list[str] = []
    for r in rows("SELECT * FROM agent_lanes ORDER BY session, sort, name"):
        if is_planned(r):  # CL-79b: not on the host yet, so the file has no row for it
            continue
        why = _no_pane_reason(reader, r)
        if why is None and r["pane"] is not None and _agent_disabled(reader, r):
            # CL-595: a disabled agent's lane is left out whether or not it names a pane (a dead
            # pane is still named): a reboot restore of agents.tsv must not start it again.
            # A name the files would not take refuses as before.
            try:
                _ok(validate_session, r["session"])
                _ok(rules.validate_lane_name, r["name"])
            except _RowError:
                lanes.append(r)
                continue
            left_out.append(f"left out: {r['session']}/{r['name']}: disabled")
        elif why is None:
            lanes.append(r)
        else:
            left_out.append(f"left out: {r['session']}/{r['name']}: no pane ({why})")
    return Inventory(
        lanes=lanes,
        left_out=left_out,
        profiles=rows("SELECT * FROM agent_profiles ORDER BY sort, key, variant"),
        accounts=rows("SELECT * FROM claude_accounts ORDER BY id"),
        overrides=rows(
            "SELECT * FROM policy_overrides WHERE ended_at IS NULL"
            " AND (until IS NULL OR until > ?)"
            " ORDER BY created_at, scope, scope_ref, id",
            (now,),
        ),
        nameplates=rows("SELECT * FROM nameplate_entries ORDER BY key"),
        authority="files" if authority is None else str(authority["value"]),
    )


def _json(text: object, kind: type) -> Any:
    try:
        value = json.loads(str(text))
    except ValueError:
        return kind()
    return value if isinstance(value, kind) else kind()


def snapshot(inventory: Inventory, *, timezone: str = inv.TIMEZONE) -> Snapshot:
    """The data of an inventory, comparable: what an import of the bundle must give back. A lane
    names its account by the directory, so that two databases agree whatever their ids are. The
    moment a lane was closed and the link to an agent are not in it: the file holds neither. An
    override is named by its heading in the file, which is its reason once it was imported."""
    snap: Snapshot = {section: {} for section in SECTIONS}
    for lane in inventory.lanes:
        resume = _json(lane["resume_ids"], dict).get(lane["kind"])
        snap["lanes"][f"{lane['session']}/{lane['name']}"] = {
            "kind": lane["kind"],
            "pane": lane["pane"],
            "cwd": lane["cwd"],
            "resumeId": resume,
            "model": lane["desired_model"],
            "effort": lane["desired_effort"],
            "permissionMode": lane["permission_mode"],
            "env": _json(lane["env"], dict),
            "configDir": inventory.account_dir(lane["desired_account"]),
            "programDir": lane["desired_program_dir"],
            "closed": lane["lifecycle"] == "closed",
            "closedNote": lane["closed_note"],
            "anchorPane": lane["anchor_pane"],
            "splitDirection": lane["split_direction"],
        }
    for profile in inventory.profiles:
        key = profile["key"] + (f"/{profile['variant']}" if profile["variant"] else "")
        snap["profiles"][key] = {
            "label": profile["label"],
            "kind": profile["kind"],
            "model": profile["model"],
            "effort": profile["effort"],
            "members": profile["members_text"],
        }
    for account in inventory.accounts:
        snap["accounts"][str(account["id"])] = {
            "label": account["label"],
            "configDir": account["config_dir"],
            "resets": account["resets"],
        }
    for rule in _rules(inventory, timezone):
        for override in rule.overrides:
            heading = rule.heading or str(override["reason"])  # no heading: the export stops
            snap["overrides"][f"{override['scope_ref']}: {heading}"] = {
                "model": override["model"],
                "effort": override["effort"],
                "configDir": inventory.account_dir(override["account_id"]),
                "until": override["until"],
            }
    for entry in inventory.nameplates:
        snap["nameplates"][entry["key"]] = {
            "name": entry["name"],
            "title": entry["title"],
            "color": entry["color"],
            "links": _json(entry["links"], list),
        }
    return snap


def compare(before: Snapshot, after: Snapshot) -> list[dict[str, Any]]:
    """What differs, row by row: `removed` is in `before` only, `added` in `after` only."""
    out: list[dict[str, Any]] = []
    for section in SECTIONS:
        old, new = before[section], after[section]
        for key in sorted(old.keys() | new.keys()):
            if key not in new:
                out.append({"section": section, "key": key, "change": "removed"})
            elif key not in old:
                out.append({"section": section, "key": key, "change": "added"})
            elif old[key] != new[key]:
                fields = {
                    name: {"from": old[key][name], "to": new[key][name]}
                    for name in old[key]
                    if old[key][name] != new[key][name]
                }
                out.append({"section": section, "key": key, "change": "changed", "fields": fields})
    return out


# -- a scratch database: what an import of these texts gives ---------------------------------------


@dataclass
class Read:
    inventory: Inventory
    report: inv.Report


def read_texts(
    texts: Mapping[str, str],
    accounts: Iterable[Mapping[str, Any]],
    now: str,
    *,
    home: str | None = None,
    timezone: str = inv.TIMEZONE,
) -> Read:
    """Import the three texts into a database in memory that holds the accounts of the real one,
    and read it back. The import itself decides what the texts say: nothing of it is repeated
    here."""
    home = (
        rules.agent_home() if home is None else home
    )  # CL-446: the home of THIS install, not the pc's
    scratch = Database(":memory:")
    try:
        with scratch.exclusive("a private in-memory database: its own migration") as scratch_conn:
            migrate(scratch_conn)
        with scratch.write() as conn:
            conn.execute("DELETE FROM claude_accounts")
            for account in accounts:
                conn.execute(
                    "INSERT INTO claude_accounts (id, label, config_dir, resets)"
                    " VALUES (?, ?, ?, ?)",
                    (account["id"], account["label"], account["config_dir"], account["resets"]),
                )
        report = inv.import_inventory(scratch, dict(texts), now=now, home=home, timezone=timezone)
        return Read(load(scratch, now), report)
    finally:
        scratch.close()


# -- rendering: every value is checked on its way out ----------------------------------------------


class _RowError(Exception):
    def __init__(self, what: str, reason: str) -> None:
        self.what = what
        self.reason = reason
        super().__init__(f"{what}: {reason}")


def _ok[T](validate: Callable[..., T], *args: Any) -> T:
    try:
        return validate(*args)
    except ApiError as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        raise _RowError(
            str(detail.get("field", "value")), str(detail.get("reason", exc.code))
        ) from None


def _one_line(text: str, what: str) -> str:
    if BAD_CHARS.search(text) or text != text.strip():
        raise _RowError(what, "control_character")
    if inv.secretish(text):
        raise _RowError(what, "key_like")
    return text


def arguments(
    kind: str, model: str | None, effort: str | None, mode: str, resume: str | None
) -> list[str]:
    """The start arguments of a lane as §3.3 spells them, from what the lane holds. With a model
    (and an effort, where the kind has one) this is `agent_validation.start_arguments`; a lane that
    was imported without them gets the flags of what it does hold, in the same order. The resume id
    of a claude lane is in its own column, never here."""
    _ok(rules.validate_kind, kind)
    if model is not None:
        _ok(rules.validate_model, model)
    # CL-679: the lanes' column's shape, for a lane, a role and a rule alike: the import takes the
    # same shape from their start flags, so whatever it stored is written back and reads the same
    if effort is not None:
        _ok(rules.validate_lane_effort, effort)
    _ok(rules.validate_permission_mode, mode)
    if resume is not None:
        _ok(rules.validate_ident, resume, "resumeId")
    if kind == "claude":
        args = [] if model is None else ["--model", model]
        args += [] if effort is None else ["--effort", effort]
        return args + ([] if mode == "default" else ["--permission-mode", mode])
    if kind == "opencode":
        args = [] if resume is None else ["--session", resume]
        return args + ([] if model is None else ["--model", model])
    if model is None and effort is None and resume is None:
        return []
    args = [] if resume is None else ["resume", resume]
    args += [] if model is None else ["-m", model]
    args += ["-a", "never", "-s", "workspace-write"]
    return args + ([] if effort is None else ["-c", f"model_reasoning_effort={effort}"])


def _lane_columns(lane: Mapping[str, Any], inventory: Inventory) -> list[str]:
    kind = _ok(rules.validate_kind, lane["kind"])
    closed = lane["lifecycle"] == "closed"
    if lane["pane"] is None or lane["cwd"] is None:
        raise _RowError("pane" if lane["pane"] is None else "cwd", "missing")
    resume = _json(lane["resume_ids"], dict).get(kind)
    if resume is not None and not isinstance(resume, str):
        raise _RowError("resumeId", "format")
    args = arguments(
        kind, lane["desired_model"], lane["desired_effort"], lane["permission_mode"], resume
    )
    # CL-782: a lane row carries its question switch (claude, codex), so a restore from the
    # inventory starts the lane with its question tool off; a role or a rule in MODELS.md names a
    # model and an effort only, so `arguments` itself does not add it
    args += rules.QUESTION_SWITCH.get(kind, ())
    env: list[str] = []
    if lane["desired_account"] is not None:
        if kind != "claude":
            raise _RowError("account", "not_claude")
        if all(a["id"] != lane["desired_account"] for a in inventory.accounts):
            # CL-397: NOT the same as no account. The lane points at a row that is gone (deleted
            # with the foreign keys off): its account is unknown, so it is refused, never
            # exported as the standard one
            raise _RowError("account", "no_such_account")
        config_dir = inventory.account_dir(lane["desired_account"])
        if config_dir is not None:
            env.append(f"CLAUDE_CONFIG_DIR={_ok(rules.validate_config_dir, config_dir)}")
    # CL-397: a claude lane with NO account (an old row; the server writes none since CL-388)
    # runs on the standard account, the one whose folder is null: no CLAUDE_CONFIG_DIR. It is
    # exported the way account 1 is, and the way back (an import with no folder gives that
    # account) matches the snapshot, whose `configDir` is None for both. Naming the lane and
    # leaving it out would drop it from the round trip.
    if lane["desired_program_dir"] is not None:
        # CL-744: the program's own folder, as the variable its pane is told (CODEX_HOME,
        # OPENCODE_CONFIG_DIR)
        variable = rules.PROGRAM_DIR_ENV.get(kind)
        if variable is None:
            raise _RowError("programDir", "not_this_kind")
        env.append(
            f"{variable}={_ok(rules.validate_program_dir, kind, lane['desired_program_dir'])}"
        )
    if lane["agent_id"] is not None and not closed:
        if lane["agent_id"] != lane["name"]:
            raise _RowError("agent", "not_the_name_of_the_lane")
        env.append(f"CREWHUB_AGENT={_ok(rules.validate_lane_name, lane['agent_id'])}")
    stored = _ok(rules.validate_env, _json(lane["env"], dict))
    env += [f"{key}={stored[key]}" for key in sorted(stored)]
    columns = [
        _ok(validate_session, lane["session"]),
        _ok(rules.validate_lane_name, lane["name"]),
        kind,
        _ok(rules.validate_ident, lane["pane"], "pane"),
        _ok(rules.validate_cwd, lane["cwd"]),
        resume if kind == "claude" and resume is not None else "-",
        " ".join(args),
        ";".join(env),
    ]
    if closed:
        note = lane["closed_note"]
        if note:
            if "\t" in note or note.startswith("#"):
                raise _RowError("closedNote", "format")
            columns.append(f"# {_one_line(note, 'closedNote')}")
    elif lane["anchor_pane"] is not None:
        anchor = _ok(rules.validate_ident, lane["anchor_pane"], "anchorPane")
        direction = _ok(rules.validate_split_direction, lane["split_direction"])
        columns.append(f"split {anchor} {direction}")
    if any("\t" in c or "\n" in c for c in columns):
        raise _RowError("row", "format")
    return columns


def render_tsv(inventory: Inventory) -> tuple[str, list[dict[str, str]]]:
    """Rows sorted by (session, sort, name), the closed lanes behind `#` with their id, the 9th
    column `recover` for a lane that has an anchor. A row of 8 columns is what the restore script
    of today reads."""
    out = [TSV_HEAD]
    problems: list[dict[str, str]] = []
    closed: list[str] = []
    for lane in inventory.lanes:
        where = f"{lane['session']}/{lane['name']}"
        try:
            columns = _lane_columns(lane, inventory)
        except _RowError as exc:
            problems.append(_problem("lanes", where, exc))
            continue
        line = "\t".join(columns) + "\n"
        if lane["lifecycle"] == "closed":
            closed.append("#" + line)
        else:
            out.append(line)
    if closed:
        out.append("\n# --- closed lanes: the restore skips them, their ids are kept ---\n")
        out.extend(closed)
    return "".join(out), problems


def role_drift(inventory: Inventory) -> list[dict[str, str | None]]:
    """CL-470: a lane that a role names (its `members_text`, read as `inventory._members` does)
    but whose own model or effort is not the role's. Reported, never changed: a person decides
    whether the lane follows its role or leaves it. It is no export problem: the lane may leave
    it on purpose, and a block could then never be lifted. A closed lane runs nothing."""
    found: list[dict[str, str | None]] = []
    for profile in inventory.profiles:
        if profile["kind"] is None:
            continue
        members = inv._members(profile["members_text"])
        for lane in inventory.lanes:
            if lane["name"] not in members or lane["lifecycle"] == "closed":
                continue
            if lane["kind"] != profile["kind"]:
                continue
            for field_name, own, wanted in (
                ("model", lane["desired_model"], profile["model"]),
                ("effort", lane["desired_effort"], profile["effort"]),
            ):
                # A dated snapshot is its alias (`runtime.canonical_model`); `[1m]` stays in the id.
                same = (
                    field_name == "model"
                    and own is not None
                    and wanted is not None
                    and DATED_SNAPSHOT.sub("", own, count=1)
                    == DATED_SNAPSHOT.sub("", wanted, count=1)
                )
                if own != wanted and not same:
                    found.append(
                        {
                            "section": "lanes",
                            "key": f"{lane['session']}/{lane['name']}",
                            "role": profile["key"],
                            "field": field_name,
                            "lane": own,
                            "profile": wanted,
                        }
                    )
    return found


def _problem(section: str, key: str, exc: _RowError) -> dict[str, str]:
    return {"section": section, "key": key, "field": exc.what, "reason": exc.reason}


def _toml(text: str) -> str:
    out = ['"']
    for char in text:
        if char in ('"', "\\"):
            out.append("\\" + char)
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append(f"\\u{ord(char):04x}")
        else:
            out.append(char)
    return "".join(out) + '"'


def render_nameplates(inventory: Inventory) -> tuple[str, list[dict[str, str]]]:
    """Every entry, with or without a lane (F21), sorted by its key."""
    out = [NAMEPLATES_HEAD]
    problems: list[dict[str, str]] = []
    for entry in inventory.nameplates:
        key = str(entry["key"])
        try:
            if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", key) is None:
                raise _RowError("key", "format")
            table = key if _BARE_KEY_RE.fullmatch(key) else f'"{key}"'
            lines = [f"\n[agents.{table}]\n", f"name = {_toml(_one_line(entry['name'], 'name'))}\n"]
            if entry["title"]:
                lines.append(f"title = {_toml(_one_line(entry['title'], 'title'))}\n")
            if entry["color"]:
                lines.append(f"color = {_toml(_one_line(entry['color'], 'color'))}\n")
            for link in _json(entry["links"], list):
                if not isinstance(link, dict) or set(link) != {"label", "url"}:
                    raise _RowError("links", "format")
                lines.append(f"[[agents.{table}.links]]\n")
                lines.append(f"label = {_toml(_one_line(str(link['label']), 'links'))}\n")
                lines.append(f"url = {_toml(_one_line(str(link['url']), 'links'))}\n")
        except _RowError as exc:
            problems.append(_problem("nameplates", key, exc))
            continue
        out.extend(lines)
    return "".join(out), problems


# -- MODELS.md: generated blocks in the prose of the host ------------------------------------------


def _cell(text: str, what: str) -> str:
    """The text of a table cell. A `|` or an open backtick would move the cells of its row."""
    if "|" in text or text.count("`") % 2:
        raise _RowError(what, "format")
    return _one_line(text, what)


def cell_problem(text: str) -> str | None:
    """Why a text cannot stand in a MODELS.md table cell (`format`, `control_character` or
    `key_like`), or None. The roles block's own rule: a label that fails it makes the exporter
    drop the row, so the profile routes ask this before they save (CL-182)."""
    try:
        _cell(text, "value")
    except _RowError as exc:
        return exc.reason
    return None


def _command(kind: str | None, model: str, effort: str | None, config_dir: str | None) -> str:
    """The start command of a rule, in the words the import reads. An opencode command has no
    flag for an effort: a rule that names one is written as a claude command, which has."""
    if kind is None or config_dir is not None or (kind == "opencode" and effort is not None):
        kind = "claude"
    head = "" if config_dir is None else f"CLAUDE_CONFIG_DIR={config_dir} "
    return f"{head}{kind} {' '.join(arguments(kind, model, effort, 'default', None))}"


def _roles_block(inventory: Inventory, problems: list[dict[str, str]]) -> list[str]:
    out = ["| Role | Who | Model | Effort | Start flags |", "|---|---|---|---|---|"]
    groups: dict[str, list[dict[str, Any]]] = {}
    for profile in inventory.profiles:
        groups.setdefault(profile["key"], []).append(profile)
    for key, variants in groups.items():
        try:
            first = variants[0]
            if inv._slug(first["label"]) != key:
                raise _RowError("label", "not_the_key")
            flags: list[str] = []
            for profile in variants:
                kind = profile["kind"]
                if len(variants) > 1 and profile["variant"] != kind:
                    raise _RowError("variant", "not_the_kind")
                if len(variants) == 1 and profile["variant"]:
                    raise _RowError("variant", "single")
                model = _ok(rules.validate_model, profile["model"])
                if kind is None:
                    flags.append("none (no agent)")
                    continue
                made = arguments(kind, model, profile["effort"], "default", None)
                if kind == "codex":  # a role names the model and the effort, not the fixed flags
                    made = [m for m in made if m not in ("-a", "never", "-s", "workspace-write")]
                name = {"claude": "", "codex": "Codex ", "opencode": "opencode "}[kind]
                flags.append(f"{name}`{' '.join(made)}`")
            cells = [
                _cell(first["label"], "label"),
                _cell(first["members_text"], "members"),
                "; ".join(p["model"] for p in variants),
                "; ".join(p["effort"] or "n/a" for p in variants),
                "; ".join(flags),
            ]
        except _RowError as exc:
            problems.append(_problem("profiles", key, exc))
            continue
        out.append("| " + " | ".join(cells) + " |")
    if any(p["kind"] == "claude" for p in inventory.profiles):
        out += ["", SETTINGS_NOTE]
    return out


def _accounts_block(inventory: Inventory, problems: list[dict[str, str]]) -> list[str]:
    out = ["| Account | Config | How to start | Lanes |", "|---|---|---|---|"]
    resets: list[str] = []
    for account in inventory.accounts:
        number = str(account["id"])
        try:
            label = str(account["label"])
            head = re.fullmatch(rf"Account {number}\b(.*)", label)
            if head is None:
                raise _RowError("label", "not_account_and_its_number")
            config_dir = account["config_dir"]
            if config_dir is None:
                config = "`~/.claude` + `~/.claude.json` (default)"
                start = "without `CLAUDE_CONFIG_DIR`"
            else:
                config = f"`{_ok(rules.validate_config_dir, config_dir)}`"
                start = f"`CLAUDE_CONFIG_DIR={config_dir} claude …`"
            lanes = sorted(
                lane["name"]
                for lane in inventory.lanes
                if lane["desired_account"] == account["id"] and lane["lifecycle"] != "closed"
            )
            cells = [_cell(f"{number}{head[1]}", "label"), config, start, ", ".join(lanes) or "-"]
            if account["resets"]:
                moment = _one_line(str(account["resets"]), "resets")
                if re.fullmatch(r"[A-Za-z]{2,3} \d{2}:\d{2}", moment) is None:
                    raise _RowError("resets", "format")
                resets.append(f"account {number}: {moment}")
        except _RowError as exc:
            problems.append(_problem("accounts", number, exc))
            continue
        out.append("| " + " | ".join(cells) + " |")
    if resets:
        out += ["", f"Weekly reset: {', '.join(resets)}."]
    return out


def _local(moment: str, timezone: str) -> str:
    local = parse_iso(moment).astimezone(ZoneInfo(timezone))
    return f"{_DAYS[local.weekday()]} {local:%Y-%m-%d %H:%M}"


@dataclass
class _Rule:
    """The role overrides that one rule of the file says: the same reason, model, effort, account
    and end, for one or more roles."""

    overrides: list[dict[str, Any]]
    heading: str | None = None
    said: str | None = None  # the reason, when the heading is not it
    problem: "_RowError | None" = None

    @property
    def roles(self) -> list[str]:
        return [str(o["scope_ref"]) for o in self.overrides]


def _sayable(override: Mapping[str, Any]) -> bool:
    """What a rule of the file can say and the import takes as live: a role, a model, an end that
    is a moment and nothing else. A quota, an override of a lane or of an account, one without a
    model: the file shows them in a table, and no import reads them back."""
    return (
        override["scope"] == "role"
        and override["model"] is not None
        and override["until"] is not None
        and not override["ends_on_quota"]
    )


def _reads(heading: str, timezone: str) -> tuple[object, ...] | None:
    """What the import reads in a heading, or None when it refuses it."""
    if inv._RULE_RE.match(f"**{heading}") is None:
        return None
    try:
        moment, quota, more, roles = inv._heading(heading, ZoneInfo(timezone))
    except inv._RowError:
        return None
    return moment, quota, more, roles


def _heading(rule: _Rule, timezone: str) -> tuple[str, str | None]:
    """The heading of a rule, and its reason when the heading cannot hold it. The import takes a
    heading of three parts and nothing more: the title (`TEMPORARY RULE`, with a number or
    without), the end, the roles. The reason of an imported rule is its heading and is written as
    it was, as long as it still says this end and these roles; else its title is kept. Any other
    reason is written under the rule, as prose."""
    first = rule.overrides[0]
    reason = _one_line(str(first["reason"]), "reason")
    if "**" in reason or "`" in reason or "|" in reason:
        raise _RowError("reason", "format")
    roles = rule.roles
    if not all(inv._ROLE_KEY_RE.fullmatch(role) for role in roles):
        raise _RowError("scopeRef", "format")
    want: tuple[object, ...] = (first["until"], False, [], roles)
    read = _reads(reason, timezone)
    if read == want:
        return reason, None
    title, said = "TEMPORARY RULE", None
    parts = re.split(r"\s+—\s+", reason)
    if read is not None and inv._TITLE_RE.fullmatch(parts[0]):
        title = parts[0]
    if read is None or read[2]:
        said = reason  # not a heading, or one that says more than a heading may: kept as prose
    end = _local(str(first["until"]), timezone)
    made = f"{title} — valid until {end} — roles: {', '.join(roles)}."
    if _reads(made, timezone) != want:
        raise _RowError("reason", "format")
    return made, said


def _rules(inventory: Inventory, timezone: str) -> list[_Rule]:
    groups: dict[tuple[object, ...], _Rule] = {}
    fields = ("reason", "model", "effort", "account_id", "until")
    for override in inventory.overrides:
        if _sayable(override):
            same = tuple(override[k] for k in fields)
            groups.setdefault(same, _Rule([])).overrides.append(override)
    found = list(groups.values())
    for rule in found:
        try:
            rule.heading, rule.said = _heading(rule, timezone)
        except _RowError as exc:
            rule.problem = exc
    return found


def _overrides_block(
    inventory: Inventory, problems: list[dict[str, str]], timezone: str
) -> list[str]:
    """One rule per group of role overrides that say the same: the heading with its end and its
    roles, the body its start command and nothing else. Then a table of what no rule can say."""
    keys = {profile["key"] for profile in inventory.profiles}
    kinds: dict[str, set[str | None]] = {}
    by_model: dict[str, str] = {}
    for profile in inventory.profiles:
        kinds.setdefault(profile["key"], set()).add(profile["kind"])
        if profile["kind"] is not None:
            by_model.setdefault(profile["model"], profile["kind"])
    out: list[str] = []
    for rule in _rules(inventory, timezone):
        first = rule.overrides[0]
        try:
            if rule.problem is not None:
                raise rule.problem
            if not set(rule.roles) <= keys:
                raise _RowError("scopeRef", "no_role_of_this_name")
            model = _ok(rules.validate_model, first["model"])
            of_role = {k for role in rule.roles for k in kinds.get(role, set())}
            kind = by_model.get(model) or (of_role.pop() if len(of_role) == 1 else None)
            config_dir = inventory.account_dir(first["account_id"])
            if config_dir is not None:
                _ok(rules.validate_config_dir, config_dir)
            command = _command(kind, model, first["effort"], config_dir)
        except _RowError as exc:
            problems.append(_problem("overrides", str(first["id"]), exc))
            continue
        if out:
            out.append("")
        out += [f"> **{rule.heading}**", f"> `{command}`"]
        if rule.said is not None:  # under the rule, behind a blank line: prose, read by no import
            out += ["", f"Why ({', '.join(rule.roles)}): {rule.said}"]
    others = [o for o in inventory.overrides if not _sayable(o)]
    if others:
        if out:
            out.append("")
        out.append("Overrides that a rule cannot say (shown here, read by no import):")
        out.append("")
        out.append("| Scope | Target | Model | Effort | Account | Until | Reason |")
        out.append("|---|---|---|---|---|---|---|")
        lanes = {lane["id"]: f"{lane['session']}/{lane['name']}" for lane in inventory.lanes}
        for override in others:
            try:
                until = ""
                if override["until"] is not None:
                    until = _local(str(override["until"]), timezone)
                if override["ends_on_quota"]:
                    until = f"{until} or the quota".strip()
                cells = [
                    override["scope"],
                    _cell(lanes.get(override["scope_ref"], override["scope_ref"]), "scopeRef"),
                    override["model"] or "-",
                    override["effort"] or "-",
                    "-" if override["account_id"] is None else str(override["account_id"]),
                    until,
                    _cell(str(override["reason"]), "reason"),
                ]
            except _RowError as exc:
                problems.append(_problem("overrides", str(override["id"]), exc))
                continue
            out.append("| " + " | ".join(cells) + " |")
    return out or ["No temporary rule is in force."]


@dataclass
class _Region:
    name: str
    start: int
    end: int  # exclusive
    marked: bool = False


def _regions(lines: list[str], read_rules: set[int]) -> list[_Region]:
    """What an export replaces in the prose: the marked blocks, every rule that the import read
    (its first line is in `read_rules`), and the tables of the roles and of the accounts. A rule
    that the import did not read stays where it is, as prose: it is reported, never dropped."""
    found: list[_Region] = []
    table: _Region | None = None
    blocks = inv._rule_blocks(lines)
    index = 0
    while index < len(lines):
        line = lines[index]
        mark = _MARK_RE.fullmatch(line.strip())
        if mark is not None:
            table = None
            ends = [
                i
                for i in range(index + 1, len(lines))
                if (m := _MARK_RE.fullmatch(lines[i].strip())) is not None and m[2] == mark[2]
            ]
            closes = ends and _MARK_RE.fullmatch(lines[ends[0]].strip())
            inner = [_MARK_RE.fullmatch(x.strip()) for x in lines[index + 1 : (ends or [index])[0]]]
            if (
                mark[1] != "begin"
                or mark[2] not in BLOCKS
                or not closes
                or closes[1] != "end"
                or any(inner)
                or any(r.marked and r.name == mark[2] for r in found)
            ):
                raise ApiError(
                    "validation_error",
                    f"{MODELS_MD}:{index + 1}: the markers of a generated block do not pair",
                    {"file": MODELS_MD, "line": index + 1, "reason": "markers"},
                )
            found.append(_Region(mark[2], index, ends[0] + 1, marked=True))
            index = ends[0] + 1
            continue
        if index in blocks:  # a rule is its whole block, up to the next blank line
            block = blocks[index]
            heading = next(i for i, row in enumerate(block) if inv._RULE_RE.search(row))
            if index + heading + 1 in read_rules:
                found.append(_Region("overrides", index, index + len(block)))
            table = None
            index += len(block)
            continue
        index += 1
        if not line.lstrip().startswith("|"):
            table = None
            continue
        cells = inv._cells(line)
        if all(_SEPARATOR_RE.fullmatch(c) for c in cells if c) and any(cells):
            if table is not None:
                table.end = index
            continue
        if table is None:
            head = [c.lower() for c in cells]
            name = "other"
            if head[0] in ("rol", "role") and "model" in head:
                name = "roles"
            elif head[0] == "account":
                name = "accounts"
            table = _Region(name, index - 1, index)
            if name != "other":
                found.append(table)
        else:
            table.end = index
    return found


def _own_the_head(out: list[str]) -> None:
    """CL-162: the exporter owns the head of MODELS.md.

    Line 1 is `GENERATED_NOTE` (kept when it is there, so the same inventory gives the same
    file), or, when the file opens with a `---` front-matter block, the line right after that
    block (the front matter stays first, or a reader of it would no longer see it). The legacy
    title is replaced by `MODELS_TITLE`, only when it is there VERBATIM. Every other line of the
    prose stays (CL-755: the two legacy lines too). Line endings: the host's own lines keep
    theirs; every line the exporter writes (the note, the title, the blocks) ends in "\n".
    """
    for index, line in enumerate(out):
        if line == LEGACY_TITLE and isinstance(line, _SourceLine):
            out[index] = MODELS_TITLE
            break
    at = 0
    if out and out[0] == "---":
        close = next((i for i in range(1, len(out)) if out[i] == "---"), None)
        at = 0 if close is None else close + 1  # an unclosed `---` is prose: the note is line 1
    seen = at
    while (
        at and seen < len(out) and not out[seen].strip()
    ):  # after a front matter, blank lines may stand before the note
        seen += 1
    if seen < len(out) and out[seen] == GENERATED_NOTE:
        return
    after = out[at] if at < len(out) else ""
    out[at:at] = (
        [GENERATED_NOTE, ""]
        if at == 0 and after.strip()
        else (
            [GENERATED_NOTE] if at == 0 else ["", GENERATED_NOTE] + ([""] if after.strip() else [])
        )
    )


def _add_history(lines: list[str], entry: str) -> None:
    heading = next((i for i, line in enumerate(lines) if _HISTORY_RE.match(line)), None)
    if heading is None:
        while lines and not lines[-1].strip():
            lines.pop()
        lines += ["", "## History", "", entry]
        return
    end = next(
        (i for i in range(heading + 1, len(lines)) if _HEADING_RE.match(lines[i])), len(lines)
    )
    last = end
    while last > heading + 1 and not lines[last - 1].strip():
        last -= 1
    lines[last:last] = [entry] if last > heading + 1 else ["", entry]


class _SourceLine(str):
    """A host line carries provenance while the renderer arranges generated lines."""

    source_index: int

    def __new__(cls, text: str, source_index: int) -> "_SourceLine":
        value = super().__new__(cls, text)
        value.source_index = source_index
        return value


def _splice_plan(base: str, out: list[str]) -> list[dict[str, Any]]:
    """Byte ranges refer to the exact source. Only generated lines enter replacement text.

    Never infer edits by comparing text: repeated host prose can fool a sequence matcher
    into treating a copied host line as generated. Provenance is the boundary here.
    """
    raw = base.splitlines(keepends=True)
    offsets = [0]
    for line in raw:
        offsets.append(offsets[-1] + len(line.encode()))
    edits: list[dict[str, Any]] = []
    cursor = 0
    pending: list[str] = []
    for line in out:
        if not isinstance(line, _SourceLine):
            pending.append(line + "\n")
            continue
        index = line.source_index
        if index < cursor:
            raise ValueError("Source lines must retain their order")
        if index != cursor or pending:
            edits.append(
                {"start": offsets[cursor], "end": offsets[index], "text": "".join(pending)}
            )
        pending = []
        cursor = index + 1
        if not raw[index].endswith(("\n", "\r")):
            pending.append("\n")
    if cursor < len(raw) or pending:
        edits.append({"start": offsets[cursor], "end": offsets[-1], "text": "".join(pending)})
    return edits


def splice_text(base: str, edits: list[dict[str, Any]]) -> str:
    """Materialize transiently for checksums and round-trip validation, never persistence."""
    raw = base.encode()
    pieces: list[bytes] = []
    cursor = 0
    for edit in edits:
        pieces.extend((raw[cursor : edit["start"]], edit["text"].encode()))
        cursor = edit["end"]
    pieces.append(raw[cursor:])
    return b"".join(pieces).decode()


def _tsv_plan(base: str, generated: str) -> list[dict[str, Any]]:
    out: list[str] = []
    inserted = False
    inside = False
    generated_lines = [
        "# crewhub-loops:begin agents",
        *generated.splitlines(),
        "# crewhub-loops:end agents",
    ]
    for index, line in enumerate(base.splitlines()):
        if line == "# crewhub-loops:begin agents":
            if inside:
                raise ApiError("validation_error", "agents.tsv: generated markers do not pair")
            inside = True
            if not inserted:
                out.extend(generated_lines)
                inserted = True
            continue
        if line == "# crewhub-loops:end agents":
            if not inside:
                raise ApiError("validation_error", "agents.tsv: generated markers do not pair")
            inside = False
            continue
        if inside:
            continue
        comment = line.startswith("#") and (line.startswith("# ") or "\t" not in line)
        header = line.startswith(
            ("# session\t", "# Generated by crewhub-loops", "# Generated from crewhub-loops")
        )
        if (comment and not header) or not line.strip():
            out.append(_SourceLine(line, index))
        else:
            if not inserted:
                out.extend(generated_lines)
                inserted = True
    if inside:
        raise ApiError("validation_error", "agents.tsv: generated markers do not pair")
    if not inserted:
        out.extend(generated_lines)
    return _splice_plan(base, out)


def render_models_md(
    base: str,
    inventory: Inventory,
    read_rules: set[int],
    now: str,
    *,
    timezone: str = inv.TIMEZONE,
    edits: list[dict[str, Any]] | None = None,
) -> tuple[str, list[dict[str, str]], list[str]]:
    """`base` with its generated blocks replaced: the text, what could not be written, and the
    names of the blocks that changed. Prose stays as it is, line by line. A block goes where its
    markers are, else where the first thing it replaces was, else in front of the next block or
    of the history. A history line is added when a block changed, and only then: the same
    inventory gives the same file."""
    problems: list[dict[str, str]] = []
    blocks = {
        "overrides": _overrides_block(inventory, problems, timezone),
        "roles": _roles_block(inventory, problems),
        "accounts": _accounts_block(inventory, problems),
    }
    lines: list[str] = [_SourceLine(line, i) for i, line in enumerate(base.splitlines())]
    regions = _regions(lines, read_rules)
    anchors: dict[int, str] = {}
    changed: list[str] = []
    for name in BLOCKS:
        mine = [r for r in regions if r.name == name]
        marked = [r for r in mine if r.marked]
        if marked:
            anchors[marked[0].start] = name
            if lines[marked[0].start + 2 : marked[0].end - 2] != blocks[name] or len(mine) > 1:
                changed.append(name)
        else:
            changed.append(name)
            if mine:
                anchors[mine[0].start] = name
    gone = {i for r in regions for i in range(r.start, r.end)}
    # A block that replaces nothing goes in front of the next block that has a place, else in
    # front of the history, else to the end.
    places = {name: index for index, name in anchors.items()}
    history = next((i for i, line in enumerate(lines) if _HISTORY_RE.match(line)), None)
    guests: dict[int, list[str]] = {}
    last: list[str] = []
    for position, name in enumerate(BLOCKS):
        if name in places:
            continue
        later = [places[n] for n in BLOCKS[position + 1 :] if n in places]
        target = later[0] if later else history
        if target is None:
            last.append(name)
        else:
            guests.setdefault(target, []).append(name)

    def block(name: str) -> list[str]:
        return [_BEGIN.format(name=name), "", *blocks[name], "", _END.format(name=name)]

    out: list[str] = []
    dropped = False
    for index, line in enumerate(lines):
        for name in guests.get(index, []):
            if out and out[-1].strip():
                out.append("")
            out += [*block(name), ""]
        if index in anchors:
            out += block(anchors[index])
            dropped = False
        if index in gone:
            dropped = True
            continue
        if dropped and not line.strip() and out and not out[-1].strip():
            continue  # what was taken out leaves one empty line, not two
        dropped = False
        out.append(line)
    for name in last:
        while out and not out[-1].strip():
            out.pop()
        out += ["", *block(name)]
    _own_the_head(out)
    if changed:
        day = f"{parse_iso(now).astimezone(ZoneInfo(timezone)):%Y-%m-%d}"
        _add_history(out, f"- {day}: crewhub-loops wrote {', '.join(changed)} from its inventory.")
    plan = _splice_plan(base, out)
    if edits is not None:
        edits.extend(plan)
    return splice_text(base, plan), problems, changed


# -- the bundle and its diff -----------------------------------------------------------------------


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def check_texts(texts: Mapping[str, object]) -> dict[str, str]:
    """The three files of the host, as texts of at most `MAX_BYTES` each."""
    if set(texts) != set(FILES):
        raise ApiError(
            "validation_error", f"The export takes {', '.join(FILES)}", {"field": "files"}
        )
    out: dict[str, str] = {}
    for name in FILES:
        text = texts[name]
        if not isinstance(text, str):
            raise ApiError("validation_error", f"{name} is not text", {"field": "files"})
        if len(text.encode()) > MAX_BYTES:
            raise ApiError(
                "payload_too_large", f"{name} is larger than {MAX_BYTES} bytes", {"file": name}
            )
        out[name] = text
    return out


def _no_secret(name: str, text: str) -> None:
    for number, line in enumerate(text.splitlines(), start=1):
        if inv.secretish(line):
            raise ApiError(
                "validation_error",
                f"{name}:{number} looks like a key: nothing was exported",
                {"file": name, "line": number, "reason": "key_like"},
            )


def _shown(text: str) -> list[str]:
    return [_WITHHELD if inv.secretish(line) else line for line in text.splitlines()]


def redact_diff(obj: Any) -> Any:
    """Copy the whole JSON diff, withholding any key-like string VALUE. Dict keys stay as they are:
    every key of the diff is a name in this file's code (`section`, `fields`, `from`, ...) or an
    env name of `agent_validation.ENV_KEYS`, never data someone typed (CL-470).

    Withhold the entire string so credentials with punctuation cannot leave partial tokens.
    Apply at response and persistence boundaries, including reads of older generations.
    """
    if isinstance(obj, str):
        return _WITHHELD if rules.key_like(obj) else obj
    if isinstance(obj, dict):
        return {key: redact_diff(value) for key, value in obj.items()}
    if isinstance(obj, list):
        return [redact_diff(value) for value in obj]
    return obj


# Only format vocabulary and inventory identities may be displayed verbatim. This
# gate does not try to recognize credentials: unfamiliar prose/paths/ids are hashes.
_DIFF_WORDS = (
    frozenset(
        "equivalent semantic problems normalised text section key change fields from to file line "
        "code message what lines truncated kind pane cwd resumeId model effort permissionMode env "
        "configDir programDir closed closedNote anchorPane splitDirection label members resets "
        "name title color "
        "links url until added removed changed alias resume arguments order comments "
        "generated blocks "
        "claude codex opencode default bypassPermissions low medium high right down "
        "columns duplicate toml account env:duplicate env:key_like env:format env:agent_mismatch "
        "env:program_dir not_this_kind "
        "args:value_missing args:duplicate args:unknown_flag args:unknown_value args:missing "
        "resumeId:conflict recover:format key:format model:format model:missing effort:mismatch "
        "id:format id:range configDir:missing rule:no_scope rule:roles rule:format rule:no_command "
        "rule:unknown_role rule:account rule:imported_inactive session:mismatch "
        "refused_by_database "
        "entry:format name:format title:format color:format links:format links:url "
        "entry:unknown_field name:external rule:activated rule:manual_condition".split()
    )
    | frozenset(FILES)
    | frozenset(SECTIONS)
    | frozenset(BLOCKS)
    | {_WITHHELD}
)
_SAFE_HASH = re.compile(r"^sha256:[0-9a-f]{12}$")
_CANONICAL_UUID = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")


def allow_diff(obj: Any, inventory: Inventory) -> Any:
    """Hash every unknown string VALUE (dict keys stay: see `redact_diff`) before the second net."""
    allowed = set(_DIFF_WORDS)
    for lane in inventory.lanes:
        allowed.update((lane["name"], lane["session"], f"{lane['session']}/{lane['name']}"))
    allowed.update(inventory.left_out)
    for profile in inventory.profiles:
        allowed.add(profile["key"])
        if profile["variant"]:
            allowed.add(f"{profile['key']}/{profile['variant']}")
    for row in (*inventory.lanes, *inventory.profiles, *inventory.overrides):
        model = row.get("desired_model", row.get("model"))
        if model:
            allowed.add(model)

    def visit(value: Any) -> Any:
        if isinstance(value, str):
            if value in allowed or _CANONICAL_UUID.fullmatch(value) or _SAFE_HASH.fullmatch(value):
                return value
            return "sha256:" + sha256(value)[:12]
        if isinstance(value, dict):
            return {key: visit(item) for key, item in value.items()}
        if isinstance(value, list):
            return [visit(item) for item in value]
        return value

    return visit(obj)


def _text_diff(name: str, before: str, after: str) -> dict[str, Any]:
    lines = list(
        difflib.unified_diff(
            _shown(before), _shown(after), f"{name} (host)", f"{name} (export)", lineterm="", n=2
        )
    )
    return {"lines": lines[:DIFF_LINES], "truncated": len(lines) > DIFF_LINES}


def _tsv_rows(text: str) -> dict[str, list[str]]:
    """The eight columns of every lane the import reads, in the order of the file."""
    lanes, _, _, _ = inv.parse_tsv(text)
    raw = text.splitlines()
    found: dict[str, list[str]] = {}
    for lane in lanes:
        line = raw[lane.line - 1]
        cols = (line[1:] if lane.closed else line).split("\t") + [""] * 8
        found[f"{lane.session}/{lane.name}"] = [" ".join(c.split()) for c in cols[:8]]
    return found


def _normalised(
    sources: Mapping[str, str], files: Mapping[str, str], host: Read, changed: list[str]
) -> list[dict[str, Any]]:
    """What the bundle writes another way without saying anything else. The values shown are
    those of rows that the import read, so every one of them passed its rule."""
    notes: list[dict[str, Any]] = [
        {"file": a.file, "line": a.line, "what": "alias", "from": a.found, "to": a.mapped}
        for a in host.report.aliases
    ]
    before, after = _tsv_rows(sources[TSV]), _tsv_rows(files[TSV])
    for key, cols in before.items():
        if key not in after:
            continue
        for index, what in ((5, "resume"), (6, "arguments"), (7, "env")):
            if cols[index] != after[key][index]:
                note = {"file": TSV, "key": key, "what": what}
                notes.append({**note, "from": cols[index], "to": after[key][index]})
    if [k for k in before if k in after] != [k for k in after if k in before]:
        notes.append({"file": TSV, "what": "order", "to": "session, place, name"})
    for name in (TSV, NAMEPLATES):
        if sources[name] == files[name]:
            continue
        lanes = {lane.line for lane in inv.parse_tsv(sources[name])[0]} if name == TSV else set()
        comments = sum(
            1
            for number, line in enumerate(sources[name].splitlines(), start=1)
            if line.lstrip().startswith("#") and number not in lanes
        )
        if comments:
            notes.append({"file": name, "what": "comments", "from": comments, "to": "generated"})
    if changed:
        notes.append({"file": MODELS_MD, "what": "blocks", "to": changed})
    return notes


INACTIVE = "rule:imported_inactive"


def _as_read(
    read: Read, models: str, home: str, timezone: str
) -> tuple[Snapshot, list[inv.Problem]]:
    """What three texts say, and what of them could not be read. The import never makes a rule
    active: every rule comes in as an inactive override and is reported. So the overrides of a
    text are not what its import made live (nothing), they are the rules in its generated block,
    in the plain form, by what they say. For those the report of the import is no problem: it is
    what an export looks like once it is read. A rule anywhere else is prose that no inventory
    holds, and stays reported."""
    snap = snapshot(read.inventory, timezone=timezone)
    lines = models.splitlines()
    inside = [r for r in _regions(lines, set()) if r.marked and r.name == "overrides"]
    rules = inv.parse_models_md(models, home=home, timezone=timezone)[2]
    known = {p["key"] for p in read.inventory.profiles}
    written: set[int] = set()
    for rule in rules:
        if not any(r.start < rule.line <= r.end for r in inside):
            continue
        plain = not rule.conditions and rule.until is not None and not rule.ends_on_quota
        if not plain or rule.model is None or not set(rule.roles) <= known:
            continue
        written.add(rule.line)
        for role in rule.roles:
            snap["overrides"][f"{role}: {rule.reason}"] = {
                "model": rule.model,
                "effort": rule.effort,
                "configDir": rule.config_dir,
                "until": rule.until,
            }
    problems = [
        p
        for p in read.report.problems
        if not (p.file == MODELS_MD and p.code == INACTIVE and p.line in written)
    ]
    return snap, problems


@dataclass
class Bundle:
    files: dict[str, str]
    checksums: dict[str, str]
    sources: dict[str, str]
    diff: dict[str, Any]
    authority: str


def build(
    inventory: Inventory,
    sources: Mapping[str, str],
    now: str,
    *,
    home: str | None = None,
    timezone: str = inv.TIMEZONE,
) -> Bundle:
    """The bundle of this inventory against these sources, checked, with its diff. Raises 409
    `export_mismatch` when a row cannot be written or the bundle does not read back as the
    inventory, or 400 when generated rows are unsafe or generated markers do not pair.
    Host prose is kept only transiently; persisted files contain generated byte-range edits."""
    home = (
        rules.agent_home() if home is None else home
    )  # CL-446: the home of THIS install, not the pc's
    host = read_texts(sources, inventory.accounts, now, home=home, timezone=timezone)
    unread = {p.line for p in host.report.problems if p.file == MODELS_MD}
    found_rules = inv.parse_models_md(sources[MODELS_MD], home=home, timezone=timezone)[2]
    read_rules = {rule.line for rule in found_rules} - unread
    tsv, problems = render_tsv(inventory)
    nameplates, more = render_nameplates(inventory)
    problems += more
    models_edits: list[dict[str, Any]] = []
    models, more, changed = render_models_md(
        sources[MODELS_MD], inventory, read_rules, now, timezone=timezone, edits=models_edits
    )
    problems += more
    if problems:
        raise ApiError(
            "export_mismatch",
            "The inventory holds rows that cannot be written to a file",
            {"problems": problems},
        )
    plans = {
        TSV: _tsv_plan(sources[TSV], tsv),
        MODELS_MD: models_edits,
        NAMEPLATES: [{"start": 0, "end": len(sources[NAMEPLATES].encode()), "text": nameplates}],
    }
    generated = {
        name: json.dumps({"v": 2, "edits": plans[name]}, ensure_ascii=False) for name in FILES
    }
    for name in FILES:
        for edit in plans[name]:
            _no_secret(name, edit["text"])
    files = {name: splice_text(sources[name], plans[name]) for name in FILES}
    # The way back: the bundle, imported, is the inventory.
    back = read_texts(files, inventory.accounts, now, home=home, timezone=timezone)
    mine = snapshot(inventory, timezone=timezone)
    theirs, unreadable = _as_read(back, files[MODELS_MD], home, timezone)
    differs = compare(theirs, mine)
    # A rule of the prose stayed where it was: the bundle reports it again, and nothing else.
    before, unread_rows = _as_read(host, sources[MODELS_MD], home, timezone)
    rule_lines = {
        number
        for number, line in enumerate(sources[MODELS_MD].splitlines(), start=1)
        if inv._RULE_RE.search(line)
    }
    kept = sorted(p.code for p in unread_rows if p.file == MODELS_MD and p.line in rule_lines)
    if differs or sorted(p.code for p in unreadable) != kept:
        raise ApiError(
            "export_mismatch",
            "The export does not read back as the inventory",
            {
                "differences": redact_diff(allow_diff(differs[:50], inventory)),
                "unreadable": [
                    {"file": p.file, "line": p.line, "code": p.code} for p in unreadable
                ][:50],
            },
        )
    semantic = compare(before, mine)
    unreadable_rows = [
        {"file": p.file, "line": p.line, "code": p.code, "message": "\n".join(_shown(p.message))}
        for p in unread_rows
    ]
    diff = {
        "equivalent": not semantic and not unreadable_rows,
        "semantic": semantic,
        "problems": unreadable_rows,
        "leftOut": list(inventory.left_out),
        "drift": role_drift(inventory),
        "normalised": _normalised(sources, files, host, changed),
        "text": {name: _text_diff(name, sources[name], files[name]) for name in FILES},
    }
    return Bundle(
        files=generated,
        checksums={name: sha256(files[name]) for name in FILES},
        sources={name: sha256(sources[name]) for name in FILES},
        diff=diff,
        authority=inventory.authority,
    )


# -- generations -----------------------------------------------------------------------------------


def authority_origin(reader: Reader) -> str:
    """HOW the authority became `db` (CL-268): `fresh` (a database seeded new: nobody adopted the
    host's inventory files) or `cutover`. A database that is `db` and has no row got there by the
    owner's cutover, before the key existed."""
    row = reader.query_one("SELECT value FROM meta WHERE key = ?", (inv.AUTHORITY_ORIGIN_KEY,))
    return "fresh" if row is not None and row["value"] == "fresh" else "cutover"


def _generation(
    row: sqlite3.Row | Mapping[str, Any], inventory: Inventory, *, texts: bool, origin: str
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "generation": {
            "id": row["id"],
            "state": row["state"],
            "authority": row["authority"],
            "authorityOrigin": origin,
            "exportedAt": row["exported_at"],
            "by": row["by"],
            "installedAt": row["installed_at"],
            "installedBy": row["installed_by"],
            "checksums": json.loads(row["checksums"]),
            "sources": json.loads(row["sources"]),
        },
        "diff": redact_diff(allow_diff(json.loads(row["diff"]), inventory)),
    }
    files = None if row["files"] is None else json.loads(row["files"])
    # Legacy generations stored whole host files. Never echo them after this change.
    if files is not None:
        try:
            if any(json.loads(files[name]).get("v") != 2 for name in FILES):
                files = None
        except (ValueError, AttributeError, KeyError, TypeError):
            files = None
    out["generation"]["bundleChecksums"] = (
        None if files is None else {name: sha256(files[name]) for name in FILES}
    )
    if texts:
        out["files"] = files
    return out


def check(
    db: Database,
    texts: Mapping[str, object],
    *,
    now: str | None = None,
    home: str | None = None,
    timezone: str = inv.TIMEZONE,
) -> dict[str, Any]:
    """`--check`: the bundle and its diff against the files of the host. Nothing is written."""
    sources = check_texts(texts)
    now = now or now_iso()
    with db.write() as conn:
        inventory = load(Tx(conn), now)
    bundle = build(inventory, sources, now, home=home, timezone=timezone)
    return {
        "generation": None,
        "authority": bundle.authority,
        "checksums": bundle.checksums,
        "diff": redact_diff(allow_diff(bundle.diff, inventory)),
    }


def create(
    db: Database,
    texts: Mapping[str, object],
    actor_id: str,
    *,
    now: str | None = None,
    home: str | None = None,
    timezone: str = inv.TIMEZONE,
) -> dict[str, Any]:
    """Make the bundle and keep it as a generation. The same bundle against the same sources is
    the generation that exists already: one bundle, one row."""
    sources = check_texts(texts)
    now = now or now_iso()
    with db.write() as conn:
        inventory = load(Tx(conn), now)
    bundle = build(inventory, sources, now, home=home, timezone=timezone)
    checksums = json.dumps(bundle.checksums, sort_keys=True)
    hashes = json.dumps(bundle.sources, sort_keys=True)
    # CL-573: the left-out lines are part of what the generation says, so of its identity
    left = json.dumps(
        redact_diff(allow_diff(bundle.diff, inventory))["leftOut"],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    with db.write() as conn:
        row = conn.execute(
            "SELECT * FROM export_generations WHERE checksums = ? AND sources = ?"
            " AND authority = ? AND COALESCE(json_extract(diff, '$.leftOut'), '[]') = ?"
            " AND files IS NOT NULL AND NOT EXISTS (SELECT 1 FROM audit_entries a"
            " WHERE a.action = 'inventory.cutover.approve' AND a.target_id = export_generations.id)"
            " ORDER BY exported_at DESC, id DESC LIMIT 1",
            (checksums, hashes, bundle.authority, left),
        ).fetchone()
        if (
            row is not None
            and _generation(row, inventory, texts=True, origin="cutover")["files"] is None
        ):
            row = None
        if row is None:
            ident = new_id(GENERATION_PREFIX)
            conn.execute(
                "INSERT INTO export_generations"
                ' (id, checksums, sources, files, diff, authority, exported_at, "by")'
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ident,
                    checksums,
                    hashes,
                    json.dumps(bundle.files, sort_keys=True, ensure_ascii=False),
                    json.dumps(
                        redact_diff(allow_diff(bundle.diff, inventory)),
                        sort_keys=True,
                        ensure_ascii=False,
                    ),
                    bundle.authority,
                    now,
                    actor_id,
                ),
            )
            _audit(
                conn,
                now,
                actor_id,
                "inventory.export",
                ident,
                {
                    "checksums": bundle.checksums,
                    "sources": bundle.sources,
                    "authority": bundle.authority,
                    "semantic": len(bundle.diff["semantic"]),
                    "problems": len(bundle.diff["problems"]),
                },
                "exported",
            )
            conn.execute(
                "UPDATE export_generations SET files = NULL WHERE files IS NOT NULL"
                " AND state <> 'installed' AND id NOT IN (SELECT id FROM export_generations"
                " ORDER BY exported_at DESC, id DESC LIMIT ?)",
                (KEEP_TEXTS,),
            )
            row = conn.execute("SELECT * FROM export_generations WHERE id = ?", (ident,)).fetchone()
        return _generation(row, inventory, texts=True, origin=authority_origin(Tx(conn)))


def _audit(
    conn: sqlite3.Connection,
    now: str,
    actor_id: str,
    action: str,
    target: str,
    evidence: dict[str, object],
    outcome: str,
) -> None:
    """The actor is the authenticated principal; the evidence holds checksums and counts only."""
    conn.execute(
        "INSERT INTO audit_entries (ts, actor_id, action, target_id, evidence, outcome)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (now, actor_id, action, target, json.dumps(evidence, sort_keys=True), outcome),
    )


def get(reader: Reader, generation: str | None = None, *, texts: bool = True) -> dict[str, Any]:
    """One generation, or the newest; 404 when there is none."""
    if generation is None:
        row = reader.query_one(
            "SELECT * FROM export_generations ORDER BY exported_at DESC, id DESC LIMIT 1"
        )
    elif GENERATION_ID_RE.fullmatch(generation) is None:
        raise ApiError("validation_error", "Invalid generation", {"field": "generation"})
    else:
        row = reader.query_one("SELECT * FROM export_generations WHERE id = ?", (generation,))
    if row is None:
        raise ApiError("not_found", "No such export generation")
    return _generation(row, load(reader, now_iso()), texts=texts, origin=authority_origin(reader))


def mark_installed(
    db: Database,
    generation: str,
    checksums: Mapping[str, object],
    actor_id: str,
    *,
    now: str | None = None,
) -> dict[str, Any]:
    """The host installed this generation: its marker names these checksums. Refused when they are
    not the generation's (409 `export_mismatch`) and while the files decide (409
    `authority_files`): a bundle of stage 1 is looked at, never installed."""
    if GENERATION_ID_RE.fullmatch(generation) is None:
        raise ApiError("validation_error", "Invalid generation", {"field": "generation"})
    now = now or now_iso()
    with db.write() as conn:
        row = conn.execute(
            "SELECT * FROM export_generations WHERE id = ?", (generation,)
        ).fetchone()
        if row is None:
            raise ApiError("not_found", "No such export generation")
        if dict(checksums) != json.loads(row["checksums"]):
            raise ApiError(
                "export_mismatch",
                "These are not the checksums of this generation",
                {"generation": generation},
            )
        authority = conn.execute(
            "SELECT value FROM meta WHERE key = ?", (inv.AUTHORITY_KEY,)
        ).fetchone()
        if row["authority"] != "db" or authority is None or authority["value"] != "db":
            raise ApiError(
                "authority_files",
                "The files decide: an export is installed after the cutover only",
                {"generation": generation},
            )
        if row["state"] != "installed":
            conn.execute(
                "UPDATE export_generations SET state = 'superseded' WHERE state = 'installed'"
            )
            conn.execute(
                "UPDATE export_generations SET state = 'installed', installed_at = ?,"
                " installed_by = ? WHERE id = ?",
                (now, actor_id, generation),
            )
            _audit(
                conn,
                now,
                actor_id,
                "inventory.install",
                generation,
                {"checksums": json.loads(row["checksums"])},
                "installed",
            )
        row = conn.execute(
            "SELECT * FROM export_generations WHERE id = ?", (generation,)
        ).fetchone()
        return _generation(row, load(Tx(conn), now), texts=False, origin=authority_origin(Tx(conn)))
