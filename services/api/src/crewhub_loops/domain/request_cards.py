"""CL-949: the words of every card that waits for the owner's click, one function per action.

THE RULE stands at the head of `request_words.py` and counts for every line here too. `delegations`
reads `WORDS` and `target_shown` from this module.
"""

import json
import logging
from collections.abc import Callable
from typing import Any, cast

from crewhub_loops.api.errors import ApiError, revision_conflict
from crewhub_loops.domain import request_ends, request_words
from crewhub_loops.domain.common import Reader, is_off, strip_control
from crewhub_loops.domain.repos import DEFAULT_BRANCH, SCHEMES, Repo, branch_ok
from crewhub_loops.domain.request_words import (
    EXACT,
    NO_REPO,
    Lines,
    _agent,
    _chosen,
    _manages,
    _name,
    _project,
    _repo,
    as_json,
    exactly_shown,
)
from crewhub_loops.domain.tx import Tx
from crewhub_loops.ids import MILESTONE_KEY_RE, PRINCIPAL_ID_RE, PROJECT_SLUG_RE

log = logging.getLogger(__name__)

NONE = "none"
# A field that a later version may send and this one has no words for: said, never left out
UNKNOWN = ("Something this card has no words for", NONE, "a new value", False)


def _given(value: Any) -> bool:
    """False for a field that was not sent (`UNSET` is a dict in the bound content)."""
    return value is not None and value != {"absent": True}


def _or_none(value: Any) -> str:
    return NONE if value in (None, "", []) else _chosen(value)


def _text(value: Any) -> str:
    """A text of several lines, on one line; the card opens the whole."""
    return NONE if not value else _chosen(value, " ".join(str(value).split()))


def _stored(value: Any) -> Any:
    """The name of a project or a label, or a description, as the write keeps it."""
    return strip_control(value).strip() if isinstance(value, str) else value


def _list(value: Any) -> str:
    return _text("\n".join(str(part) for part in value or []))


def _id(tx: Reader, value: Any) -> str:
    """An agent on a line of its own, by its id."""
    if value is None:
        return NONE
    found = _agent(tx, value)
    return found.strip('"')


def _new_lead(tx: Reader, value: Any) -> str:
    line = request_words.NewLead(_id(tx, value))
    line.agent = str(value)
    return line


# A field: its label, how the old and the new value read, and whether they are the same
Row = tuple[str, str, str, bool]


def _row(label: str, old: Any, new: Any, show: Callable[[Any], str]) -> Row:
    """Compared as they are stored, not as they read: two values can look the same."""
    return label, show(old), show(new), (old or None) == (new or None)


def _changes(rows: list[Row]) -> tuple[str, Lines]:
    """The names of what really changes, for the sentence, and an old and a new line for each."""
    differ = [row for row in rows if not row[3]]
    lines: Lines = []
    for label, old, new, _ in differ:
        lines += [(f"{label} now", old), (f"{label} becomes", new)]
        if _whole(old) == _whole(new):
            lines.append((f"{label}, take care", "The two look the same here, but they differ."))
    return ", ".join(label.lower() for label, _, _, _ in differ), lines


def _whole(value: str) -> str:
    return value.full if isinstance(value, request_words.Cut) else value


def _change(what: str, names: str) -> tuple[str, str]:
    if not names:
        return ("Change", f"Nothing: {what} is like this already.")
    return ("Change", f"Change {what}: {names}.")


def _by_slug(tx: Reader, slug: Any) -> Any:
    return tx.query_one("SELECT * FROM projects WHERE slug = ?", (slug,))


# -- projects ------------------------------------------------------------------------------------


def project_create_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    slug = str(payload["slug"])
    if PROJECT_SLUG_RE.fullmatch(slug) is None:
        what = "with a short name that is not allowed"
    else:
        what = f'"{slug}"'
    lines = [("Change", f"Make a new project {what}.")]
    if _by_slug(tx, slug) is not None:
        lines.append(("Now", "A project with this short name exists already."))
    lines += [
        ("Project name", _chosen(payload["name"])),
        ("Ticket prefix", _chosen(payload["key"])),
        ("Lead", _new_lead(tx, payload["lead_id"])),
    ]
    start = payload["start_from"]
    if start:
        lines.append(("Starts from", _chosen(f"{start['owner']}/{start['repo']}")))
        lines.append(("Branch", _chosen(start["branch"] or DEFAULT_BRANCH)))
    for label, field in (*PROJECT_FIELDS, ("Description", "description")):
        if payload[field]:
            lines.append((label, _text(payload[field])))
    if payload["sort"]:
        lines.append(("Place in the list", _chosen(payload["sort"])))
    return lines


PROJECT_FIELDS = (
    ("Folder", "root_folder"),
    ("Herdr session", "herdr_session"),
    ("Type", "type"),
    ("Color", "color"),
    ("Icon", "icon"),
)


def project_patch_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    row = _by_slug(tx, payload["slug"])
    if row is None:
        return [("Change", "Change a project that does not exist.")]
    rows: list[Row] = []
    for label, field in (("Name", "name"), ("Ticket prefix", "key")):
        if _given(payload[field]):
            value = _stored(payload[field]) if field == "name" else payload[field]
            rows.append(_row(label, row[field], value, _chosen))
    if _given(payload["lead_id"]):
        old, new = row["lead_id"], payload["lead_id"]
        rows.append(("Lead", _id(tx, old), _new_lead(tx, new), old == new))
    for label, field in PROJECT_FIELDS:
        if payload[field] != {"absent": True}:  # None clears it
            rows.append(_row(label, row[field], payload[field], _or_none))
    if _given(payload["description"]):
        rows.append(_row("Description", row["description"], _stored(payload["description"]), _text))
    if payload["extra_folders"] is not None:
        folders = json.loads(row["extra_folders"] or "[]")
        rows.append(_row("Extra folders", folders, payload["extra_folders"], _list))
    for field, value in (payload["release"] or {}).items():
        if field == "app_note":
            rows.append(_row("App note of a release", row[field], value, _or_none))
        else:
            rows.append(UNKNOWN)
    names, lines = _changes(rows)
    if any(name == "Lead becomes" for name, _ in lines):
        lines.append(
            ("Its work", "Tickets stay with who has them now. New ones go to the new lead.")
        )
    return [_change(_project(row), names), *lines, *_name(row)]


def project_archive_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    from crewhub_loops.domain.projects import archive_lead_note

    row = _by_slug(tx, payload["slug"])
    lines = [
        ("Change", f"Archive {_project(row)}. It leaves the lists and nobody can change it."),
        *_archived(row),
    ]
    note = archive_lead_note(tx, str(payload["slug"]))
    if row is not None and note is not None:  # the running lead of other projects (CL-542)
        lead = str(row["lead_id"])
        said = request_words.Passing(f"{_agent(tx, lead)}{note.removeprefix(lead)}.")
        lines.append(("Its lead", said))
    return [*lines, *_name(row)]


def project_restore_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    row = _by_slug(tx, payload["slug"])
    change = f"Open {_project(row)} again. It comes back in the lists and can be changed."
    lines = [("Change", change), *_archived(row)]
    if row is not None:
        rights = tx.query(
            "SELECT DISTINCT agent_id, project_id IS NULL AS every FROM agent_rights"
            " JOIN agents a ON a.principal_id = agent_id AND a.disabled = 0"
            " WHERE revoked_at IS NULL AND \"right\" = 'project_admin'"
            " AND (project_id = ? OR project_id IS NULL) ORDER BY agent_id, every",
            (row["id"],),
        )
        may = ", ".join(dict.fromkeys(_agent(tx, right["agent_id"]) for right in rights))
        lines += [
            ("Tasks that start again", _tasks_on(tx, "t.project_id = ?", row["id"])),
            ("Who may manage it again", may or "No agent has a right for it."),
        ]
        lead = str(row["lead_id"])
        if is_off(tx, lead):
            said = f"{_agent(tx, lead)} is switched off. Nobody leads this project then."
            lines.append(("Its lead", request_words.Passing(said)))
    return [*lines, *_name(row)]


def _tasks_on(tx: Tx, where: str, *values: Any) -> str:
    """How many scheduled tasks run by themselves as soon as the project or the agent is back."""
    row = tx.query_one(
        "SELECT count(*) AS n FROM scheduled_tasks t"  # noqa: S608 - `where` is fixed text
        " JOIN scheduled_tasks_settings s ON s.project_id = t.project_id AND s.enabled = 1"
        " JOIN projects p ON p.id = t.project_id"
        f" WHERE t.state = 'on' AND t.deleted_at IS NULL AND {where}",
        values,
    )
    count = 0 if row is None else int(row["n"])
    return f"{count} scheduled task{'' if count == 1 else 's'}."


def _archived(row: Any) -> Lines:
    if row is None:
        return []
    return [("Now", "It is archived." if row["archived_at"] else "It is not archived.")]


# -- agents and rights ---------------------------------------------------------------------------


def agent_create_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    name = str(payload["name"])
    allowed = PRINCIPAL_ID_RE.fullmatch(name) is not None
    what = f'"{name}"' if allowed else "with a name that is not allowed"
    lines = [("Change", f"Make a new agent {what}.")]
    if tx.query_one("SELECT 1 FROM principals WHERE id = ?", (name,)) is not None:
        lines.append(("Now", "This name is in use already."))
    role = payload["role"]
    lines += [
        ("Display name", _chosen(payload["display_name"])),
        ("Role", role if role in ("lead", "probe") else "a role that does not exist"),
        ("Herdr session", _chosen(payload["herdr_session"])),
    ]
    kinds = [kind for kind in ("external", "reader", "viewer") if payload[kind]]
    if kinds:  # a person makes these in the web: such a request is refused
        lines.append(("Kind", ", ".join(kinds)))
    return lines


def agent_patch_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    name, changes = payload["name"], payload["changes"]
    row = tx.query_one(
        "SELECT a.*, p.display_name FROM agents a JOIN principals p ON p.id = a.principal_id"
        " WHERE a.principal_id = ?",
        (name,),
    )
    if row is None:
        return [("Change", "Change an agent that does not exist.")]
    rows: list[Row] = []
    for label, field in (("Display name", "display_name"), ("Herdr session", "herdr_session")):
        if field in changes:
            value = changes[field]
            value = value.strip() if field == "display_name" else value  # as the write keeps it
            rows.append(_row(label, row[field], value, _chosen))
    if "disabled" in changes:
        off = {True: "off", False: "on"}
        becomes = off.get(changes["disabled"], "a value that does not exist")
        now = off[bool(row["disabled"])]
        rows.append(("State", now, becomes, now == becomes))
    if set(changes) - {"display_name", "herdr_session", "disabled"}:
        rows.append(UNKNOWN)
    names, lines = _changes(rows)
    if row["disabled"] and changes.get("disabled") is False:
        mine = "p.archived_at IS NULL AND (t.agent = ? OR (t.agent = '@lead' AND p.lead_id = ?))"
        lines += [
            ("Tasks that start again", _tasks_on(tx, mine, name, name)),
            ("What it may do again", _manages(tx, str(name))),
        ]
    return [_change(f"the agent {_agent(tx, name)}", names), *lines]


def right_revoke_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    right = tx.query_one("SELECT * FROM agent_rights WHERE id = ?", (payload["right_id"],))
    if right is None:
        return [("Change", "Take away a right that does not exist.")]
    agent = _agent(tx, right["agent_id"])
    if right["project_id"] is None:
        row, what = None, "to manage ALL projects"
    else:
        row = tx.query_one("SELECT slug, name FROM projects WHERE id = ?", (right["project_id"],))
        what = f"to manage {_project(row)}"
    now = _manages(tx, str(right["agent_id"]))
    if right["revoked_at"] is not None:
        now = f"This right was taken away already. {now}"
    lines = [("Change", f"TAKE AWAY from {agent} the right {what}."), ("Now", now)]
    if tx.query_one(
        "SELECT 1 FROM agent_rights WHERE agent_id = ? AND id != ? AND revoked_at IS NULL"
        " AND \"right\" = 'project_admin' AND project_id IS NULL",
        (right["agent_id"], right["id"]),
    ):
        lines.append(("What stays", "It may still manage ALL projects."))
    return [*lines, *_name(row)]


def right_list_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    return [("Change", "Nothing. It reads which agent may manage which project.")]


# -- labels --------------------------------------------------------------------------------------


def _where(row: Any, slug: Any) -> str:
    return "all projects" if slug is None else _project(row)


def _used(tx: Tx, label: str) -> str:
    from crewhub_loops.domain.labels import label_usage

    count = label_usage(tx, [label]).get(label, 0)
    return "It is on tickets." if count else "It is on no ticket."


def label_create_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    row = _by_slug(tx, payload["project_slug"])
    return [
        ("Change", f"Make a new label for {_where(row, payload['project_slug'])}."),
        ("Label", _chosen(payload["name"])),
        ("Color", _chosen(payload["color"])),
        *_name(row),
    ]


def _label(tx: Tx, payload: dict[str, Any]) -> tuple[Any, Any, str]:
    """The label, its project, and both in words. Only where the request looks for it."""
    row = _by_slug(tx, payload["project_slug"])
    label = tx.query_one("SELECT * FROM labels WHERE id = ?", (payload["label_id"],))
    wanted = None if row is None else row["id"]
    if label is None or label["project_id"] != wanted:
        return None, row, "a label that does not exist"
    return label, row, f"a label of {_where(row, payload['project_slug'])}"


def label_patch_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    label, row, what = _label(tx, payload)
    if label is None:
        return [("Change", f"Change {what}.")]
    rows = [
        _row(title, label[field], _stored(payload[field]), _chosen)
        for title, field in (("Name", "name"), ("Color", "color"))
        if payload[field] is not None
    ]
    names, lines = _changes(rows)
    if not any(name == "Name now" for name, _ in lines):
        lines.insert(0, ("Label", _chosen(label["name"])))
    return [
        _change(what, names),
        *lines,
        ("Where it is", request_words.Passing(_used(tx, str(label["id"])))),
        *_name(row),
    ]


def label_delete_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    label, row, what = _label(tx, payload)
    if label is None:
        return [("Change", f"DELETE {what}.")]
    used = _used(tx, str(label["id"]))
    if used != "It is on no ticket.":
        used += " A label in use cannot be deleted: this will be refused."
    return [
        ("Change", f"DELETE {what}."),
        ("Label", _chosen(label["name"])),
        ("Color", _chosen(label["color"])),
        ("Where it is", used),
        *_name(row),
    ]


# -- milestones ----------------------------------------------------------------------------------

STATES = {"planned": "planned", "active": "active", "done": "done", "cancelled": "cancelled"}


def _formatted(doc: Any) -> str:
    """A formatted text as it is typed, so that a link shows its address."""
    from crewhub_loops.richtext.markdown_out import doc_to_markdown

    return _text(doc_to_markdown(doc) if doc else None)


def _person(tx: Tx, value: Any) -> str:
    if value is None:
        return "nobody"
    row = tx.query_one("SELECT kind, display_name FROM principals WHERE id = ?", (value,))
    if row is not None and row["kind"] == "user":
        return _chosen(row["display_name"])
    return _id(tx, value) if row is not None else "somebody who does not exist"


def _milestone(tx: Reader, ref: Any) -> tuple[Any, Any, str]:
    """The milestone, its project, and its number in words."""
    from crewhub_loops.api.errors import ApiError
    from crewhub_loops.domain.milestones import get_milestone, milestone_key

    try:
        found = get_milestone(tx, str(ref))
    except ApiError:
        return None, None, "a milestone that does not exist"
    row = tx.query_one("SELECT * FROM projects WHERE id = ?", (found["project_id"],))
    key = milestone_key(str(row["key"]), int(found["number"])) if row is not None else ""
    if MILESTONE_KEY_RE.fullmatch(key) is None:
        return None, None, "a milestone that does not exist"
    return found, row, f'the milestone "{key}"'


def _titled(found: Any, row: Any, title: str = "Title") -> Lines:
    return [] if found is None else [(title, _chosen(found["title"])), *_name(row)]


def milestone_create_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    row, description = _by_slug(tx, payload["slug"]), payload["description"]
    return [
        ("Change", f"Make a new milestone in {_project(row)}."),
        ("Title", _chosen(payload["title"])),
        ("Date", _or_none(payload["target_date"])),
        ("Led by", _person(tx, payload["owner_id"])),
        ("Description", _formatted(description and description["doc"])),
        *_name(row),
    ]


def milestone_patch_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    found, row, what = _milestone(tx, payload["ref"])
    if found is None:
        return [("Change", f"Change {what}.")]
    changes = payload["changes"]
    rows: list[Row] = []
    if "title" in changes:
        rows.append(_row("Title", found["title"], changes["title"], _chosen))
    if changes.get("state") is not None:
        becomes = STATES.get(str(changes["state"]), "a state that does not exist")
        now = STATES.get(str(found["state"]), "unknown")
        rows.append(("State", now, becomes, now == becomes))
    if "target_date" in changes:
        rows.append(_row("Date", found["target_date"], changes["target_date"], _or_none))
    if "owner_id" in changes:
        rows.append(
            _row("Led by", found["owner_id"], changes["owner_id"], lambda who: _person(tx, who))
        )
    if changes.get("description") is not None:
        old = json.loads(found["description_json"] or "{}").get("doc")
        rows.append(_row("Description", old, changes["description"]["doc"], _formatted))
    if set(changes) - {"title", "state", "target_date", "owner_id", "description"}:
        rows.append(UNKNOWN)
    names, lines = _changes(rows)
    title = [] if any(name == "Title now" for name, _ in lines) else _titled(found, None)
    return [_change(what, names), *title, *lines, *_name(row)]


def milestone_move_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    found, row, what = _milestone(tx, payload["ref"])
    if payload["after_id"] is None:
        return [("Change", f"Move {what} to the top of the list."), *_titled(found, row)]
    after, other, below = _milestone(tx, payload["after_id"])
    lines = [("Change", f"Move {what} to the place right below {below}.")]
    if found is not None:
        lines.append(("Title", _chosen(found["title"])))
    if after is not None:
        lines.append(("Title of the one above", _chosen(after["title"])))
    return [*lines, *_name(row or other)]


def milestone_archive_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    found, row, what = _milestone(tx, payload["ref"])
    change = f"Archive {what}. It leaves the list and nobody can change it."
    return [("Change", change), *_milestone_now(found), *_titled(found, row)]


def milestone_restore_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    found, row, what = _milestone(tx, payload["ref"])
    change = f"Open {what} again. It comes back in the list, with the state it had."
    return [("Change", change), *_milestone_now(found), *_titled(found, row)]


def _milestone_now(found: Any) -> Lines:
    if found is None:
        return []
    archived = "It is archived" if found["archived_at"] else "It is not archived"
    return [("Now", f"{archived}. Its state is {STATES.get(str(found['state']), 'unknown')}.")]


# -- repositories --------------------------------------------------------------------------------


def repo_create_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    row, branch, scheme = (
        _by_slug(tx, payload["slug"]),
        payload["default_branch"],
        payload["release_scheme"],
    )
    known = NONE if scheme is None else "a scheme that does not exist"
    return [
        ("Change", f"Add a repository to {_project(row)}. Deploy does not use it by this."),
        ("Repository", _chosen(f"{payload['owner']}/{payload['name']}")),
        ("Branch", _chosen(branch) if branch_ok(str(branch)) else "a name that no branch can have"),
        ("Version numbers", str(scheme) if scheme in SCHEMES else known),
        *_name(row),
    ]


def _repo_lines(change: str, row: Any, repo: Repo | None) -> Lines:
    if repo is None:
        return [("Change", change), *_name(row)]
    return [
        ("Change", change),
        ("Now", "It is out of use." if repo.retired_at else "It is in use."),
        ("Repository", _chosen(repo.full_name)),
        ("Branch", _chosen(repo.default_branch)),
        *_name(row),
    ]


def repo_retire_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    row, repo = _repo(tx, str(payload["slug"]), payload["repo_id"])
    what = "a repository" if repo is not None else NO_REPO
    change = f"Take {what} out of use, in {_project(row)}."
    if repo is not None and repo.is_release_target:
        change += " Deploy uses this one: after this, NOTHING of the project is put live any more."
    return _repo_lines(change, row, repo)


def repo_unretire_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    row, repo = _repo(tx, str(payload["slug"]), payload["repo_id"])
    what = "a repository" if repo is not None else NO_REPO
    change = f"Take {what} into use again, in {_project(row)}. Deploy does not use it by this."
    return _repo_lines(change, row, repo)


WORDS = {
    **request_words.WORDS,
    "projects.create": project_create_lines,
    "projects.patch": project_patch_lines,
    "projects.archive": project_archive_lines,
    "projects.restore": project_restore_lines,
    "agents.create": agent_create_lines,
    "agents.patch": agent_patch_lines,
    "rights.revoke": right_revoke_lines,
    "rights.list": right_list_lines,
    "labels.create": label_create_lines,
    "labels.patch": label_patch_lines,
    "labels.delete": label_delete_lines,
    "milestones.create": milestone_create_lines,
    "milestones.patch": milestone_patch_lines,
    "milestones.move": milestone_move_lines,
    "milestones.archive": milestone_archive_lines,
    "milestones.restore": milestone_restore_lines,
    "repos.create": repo_create_lines,
    "repos.retire": repo_retire_lines,
    "repos.unretire": repo_unretire_lines,
}


# The fields of each action that its card has words for, and those it says nothing of, with why. A
# new argument that is in neither makes no card.
FIELDS: dict[str, tuple[str, ...]] = {
    "agents.create": ("name", "display_name", "herdr_session", "role", "external", "reader",
                      "viewer"),
    "agents.patch": ("name", "changes"),
    "features.set": ("slug", "key", "value"),
    "labels.create": ("name", "color", "project_slug"),
    "labels.delete": ("label_id", "project_slug"),
    "labels.patch": ("label_id", "name", "color", "project_slug"),
    "membership.set": ("name", "slug", "member"),
    "milestones.archive": ("ref",),
    "milestones.create": ("slug", "title", "description", "target_date", "owner_id"),
    "milestones.move": ("ref", "after_id"),
    "milestones.patch": ("ref", "changes"),
    "milestones.restore": ("ref",),
    "projects.archive": ("slug",),
    "projects.create": ("slug", "key", "name", "lead_id", "herdr_session", "description",
                        "root_folder", "type", "color", "icon", "sort", "start_from"),
    "projects.patch": ("slug", "name", "key", "lead_id", "herdr_session", "description",
                       "root_folder", "type", "color", "icon", "extra_folders", "release"),
    "projects.restore": ("slug",),
    "repos.create": ("slug", "owner", "name", "default_branch", "release_scheme"),
    "repos.patch": ("slug", "repo_id", "default_branch", "release_scheme", "position"),
    "repos.retire": ("slug", "repo_id"),
    "repos.target": ("slug", "repo_id"),
    "repos.unretire": ("slug", "repo_id"),
    "rights.grant": ("agent_id", "project_id"),
    "rights.list": (),
    "rights.revoke": ("right_id",),
}  # fmt: skip
NOT_SAID = {
    "revision": "the moment of the request, compared at the click and when it is carried out",
    "project_revision": "the same",
    "strict_lead": "it only refuses a lead that is not one, and the web's own road sets it",
    "right": "there is one right today, and any other value is refused",
    "ownerTicket": "the ticket that proves a protected agent may be changed, checked by the server",
    "target": "the words of the list of rights itself",
    "seen": "what the caller already knows; it changes nothing",
    "include_retired": "the same",
}


# -- a request from a terminal login -------------------------------------------------------------
# The same words for the other card: `owner_requests.submit` stores these lines with the request.
# `known` is what that request froze (`expect`): what the click will be held against.

SOFTWARE = {"claude": "Claude Code", "codex": "Codex", "opencode": "OpenCode"}
PLACES = {"split": "next to an agent", "tab": "in a new tab", "space": "in a new space"}


def _software(value: Any) -> str:
    return SOFTWARE.get(str(value), "software that crewhub does not know")


def _place(value: Any) -> str:
    return PLACES.get(str(value), "a place that crewhub does not know")


def _account_line(tx: Reader, value: Any) -> str:
    if value is None:
        return NONE
    row = tx.query_one("SELECT config_dir FROM claude_accounts WHERE id = ?", (value,))
    if row is None:
        return "an account that does not exist"
    return "the standard account" if row["config_dir"] is None else _chosen(row["config_dir"])


def _slugs(slugs: list[str]) -> str:
    return ", ".join(f'"{slug}"' for slug in slugs if PROJECT_SLUG_RE.fullmatch(slug))


def _key_lines(payload: dict[str, Any]) -> Lines:
    from crewhub_loops.auth.agents import fingerprint_of

    return [
        ("Key", _chosen(fingerprint_of(payload["key_digest"]))),
        ("What the key does", "Whoever holds this key can act as this agent."),
    ]


def lead_change_lines(tx: Tx, payload: dict[str, Any], known: dict[str, Any]) -> Lines:
    """The card of `projects.patch`, with the lead as the only field that is asked for."""
    asked: dict[str, Any] = {field: {"absent": True} for field in FIELDS["projects.patch"]}
    asked |= {"extra_folders": None, "release": None}
    return project_patch_lines(tx, asked | {"slug": payload["slug"], "lead_id": payload["lead_id"]})


def lead_new_lines(tx: Tx, payload: dict[str, Any], known: dict[str, Any]) -> Lines:
    asked = {
        "name": payload["name"],
        "display_name": payload["name"],
        "herdr_session": payload["session"],
        "role": "lead",
        "external": False,
        "reader": False,
        "viewer": False,
    }
    account = known["account"]
    lines = [
        *agent_create_lines(tx, asked),
        ("Agent software", _software(payload["kind"])),
        ("Model", _chosen(payload["model"])),
        ("Effort", _or_none(payload["effort"])),
        ("Folder", _chosen(payload["cwd"])),
        ("Where it starts", _place(payload["where"])),
    ]
    if account is not None:
        lines.append(("Claude account", _account_line(tx, account["id"])))
    if payload["program_dir"] is not None:
        lines.append(("Settings folder", _chosen(payload["program_dir"])))
    after = "This terminal may say one time, within 15 minutes, in which pane it runs."
    return [*lines, *_key_lines(payload), ("After that", after)]


def lead_key_lines(tx: Tx, payload: dict[str, Any], known: dict[str, Any]) -> Lines:
    return [
        ("Change", f"Give the agent {_agent(tx, payload['name'])} its first key."),
        ("Now", "It has no key."),
        *_key_lines(payload),
    ]


def lane_lines(tx: Tx, payload: dict[str, Any], known: dict[str, Any]) -> Lines:
    agent = _agent(tx, payload["name"])
    old = tx.query_one("SELECT * FROM agent_lanes WHERE agent_id = ?", (payload["name"],))
    account = None if known["account"] is None else known["account"]["id"]
    wanted: list[tuple[str, str, Any, Callable[[Any], str]]] = [
        ("Herdr session", "session", payload["session"], _chosen),
        ("Agent software", "kind", payload["kind"], _software),
        ("Model", "desired_model", payload["model"], _or_none),
        ("Effort", "desired_effort", payload["effort"], _or_none),
        ("Folder", "cwd", payload["cwd"], _or_none),
        ("Pane", "pane", payload["pane"], _or_none),
        ("Where it starts", "placement", payload["where"], _place),
        ("Claude account", "desired_account", account, lambda value: _account_line(tx, value)),
    ]
    if old is None:
        lines = [("Change", f"Set for the first time how the agent {agent} runs.")]
        lines += [
            (label, show(new))
            for label, field, new, show in wanted
            if field != "desired_account" or new is not None
        ]
    else:
        rows = [_row(label, old[field], new, show) for label, field, new, show in wanted]
        names, changed = _changes(rows)
        lines = [_change(f"how the agent {agent} runs", names), *changed]
    if known["first"] is not None:
        lines.append(("Take care", "crewhub made this agent itself when it was installed."))
    return lines


def _goes_off(rules: list[list[str]]) -> Lines:
    """Counted: an agent can choose the name of a task or an automation."""
    if not rules:
        return []
    kinds = [kind for kind, _name, _slug in rules]
    counted = " and ".join(
        f"{kinds.count(kind)} {kind}{'' if kinds.count(kind) == 1 else 's'}"
        for kind in ("scheduled task", "automation")
        if kind in kinds
    )
    where = _slugs(sorted({slug for _kind, _name, slug in rules}))
    until = f"until somebody chooses who takes {'it' if len(kinds) == 1 else 'them'} over"
    return [("Goes off", f"{counted}, in {where}, {until}.")]


TOGETHER = ("Take care", "All of this happens at once, or nothing of it.")


def _roles_end(projects: int) -> str:
    return f"They end in {projects} project{'' if projects == 1 else 's'}."


def _finish_lines(name: str, roles: int, known: dict[str, Any]) -> Lines:
    """An earlier removal took the agent away and could not end its roles (`removal_rest`)."""
    who = f'"{name}"' if PRINCIPAL_ID_RE.fullmatch(name) else "that is gone"
    lines = [
        ("Change", f"Finish the removal of the agent {who}."),
        ("Gone already", "The agent itself, its keys and how it runs."),
    ]
    if roles:
        lines.append(("Its roles", _roles_end(roles)))
    free = "It is free again when nothing else points at it. Else it stays taken."
    return [*lines, *_goes_off(known["rules"]), ("Its name", free), TOGETHER]


def agent_remove_lines(tx: Tx, payload: dict[str, Any], known: dict[str, Any]) -> Lines:
    from crewhub_loops.domain import dm

    name = str(payload["name"])
    roles = known["roleProjects"]
    if known.get("finish"):
        return _finish_lines(name, roles, known)
    lines = [("Change", f"REMOVE the agent {_agent(tx, name)}.")]
    led = [str(project["slug"]) for project in known["archive"]]
    if led:
        what, whom, whose = ("It leaves", "it", "Its") if len(led) == 1 else (
            "They leave", "them", "Their"
        )  # fmt: skip
        said = f"{what} the lists and nobody can change {whom}. {whose} history stays."
        lines.append(("Archived first", f"{_slugs(led)}. {said}"))
    if known["memberships"]:
        ends = f"It ends in {_slugs(known['memberships'])}, and does not come back when a project"
        lines.append(("Its membership", f"{ends} is opened again."))
    if roles:
        lines.append(("Its roles", _roles_end(roles)))
    lines += _goes_off(known["rules"])
    live = known["liveKeys"]
    keys = f"{live} key{' stops' if live == 1 else 's stop'} working."
    lines.append(("Its keys", keys if live else "It has no key that works."))
    if known["laneId"] is not None:
        lines.append(("How it runs", "What is stored about how and where it runs is removed too."))
    if known["assistant"]:
        chosen = "This agent is chosen as the assistant. That choice is removed too."
        lines.append(("Assistant", chosen))
    pins = ", and it leaves the pinned chats" if dm.pinned_by(tx, name) else ""
    lines.append(("Also", f"Requests from it or about it that still wait end{pins}."))
    if not roles:
        return [*lines, TOGETHER]
    left = "When its roles cannot be ended, the rest is still done and its name stays taken."
    return [*lines, ("Take care", f"{left} The same command finishes it.")]


def checkout_lines(tx: Tx, payload: dict[str, Any], known: dict[str, Any]) -> Lines:
    row, branch = _by_slug(tx, payload["slug"]), known["branch"]
    return [
        ("Change", f"Clone a repository into the folder of {_project(row)}."),
        ("Repository", _chosen(f"{known['owner']}/{known['repo']}")),
        ("Branch", _chosen(branch) if branch else "the default branch of the repository"),
        ("Folder", _chosen(known["rootFolder"])),
        (
            "How",
            "The computer of this terminal does it, with its own git login. Nothing of the"
            " repository is run, and nothing changes on the server.",
        ),
        ("Take care", "The folder must be empty."),
        *_name(row),
    ]


TERMINAL: dict[str, Callable[[Tx, dict[str, Any], dict[str, Any]], Lines]] = {
    "project.lead": lead_change_lines,
    "lead.new": lead_new_lines,
    "lead.key": lead_key_lines,
    "lane.set": lane_lines,
    "agent.remove": agent_remove_lines,
    "project.checkout": checkout_lines,
}
# As `FIELDS` and `NOT_SAID`, for these
TERMINAL_FIELDS: dict[str, tuple[str, ...]] = {
    "project.lead": ("slug", "lead_id"),
    "lead.new": ("name", "session", "kind", "model", "effort", "cwd", "where", "account_dir",
                 "account_id", "program_dir", "key_digest"),
    "lead.key": ("name", "key_digest"),
    "lane.set": ("name", "session", "pane", "kind", "model", "effort", "cwd", "where",
                 "account_dir", "account_id"),
    "agent.remove": ("name",),
    "project.checkout": ("slug",),
}  # fmt: skip
TERMINAL_NOT_SAID = {
    "revision": "the moment of the request, compared again when it is carried out",
    "expected_revision": "the same",
    "program_dir": "refused for an agent that is there; the card of a new one says it",
}


def _no_words() -> ApiError:
    return ApiError(
        "delegation_invalid",
        "The owner's card has no words for this action, so it cannot be asked",
        status=403,
    )


def terminal_lines(
    tx: Tx, operation: str, payload: dict[str, Any], known: dict[str, Any], terminal: str
) -> list[dict[str, Any]]:
    """The stored lines of a new request of a terminal login; `terminal` is the name it chose. The
    first one is the sentence that says what happens."""
    said = {*TERMINAL_FIELDS.get(operation, ()), *TERMINAL_NOT_SAID}
    if operation not in TERMINAL or not set(payload) <= said:
        raise _no_words()
    lines = TERMINAL[operation](tx, payload, known)
    lines = [*lines, ("Terminal, by the name it gave itself", _chosen(terminal))]
    return [{k: v for k, v in line.items() if k != "agent"} for line in json.loads(as_json(lines))]


def target_shown(tx: Reader, action: str, target: str, asked: dict[str, Any] | None = None) -> str:
    """What the card shows behind "On". The click is checked with the stored target. `asked`: the
    stored content, which tells no project from a project with the short name "global"."""
    if action == "projects.create":
        ok = PROJECT_SLUG_RE.fullmatch(target)
        return target if ok else "a short name that is not allowed"
    if action in ("projects.patch", "projects.archive", "projects.restore"):
        return target if _by_slug(tx, target) is not None else "a project that does not exist"
    if action == "agents.create":
        ok = PRINCIPAL_ID_RE.fullmatch(target)
        return target if ok else "a name that is not allowed"
    if action == "agents.patch":
        return _id(tx, target)
    if action == "rights.list":
        return "all agents"
    if action == "rights.revoke":
        right = tx.query_one("SELECT agent_id FROM agent_rights WHERE id = ?", (target,))
        return "a right that does not exist" if right is None else _id(tx, right["agent_id"])
    if action in ("labels.create", "milestones.create"):
        named = asked or {}
        if target == "global" and named.get("project_slug", named.get("slug")) is None:
            return "all projects"
        return target if _by_slug(tx, target) is not None else "a project that does not exist"
    if action.startswith("labels."):
        label = tx.query_one(
            "SELECT p.slug FROM labels l LEFT JOIN projects p ON p.id = l.project_id"
            " WHERE l.id = ?",
            (target,),
        )
        if label is None:
            return "a label that does not exist"
        return "all projects" if label["slug"] is None else str(label["slug"])
    if action.startswith("milestones."):
        return _milestone(tx, target)[2].removeprefix("the milestone ").strip('"')
    if action == "repos.create":
        return target if _by_slug(tx, target) is not None else "a project that does not exist"
    if action in ("repos.retire", "repos.unretire"):
        return request_words.target_shown(tx, "repos.patch", target)
    return request_words.target_shown(tx, action, target)


ALL_PROJECTS = "all projects"  # no short name can have a space


def project_of(tx: Reader, action: str, asked: dict[str, Any] | None) -> str | None:
    """CL-958: the project a request is about, by its short name, `ALL_PROJECTS`, or None when it is
    about no project or that cannot be told. Only for the list; the card's own lines say it too."""
    named = asked or {}
    if action == "rights.revoke":
        found = tx.query_one(
            "SELECT r.id, p.slug FROM agent_rights r LEFT JOIN projects p ON p.id = r.project_id"
            " WHERE r.id = ?",
            (named.get("right_id"),),
        )
    elif action in ("labels.patch", "labels.delete"):
        found = tx.query_one(
            "SELECT l.id, p.slug FROM labels l LEFT JOIN projects p ON p.id = l.project_id"
            " WHERE l.id = ?",
            (named.get("label_id"),),
        )
    elif action.startswith("milestones.") and "ref" in named:
        row = _milestone(tx, named["ref"])[1]
        return None if row is None else str(row["slug"])
    elif action == "rights.grant" and named:
        if named.get("project_id") is None:
            return ALL_PROJECTS
        found = tx.query_one("SELECT id, slug FROM projects WHERE id = ?", (named["project_id"],))
    else:
        slug = named.get("slug", named.get("project_slug"))
        if action == "labels.create" and named and slug is None:
            return ALL_PROJECTS
        return slug if isinstance(slug, str) and PROJECT_SLUG_RE.fullmatch(slug) else None
    if found is None:
        return None
    return ALL_PROJECTS if found["slug"] is None else str(found["slug"])


# -- the moment of a request ---------------------------------------------------------------------


def _revision(tx: Reader, noun: str, sql: str, *values: Any) -> tuple[str, int]:
    row = tx.query_one(sql, values)
    if row is None:
        raise ApiError("not_found", f"There is no such {noun}")
    return noun, int(row["revision"] or 0)


def _agent_now(tx: Reader, payload: dict[str, Any]) -> tuple[str, int]:
    return _revision(
        tx, "agent", "SELECT revision FROM agents WHERE principal_id = ?", payload["name"]
    )


def _setting_now(tx: Reader, payload: dict[str, Any]) -> tuple[str, int]:
    return _revision(  # 0 for a setting that was never set
        tx,
        "project",
        "SELECT f.revision FROM projects p LEFT JOIN project_features f"
        " ON f.project_id = p.id AND f.key = ? WHERE p.slug = ?",
        payload["key"],
        payload["slug"],
    )


def _label_now(tx: Reader, payload: dict[str, Any]) -> tuple[str, int]:
    return _revision(tx, "label", "SELECT revision FROM labels WHERE id = ?", payload["label_id"])


def _milestone_now_at(tx: Reader, payload: dict[str, Any]) -> tuple[str, int]:
    return _revision(
        tx, "milestone", "SELECT revision FROM milestones WHERE id = ?", payload["ref"]
    )


def _project_now(tx: Reader, payload: dict[str, Any]) -> tuple[str, int]:
    return _revision(tx, "project", "SELECT revision FROM projects WHERE slug = ?", payload["slug"])


def _repo_now(tx: Reader, payload: dict[str, Any]) -> tuple[str, int]:
    return _revision(
        tx,
        "repository",
        "SELECT r.revision FROM project_repos r JOIN projects p ON p.id = r.project_id"
        " WHERE r.id = ? AND p.slug = ?",
        payload["repo_id"],
        payload["slug"],
    )


def _target_now(tx: Reader, payload: dict[str, Any]) -> tuple[str, int]:
    if payload["repo_id"] is not None:
        _repo_now(tx, payload)  # it is there
    return _project_now(tx, payload)


# Every action that names a revision: what it is the revision of. Such a request is made for the
# state of one moment, and its card describes that state.
MOMENTS: dict[str, Callable[[Reader, dict[str, Any]], tuple[str, int]]] = {
    "agents.patch": _agent_now,
    "features.set": _setting_now,
    "labels.delete": _label_now,
    "labels.patch": _label_now,
    "milestones.archive": _milestone_now_at,
    "milestones.move": _milestone_now_at,
    "milestones.patch": _milestone_now_at,
    "milestones.restore": _milestone_now_at,
    "projects.archive": _project_now,
    "projects.patch": _project_now,
    "projects.restore": _project_now,
    "repos.patch": _repo_now,
    "repos.retire": _repo_now,
    "repos.target": _target_now,
    "repos.unretire": _repo_now,
}


def _asked_revision(payload: dict[str, Any]) -> Any:
    return payload.get("revision", payload.get("project_revision"))


def lines_of_now(tx: Tx, action: str, payload: dict[str, Any]) -> str:
    """The stored lines of a NEW request. An action without words is refused, because nobody can
    agree to what the card does not say, and so is a revision that is not the one of this moment:
    a later one would become valid with a card that was written for another state. The content goes
    with the first line, for `only_decline`; the card never gets it."""
    if (
        action not in WORDS
        or not set(payload) <= {*FIELDS.get(action, ()), *NOT_SAID}
        or (action not in MOMENTS and not {"revision", "project_revision"}.isdisjoint(payload))
    ):
        raise _no_words()
    if action in MOMENTS:
        noun, now = MOMENTS[action](tx, payload)
        if _asked_revision(payload) not in (None, now):
            raise revision_conflict(noun, now)
    gone = request_ends.missing(tx, action, payload)
    if gone is not None:
        raise ApiError(
            "not_found", f"There is no such {gone} now. A request is about what is there already"
        )
    off = request_ends.switched_off(tx, action, payload)
    if off == "project":
        raise ApiError("project_archived", "The project is archived. Open it again first")
    if off is not None:
        raise ApiError("conflict", "The agent is switched off. Switch it on first")
    said = json.loads(as_json(WORDS[action](tx, payload)))
    said[0]["asked"] = payload
    said[0]["state"] = request_ends.state(tx, action, payload)
    return json.dumps(said, separators=(",", ":"))


def only_decline(tx: Reader, row: Any) -> str | None:
    """Why the owner can only decline the request `row`, or None; asked for the card, at the click
    and when it is carried out. `no_lines`: it was made before the card had lines. `unclear`: a
    name cannot be shown exactly. `changed`: the card would say something else now."""
    action = str(row["action"])
    said = json.loads(row["facts"] or "[]")
    if not said:
        return "no_lines"
    if "asked" not in said[0] or "state" not in said[0]:
        return "changed"  # it is of before a request belonged to one moment
    asked, then = said[0].pop("asked"), said[0].pop("state")
    if action in EXACT and not exactly_shown(
        {line["name"]: line.get("full", line["value"]) for line in said}
    ):
        return "unclear"
    try:
        if request_ends.state(tx, action, asked) != then or request_ends.switched_off(
            tx, action, asked
        ):
            return "changed"
        if action not in MOMENTS:
            return None
        _, now = MOMENTS[action](tx, asked)
        same = _asked_revision(asked) in (None, now)
        again = json.loads(as_json(WORDS[action](cast(Tx, tx), asked)))  # it only reads
        return None if same and _lasting(again) == _lasting(said) else "changed"
    except ApiError:  # it is gone
        return "changed"
    except Exception:  # content of an older version: it ends this card, never the list of cards
        log.exception("the card of a request could not be made again")
        return "changed"


def _lasting(said: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [line for line in said if "passing" not in line]
